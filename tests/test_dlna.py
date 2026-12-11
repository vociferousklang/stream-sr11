"""Finding and browsing DLNA servers. Everything stays inside this Mac."""
import json
import socket
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from streamsr11 import dlna
from streamsr11.dlna import DlnaBrowser, DlnaBusy, DlnaError, DlnaNotFound
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from tests.fake_dlna import FakeDlnaServer


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def didl(inner):
    return (
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        f"{inner}</DIDL-Lite>"
    )


def answer(result, total="1", status=200):
    text = result.replace("&", "&amp;").replace("<", "&lt;")
    return status, "text/xml", (
        f"<e><b><BrowseResponse><Result>{text}</Result>"
        f"<TotalMatches>{total}</TotalMatches></BrowseResponse></b></e>"
    ).encode()


class DlnaCase(unittest.TestCase):
    def start(self, **options):
        port = free_port()
        fake = FakeDlnaServer(search_port=port, **options)
        fake.__enter__()
        self.addCleanup(fake.__exit__, None, None, None)
        self.browser = DlnaBrowser(port=port, timeout=5, extra_seconds=0.2)
        self.addCleanup(self.browser.close)
        return fake

    def found(self, **options):
        fake = self.start(**options)
        servers = self.browser.search()["servers"]
        self.assertEqual(len(servers), 1)
        self.server = servers[0]["id"]
        return fake


class SearchTests(DlnaCase):
    def test_finds_a_server(self):
        self.start(name="Music & More")
        self.assertEqual(self.browser.search(), {
            "servers": [{"id": "uuid:pretend", "name": "Music & More",
                         "model": "Pretend"}],
            "problem": None,
        })

    def test_nothing_answers(self):
        browser = DlnaBrowser(port=free_port(), timeout=0.3)
        self.assertEqual(browser.search(), {"servers": [], "problem": None})

    def test_no_network(self):
        with mock.patch.object(dlna, "_ask_every_network", return_value=False):
            found = DlnaBrowser(port=free_port(), timeout=0.2).search()
        self.assertEqual(found["servers"], [])
        self.assertIn("no network", found["problem"])

    def test_closing_ends_the_search(self):
        browser = DlnaBrowser(port=free_port(), timeout=30)
        timer = threading.Timer(0.2, browser.close)
        timer.start()
        self.addCleanup(timer.join)
        started = time.monotonic()
        self.assertEqual(browser.search()["servers"], [])
        self.assertLess(time.monotonic() - started, 3)

    def test_one_search_at_a_time(self):
        browser = DlnaBrowser(port=free_port(), timeout=1)
        thread = threading.Thread(target=browser.search)
        thread.start()
        self.addCleanup(thread.join)
        time.sleep(0.2)
        with self.assertRaises(DlnaBusy):
            browser.search()

    def test_other_devices_are_ignored(self):
        self.assertIsNone(dlna._location(
            b"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1"
            b"\r\nLOCATION: http://192.168.1.9/d.xml\r\n\r\n"))
        self.assertIsNone(dlna._location(b"NOTIFY * HTTP/1.1\r\n\r\n"))
        self.assertIsNone(dlna._location(b"\xff\x00"))

    def test_the_same_server_twice_keeps_the_network_address(self):
        self.start()
        seen = []

        def describe(address, location, _connections):
            seen.append(address)
            return dlna.Server("one", "One", None, address, location, "t")

        with mock.patch.object(dlna, "search", return_value=[
                ("127.0.0.1", "http://127.0.0.1/d"),
                ("192.168.1.5", "http://192.168.1.5/d")]), \
                mock.patch.object(dlna, "describe", describe):
            self.assertEqual(len(self.browser.search()["servers"]), 1)
        self.assertEqual(self.browser._server("one").address, "192.168.1.5")

    def test_an_unreadable_server_is_reported(self):
        fake = self.start()
        with mock.patch.object(fake, "description", return_value=b"<broken"):
            found = self.browser.search()
        self.assertEqual(found["servers"], [])
        self.assertIn("could not be read", found["problem"])


class BrowseTests(DlnaCase):
    def test_folders_artists_albums_and_songs(self):
        self.found()
        top = self.browser.browse(self.server)
        self.assertEqual([f["title"] for f in top["folders"]], ["Music", "Photos"])
        artists = self.browser.browse(self.server, "artists")["folders"]
        self.assertEqual((artists[0]["title"], artists[0]["kind"]),
                         ("Artist 01", "artist"))
        albums = self.browser.browse(self.server, artists[0]["id"])["folders"]
        self.assertEqual(
            [(a["title"], a["kind"], a["artist"], a["child_count"]) for a in albums],
            [("Album 01", "album", "Artist 01", 10),
             ("Album 02 <Live>", "album", "Artist 01", 10)])
        page = self.browser.browse(self.server, albums[1]["id"])
        self.assertIsNone(page["next_offset"])
        song = page["songs"][2]
        self.assertTrue(song.pop("art"))
        self.assertEqual(song, {
            "position": 2, "id": "song 1-2", "title": "Song 03",
            "artist": "Artist 01", "album": "Album 02 <Live>",
            "track_number": 3, "duration_ms": 190_500,
            "sample_rate_hz": 96000, "bit_depth": 24, "format": "audio/flac",
        })

    def test_only_questions_are_sent(self):
        fake = self.found()
        self.browser.browse(self.server)
        self.assertEqual(fake.requests, [
            ("GET", "/description.xml"),
            ("POST", '"urn:schemas-upnp-org:service:ContentDirectory:1#Browse"'),
        ])

    def test_long_lists_come_in_pages(self):
        for counted in (True, False):
            with self.subTest(counted=counted):
                self.found(albums=5, songs=5, count_total=counted)
                titles, offset = [], 0
                while offset is not None:
                    page = self.browser.browse(self.server, "songs", offset, 10)
                    self.assertEqual(page["total"], 25 if counted else None)
                    titles += [song["position"] for song in page["songs"]]
                    offset = page["next_offset"]
                self.assertEqual(titles, list(range(25)))

    def test_photos_are_counted_not_listed(self):
        self.found()
        page = self.browser.browse(self.server, "photos")
        self.assertEqual((page["songs"], page["other_count"]), ([], 1))

    def test_an_empty_list(self):
        self.found(answer=answer(didl(""), total="0"))
        page = self.browser.browse(self.server)
        self.assertEqual((page["folders"], page["songs"], page["next_offset"]),
                         ([], [], None))

    def test_a_list_that_is_gone(self):
        self.found(name="Attic")
        with self.assertRaisesRegex(DlnaError, "Attic could not open this list"):
            self.browser.browse(self.server, "nowhere")

    def test_an_unknown_server(self):
        with self.assertRaises(DlnaNotFound):
            DlnaBrowser().browse("uuid:unknown")

    def test_nonsense_details_are_left_out(self):
        self.found(answer=answer(didl(
            '<item id="1"><dc:title>Odd\x0b one</dc:title>'
            "<upnp:originalTrackNumber>-3</upnp:originalTrackNumber>"
            '<res protocolInfo="http-get:*:audio/x-flac:*" duration="soon" '
            f'sampleFrequency="{"9" * 5000}">http://x/file</res></item>'
            '<item><dc:title>No ID</dc:title></item>'
            '<container id="2"/>')))
        page = self.browser.browse(self.server)
        song = page["songs"][0]
        self.assertEqual(song["title"], "Odd one")
        for name in ("track_number", "duration_ms", "sample_rate_hz", "artist"):
            self.assertIsNone(song[name])
        self.assertEqual(page["folders"][0]["title"], "Untitled")
        self.assertEqual(page["other_count"], 1)

    def test_unreadable_answers(self):
        bomb = ('<!DOCTYPE d [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
                "<DIDL-Lite>&b;</DIDL-Lite>")
        for bad in ((200, "text/xml", b"hello"), (200, "text/xml", b"<a/>"),
                    answer("<DIDL-Lite><item"), answer(bomb)):
            with self.subTest(bad=bad[2][:40]):
                self.found(answer=bad)
                with self.assertRaisesRegex(DlnaError, "could not be read"):
                    self.browser.browse(self.server)

    def test_too_much_at_once(self):
        self.found()
        with mock.patch.object(dlna._fetch, "__kwdefaults__",
                               {**dlna._fetch.__kwdefaults__, "limit": 100}):
            with self.assertRaisesRegex(DlnaError, "too much"):
                self.browser.browse(self.server)

    def test_redirects_are_not_followed(self):
        fake = self.start()
        with self.assertRaises(DlnaError):
            dlna.describe("127.0.0.1", f"{fake.address}/moved")
        self.assertEqual(fake.requests, [("GET", "/moved")])

    def test_only_the_address_that_answered_is_contacted(self):
        with mock.patch("http.client.HTTPConnection") as connection:
            connection.return_value.connect.side_effect = OSError
            with self.assertRaises(DlnaError):
                dlna._fetch("192.168.1.5", "http://example.com:81/d.xml")
        self.assertEqual(connection.call_args.args, ("192.168.1.5", 81))
        with self.assertRaises(ValueError):
            dlna._fetch("93.184.216.34", "http://93.184.216.34/")
        for url in ("file:///etc/passwd", "https://192.168.1.5/", "http://x:99999/"):
            with self.subTest(url=url), self.assertRaises(DlnaError):
                dlna._fetch("192.168.1.5", url)

    def test_closing_ends_a_slow_request(self):
        self.found()
        with socket.create_server(("127.0.0.1", 0)) as silent:
            url = f"http://127.0.0.1:{silent.getsockname()[1]}/"
            timer = threading.Timer(0.3, self.browser.close)
            timer.start()
            self.addCleanup(timer.join)
            started = time.monotonic()
            with self.assertRaises(DlnaError):
                dlna._fetch("127.0.0.1", url, connections=self.browser._connections)
            self.assertLess(time.monotonic() - started, 5)


class ApiTests(DlnaCase):
    def setUp(self):
        self.start()
        library = mock.Mock()
        self.api = LocalHTTPAPI(
            config=HTTPAPIConfig(token="secret"), cached_library=library,
            dlna=self.browser,
        )
        self.api.start()
        self.addCleanup(self.api.stop)

    def ask(self, path, *, body=None, **query):
        request = Request(
            f"http://127.0.0.1:{self.api.port}/v1/local/dlna/{path}"
            + (f"?{urlencode(query)}" if query else ""),
            data=body, headers={"Authorization": "Bearer secret",
                                "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=10) as response:
            return response.headers.get_content_type(), response.read()

    def test_search_browse_and_cover(self):
        _type, data = self.ask("search", body=b"{}")
        server = json.loads(data)["servers"][0]["id"]
        _type, data = self.ask("browse", server=server, id="albums", limit=2)
        page = json.loads(data)
        self.assertEqual((len(page["folders"]), page["next_offset"]), (2, 2))
        kind, picture = self.ask("art", key=page["folders"][0]["art"])
        self.assertEqual(kind, "image/png")
        self.assertTrue(picture.startswith(b"\x89PNG"))
        # The app never sees where a server keeps its files.
        self.assertNotIn(b"http://", data)

    def test_errors(self):
        for expected, path, query in (
            (404, "browse", {"server": "uuid:unknown", "id": "0"}),
            (422, "browse", {"server": "uuid:pretend"}),
            (404, "art", {"key": "http://192.168.1.1/"}),
            (404, "elsewhere", {}),
        ):
            with self.subTest(path=path, query=query):
                with self.assertRaises(HTTPError) as caught:
                    self.ask(path, **query)
                self.assertEqual(caught.exception.code, expected)
                caught.exception.close()

    def test_without_dlna(self):
        self.api.dlna = None
        with self.assertRaises(HTTPError) as caught:
            self.ask("search", body=b"{}")
        self.assertEqual(caught.exception.code, 503)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
