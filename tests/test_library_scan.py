"""Offline tests for scanning a library from inside the app.

Every scan here talks to a pretend SR11 on this Mac's loopback address.
"""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from tests.fake_sr11 import FakeSR11
from streamsr11 import live_controller
from streamsr11.cached_library import CachedLibrary
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.discovery import FinderBusy
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_scan import LibraryScanner, ScanBusy
from streamsr11.library_store import DeviceProfile
from streamsr11.live_controller import LivePlaybackController
from streamsr11.local import LocalSession
from streamsr11.service import ServiceBusy


LISTING_COMMANDS = {"0599", "0401", "0402", "0403", "0404", "0412", "0413", "0414"}


class ScanTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "library.sqlite"
        self.library = CachedLibrary(self.path, profile_key="sr11")
        self.addCleanup(self.library.close)
        patcher = mock.patch.object(live_controller, "RECONNECT_SETTLE_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

        def no_playback():
            raise AssertionError("a scan must never start playback")

        self.controller = LivePlaybackController(no_playback)

    def scanner(self, device, **options):
        scanner = LibraryScanner(
            controller=self.controller, cached_library=self.library,
            catalogue_path=self.path, profile_key="sr11", port=device.port,
            page_delay=0, timeout=2.0, **options,
        )
        self.addCleanup(scanner.close)
        return scanner

    def finish(self, scanner, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = scanner.status()
            if status["state"] != "running":
                return status
            time.sleep(0.01)
        self.fail("the scan did not finish")

    def scan(self, device):
        scanner = self.scanner(device)
        scanner.start("127.0.0.1")
        return self.finish(scanner)


class FirstScanTests(ScanTestCase):
    def test_a_new_user_gets_a_library_without_a_restart(self):
        self.assertTrue(self.library.health()["library_missing"])
        with FakeSR11(60) as device:
            scanner = self.scanner(device)
            self.assertEqual(scanner.start("127.0.0.1")["state"], "running")
            status = self.finish(scanner)
        self.assertEqual(status["state"], "finished", status)
        self.assertEqual(status["counts"], {
            "tracks": 60, "albums": 5, "artists": 3, "genres": 5,
        })
        self.assertEqual(self.library.health()["status"], "ok")
        self.assertEqual(self.library.stats()["track_count"], 60)
        # Connecting uses the address that was scanned.
        self.assertEqual(scanner.host, "127.0.0.1")
        self.assertEqual(self.library.recorded_host(), "127.0.0.1")
        self.assertLessEqual(set(device.commands), LISTING_COMMANDS)
        self.assertEqual(device.most_connections, 1)

    def test_progress_grows_and_names_each_part(self):
        with FakeSR11(240, delay=0.002) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            seen, phases = [], set()
            while (status := scanner.status())["state"] == "running":
                seen.append(status["fraction"])
                phases.add(status["phase"])
                time.sleep(0.002)
        self.assertEqual(status["state"], "finished", status)
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(max(seen), 0.8)
        self.assertLess(max(seen), 1)
        self.assertLessEqual({"songs", "albums", "artists", "genres"}, phases)

    def test_a_drive_that_is_not_open_yet_is_started_once(self):
        with FakeSR11(24, drive_ready=False) as device:
            status = self.scan(device)
        self.assertEqual(status["state"], "finished", status)
        self.assertEqual(device.commands.count("0501"), 1)

    def test_albums_with_the_same_name_do_not_stop_the_scan(self):
        with FakeSR11(36, repeated_album=True) as device:
            status = self.scan(device)
        self.assertEqual(status["state"], "finished", status)
        self.assertEqual(
            status["repeated_names"], [{"kind": "album", "name": "Album 001"}],
        )
        same_name = [
            album for album in self.library.albums()["items"]
            if album["name"] == "Album 001"
        ]
        self.assertEqual(len(same_name), 2)
        for album in same_name:
            self.assertTrue(album["ambiguous"])
            self.assertEqual(len(self.library.album(album["id"])["tracks"]), 12)

    def test_music_without_an_album_name_is_kept(self):
        with FakeSR11(24) as device:
            device.tracks = [
                (*track[:3], "" if track[3] == "Album 002" else track[3], track[4])
                for track in device.tracks
            ]
            device.names["album"][1] = ""
            status = self.scan(device)
        self.assertEqual(status["state"], "finished", status)
        self.assertEqual(self.library.stats()["track_count"], 24)


class FailedScanTests(ScanTestCase):
    """Whatever goes wrong, the library on this Mac stays as it was."""

    def setUp(self):
        super().setUp()
        with FakeSR11(60) as device:
            self.assertEqual(self.scan(device)["state"], "finished")
        self.before = self.library.stats()

    def assert_kept(self, status, code):
        self.assertEqual(status["code"], code, status)
        self.assertEqual(self.library.stats(), self.before)
        self.controller.reserve_device()  # nothing is left holding the SR11
        self.controller.release_device()

    def test_empty_sr11_never_replaces_a_library(self):
        with FakeSR11(0) as device:
            self.assert_kept(self.scan(device), "no_music")

    def test_one_drop_restarts_the_whole_scan_once(self):
        with FakeSR11(72, drop_after=30) as device:
            status = self.scan(device)
            self.assertEqual(status["state"], "finished", status)
            self.assertEqual(self.library.stats()["track_count"], 72)
            self.assertEqual(device.commands.count("0599"), 2)
            self.assertEqual(device.commands[:30], device.commands[30:60])
            self.assertLessEqual(set(device.commands), LISTING_COMMANDS)

    def test_disconnect_on_final_count_restarts_before_saving(self):
        with FakeSR11(72) as probe:
            self.assertEqual(self.scan(probe)["state"], "finished")
            last = len(probe.commands)
        with FakeSR11(72, drop_after=last) as device:
            status = self.scan(device)
            self.assertEqual(status["state"], "finished", status)
            self.assertEqual(device.commands, probe.commands * 2)

    def test_page_timeout_restarts_scan(self):
        request = LocalSession._request
        timed_out = False

        def timeout_once(session, command, *args, **kwargs):
            nonlocal timed_out
            if command == "0401" and not timed_out:
                timed_out = True
                raise TimeoutError()
            return request(session, command, *args, **kwargs)

        with FakeSR11(72) as device, mock.patch.object(LocalSession, "_request", timeout_once):
            status = self.scan(device)
            self.assertTrue(timed_out)
            self.assertEqual(status["state"], "finished", status)
            self.assertEqual(device.commands.count("0599"), 2)

    def test_cancel_during_reconnect_releases_device_without_retry(self):
        with FakeSR11(72, drop_after=30) as device:
            scanner = self.scanner(device)
            with mock.patch("streamsr11.library_scan.RECONNECT_SETTLE_SECONDS", 30):
                scanner.start("127.0.0.1")
                deadline = time.monotonic() + 5
                while scanner.status().get("phase") != "reconnecting":
                    if time.monotonic() > deadline:
                        self.fail(scanner.status())
                    time.sleep(0.01)
                self.assertIsNone(scanner.status()["seconds_remaining"])
                self.assertEqual(self.library.stats(), self.before)
                with self.assertRaises(ServiceBusy):
                    self.controller.reserve_device()
                scanner.cancel()
            self.assert_kept(self.finish(scanner, timeout=2), "cancelled")
            self.assertEqual(device.commands.count("0599"), 1)

    def test_retry_after_disconnect_publishes_new_library_without_restart(self):
        with FakeSR11(72, drop_after=(30, 60)) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            self.assert_kept(self.finish(scanner), "interrupted")

            self.assertEqual(device.commands.count("0599"), 2)
            scanner.start("127.0.0.1")
            status = self.finish(scanner)
            self.assertEqual(status["state"], "finished", status)
            self.assertEqual(self.library.stats()["track_count"], 72)
            self.assertLessEqual(set(device.commands), LISTING_COMMANDS)

    def test_library_that_changes_during_the_scan(self):
        with FakeSR11(60, grow_after=45) as device:
            self.assertIn(
                self.scan(device)["code"], ("changing", "interrupted"),
            )
        self.assertEqual(device.commands.count("0599"), 1)
        self.assertEqual(self.library.stats(), self.before)

    def test_song_added_after_everything_else_was_read(self):
        with FakeSR11(60) as probe:
            self.scan(probe)
            requests = len(probe.commands)
        self.before = self.library.stats()
        with FakeSR11(60, grow_after=requests) as device:
            self.assert_kept(self.scan(device), "changing")

    def test_something_that_is_not_an_sr11(self):
        with FakeSR11(60, identity=b"0999") as device:
            self.assert_kept(self.scan(device), "not_an_sr11")
        self.assertEqual(device.commands, ["0599"])

    def test_nothing_at_the_address(self):
        with FakeSR11(1) as device:
            pass
        status = self.scan(device)
        self.assert_kept(status, "unreachable")
        self.assertNotIn("Error", status["message"])

    def test_cancel(self):
        with FakeSR11(600, delay=0.01) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            with self.assertRaises(ScanBusy):
                scanner.start("127.0.0.1")
            time.sleep(0.1)
            self.assertTrue(scanner.cancel()["cancelling"])
            status = self.finish(scanner)
        self.assertEqual(status["state"], "cancelled")
        self.assert_kept(status, "cancelled")

    def test_closing_the_app_stops_the_scan(self):
        with FakeSR11(600, delay=0.01) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            self.assertTrue(scanner.close())
            self.assertEqual(scanner.status()["state"], "cancelled")
            with self.assertRaises(ScanBusy):
                scanner.start("127.0.0.1")

    def test_rescan_replaces_the_library(self):
        with FakeSR11(72) as device:
            self.assertEqual(self.scan(device)["state"], "finished")
        self.assertEqual(self.library.stats()["track_count"], 72)
        with FakeSR11(72) as device:
            self.assertTrue(self.scan(device)["unchanged"])


class NewAddressTests(ScanTestCase):
    """The same SR11, after the router gave it another address."""

    def setUp(self):
        super().setUp()
        with FakeSR11(300) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            self.assertEqual(self.finish(scanner)["state"], "finished")
        # Pretend that scan was made at another address.
        self.record("192.168.1.50")
        self.before = self.library.stats()

    def record(self, host):
        library = MusicLibrary(self.path)
        library.store.ensure_device(DeviceProfile(profile_key="sr11", host=host))
        library.close()
        self.assertEqual(self.library.recorded_host(), host)

    def check(self, device):
        scanner = self.scanner(device, host="192.168.1.50")
        self.assertEqual(
            scanner.check_address("127.0.0.1")["task"], "address",
        )
        return scanner, self.finish(scanner)

    def assert_refused(self, device, code):
        scanner, status = self.check(device)
        self.assertEqual(status["code"], code, status)
        self.assertEqual(status["task"], "address")
        self.assertEqual(scanner.host, "192.168.1.50")
        self.assertEqual(self.library.recorded_host(), "192.168.1.50")
        self.assertEqual(self.library.stats(), self.before)
        self.controller.reserve_device()
        self.controller.release_device()

    def test_same_music_is_accepted_quickly(self):
        with FakeSR11(300) as device:
            scanner, status = self.check(device)
        self.assertEqual(status, {
            "state": "finished", "task": "address", "host": "127.0.0.1",
        })
        self.assertEqual(scanner.host, "127.0.0.1")
        self.assertEqual(self.library.recorded_host(), "127.0.0.1")
        self.assertEqual(self.library.stats(), self.before)
        self.assertEqual(device.commands, ["0599"] + ["0401"] * 10)

    def test_drive_that_is_not_open_yet(self):
        with FakeSR11(300, drive_ready=False) as device:
            self.assertEqual(self.check(device)[1]["state"], "finished")
        self.assertEqual(device.commands.count("0501"), 1)

    def test_other_number_of_songs(self):
        with FakeSR11(299) as device:
            self.assert_refused(device, "different_library")

    def test_one_different_song_at_the_end(self):
        with FakeSR11(300) as device:
            device.tracks[-1] = (device.tracks[-1][0], "Other",
                                 *device.tracks[-1][2:])
            self.assert_refused(device, "different_library")

    def test_empty_sr11(self):
        with FakeSR11(0) as device:
            self.assert_refused(device, "different_library")

    def test_lost_connection(self):
        with FakeSR11(300, drop_after=4) as device:
            self.assert_refused(device, "interrupted")

    def test_something_else_at_the_address(self):
        with FakeSR11(300, identity=b"0999") as device:
            self.assert_refused(device, "not_an_sr11")

    def test_nothing_at_the_address(self):
        with FakeSR11(300) as device:
            pass
        self.assert_refused(device, "unreachable")


class NewAddressWithoutLibraryTests(ScanTestCase):
    def test_needs_a_library(self):
        with FakeSR11(6) as device:
            with self.assertRaisesRegex(ValueError, "read the music"):
                self.scanner(device).check_address("127.0.0.1")
        self.assertEqual(device.commands, [])


class OneConnectionTests(ScanTestCase):
    def test_playback_cannot_connect_during_a_scan(self):
        with FakeSR11(600, delay=0.01) as device:
            scanner = self.scanner(device)
            scanner.start("127.0.0.1")
            with self.assertRaisesRegex(ServiceBusy, "scan has finished"):
                self.controller.start()
            scanner.cancel()
            self.finish(scanner)

    def test_a_scan_cannot_start_while_playback_is_connected(self):
        service = mock.Mock()
        service.status.return_value = mock.Mock(connected=True)
        self.controller._service = service
        with FakeSR11(6) as device:
            scanner = self.scanner(device)
            with self.assertRaisesRegex(ServiceBusy, "disconnect"):
                scanner.start("127.0.0.1")
            self.assertEqual(scanner.status(), {"state": "idle"})
        self.assertEqual(device.commands, [])

    def test_a_dead_playback_session_is_closed_first(self):
        service = mock.Mock()
        service.status.return_value = mock.Mock(connected=False)
        self.controller._service = service
        with FakeSR11(6) as device:
            self.assertEqual(self.scan(device)["state"], "finished")
        service.shutdown.assert_called_once()

    def test_only_home_network_addresses(self):
        with FakeSR11(6) as device:
            scanner = self.scanner(device)
            for address in (None, "", "8.8.8.8", "example.com"):
                with self.subTest(address=address), self.assertRaises(ValueError):
                    scanner.start(address)
        self.assertEqual(device.commands, [])


class ScanRouteTests(ScanTestCase):
    def request(self, api, path, body=None, token=True):
        request = urllib.request.Request(
            f"http://127.0.0.1:{api.port}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **(
                {"Authorization": f"Bearer {api.token}"} if token else {}
            )},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def api(self, scanner, finder=None):
        api = LocalHTTPAPI(
            config=HTTPAPIConfig(host="127.0.0.1", port=0),
            cached_library=self.library, scanner=scanner, finder=finder,
        )
        api.start()
        self.addCleanup(api.stop)
        return api

    def test_scan_through_the_app_connection(self):
        with FakeSR11(60) as device:
            scanner = self.scanner(device)
            api = self.api(scanner)
            self.assertEqual(
                self.request(api, "/v1/local/scan"), (200, {"state": "idle"}),
            )
            self.assertEqual(self.request(api, "/v1/local/scan", {}, False)[0], 401)
            self.assertEqual(
                self.request(api, "/v1/local/scan", {"host": "8.8.8.8"})[0], 422,
            )
            code, status = self.request(
                api, "/v1/local/scan", {"host": "127.0.0.1"},
            )
            self.assertEqual((code, status["state"]), (202, "running"))
            self.finish(scanner)
            code, status = self.request(api, "/v1/local/scan")
            self.assertEqual(status["counts"]["tracks"], 60)
            code, health = self.request(api, "/v1/local/health")
            self.assertEqual(health["counts"]["tracks"], 60)
            self.assertEqual(
                self.request(api, "/v1/local/scan/cancel", {})[0], 200,
            )

    def test_new_address_through_the_app_connection(self):
        with FakeSR11(60) as device:
            scanner = self.scanner(device)
            api = self.api(scanner)
            path = "/v1/local/scan/address"
            self.assertEqual(
                self.request(api, path, {"host": "127.0.0.1"})[0], 422,
            )
            self.assertEqual(self.request(api, path, {})[0], 422)
            scanner.start("127.0.0.1")
            self.finish(scanner)
            code, status = self.request(api, path, {"host": "127.0.0.1"})
            self.assertEqual((code, status["task"]), (202, "address"))
            self.assertEqual(self.finish(scanner)["state"], "finished")

    def test_finding_through_the_app_connection(self):
        finder = mock.Mock()
        finder.find.return_value = {"addresses": ["192.168.1.50"], "problem": None}
        api = self.api(None, finder)
        self.assertEqual(
            self.request(api, "/v1/local/find", {}),
            (200, {"addresses": ["192.168.1.50"], "problem": None}),
        )
        self.assertEqual(self.request(api, "/v1/local/find", {}, False)[0], 401)
        finder.find.side_effect = FinderBusy("busy")
        self.assertEqual(self.request(api, "/v1/local/find", {})[0], 409)

    def test_without_a_scanner(self):
        api = self.api(None)
        self.assertEqual(self.request(api, "/v1/local/find", {})[0], 503)
        self.assertEqual(self.request(api, "/v1/local/scan")[0], 503)


if __name__ == "__main__":
    unittest.main()
