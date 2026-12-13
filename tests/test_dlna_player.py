"""Playing from a DLNA server. The SR11 is a silent pretend one in this Mac."""
import json
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import unquote
from urllib.request import Request, urlopen

from streamsr11.dlna import DlnaBrowser, DlnaNotFound, Server, _song_uri
from streamsr11.dlna_player import MAX_QUEUE, DlnaPlayer, PlayerError
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from tests.fake_dlna import FakeDlnaServer, FakePlayer
from tests.test_dlna import free_port


class PlayerCase(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        server = FakeDlnaServer(albums=2, songs=4, search_port=self.port)
        server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        self.browser = DlnaBrowser(port=self.port, timeout=5, extra_seconds=0.2)
        self.addCleanup(self.browser.close)
        self.server = self.browser.search()["servers"][0]["id"]
        self.album = "album & 0"

    def sr11(self, **options):
        fake = FakePlayer(search_port=self.port, **options)
        fake.__enter__()
        self.addCleanup(fake.__exit__, None, None, None)
        return fake

    def player(self):
        self.p = DlnaPlayer(self.browser, port=self.port, interval=0.05, timeout=3)
        self.p.SETTLE = 0.4
        self.p.START_LIMIT = 2.0
        self.p.SURE = 0.6
        self.addCleanup(self.p.close)
        return self.p

    def both(self, **options):
        return self.sr11(**options), self.player()

    def until(self, check, what, limit=6):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.02)
        self.fail(f"not in time: {what}; {self.p.status()}")

    def playing(self, title, index):
        self.until(lambda: self.p.status()["state"] == "playing"
                   and self.p.status()["current"]["song"]["title"] == title
                   and self.p.status()["index"] == index, f"{title} plays")

    def armed(self, fake, ending):
        self.until(lambda: fake.next_uri.split("?")[0].endswith(ending)
                   if ending else not fake.next_uri, f"next is {ending}")


class PlayingTests(PlayerCase):
    def test_a_song_found_by_its_id(self):
        fake, p = self.both()
        songs = self.browser.songs(self.server, self.album)
        # A stale place is ignored when the id still names the song.
        p.play(self.server, self.album, 0, song_id=songs[2]["id"])
        self.playing("Song 03", 2)
        current = p.status()["current"]["song"]
        self.assertEqual((current["server"], current["list"]),
                         (self.server, self.album))
        p.add(self.server, self.album, song_id=songs[3]["id"])
        self.assertEqual(p.status()["count"], 5)
        self.assertEqual(p.queue()["entries"][-1]["song"]["title"], "Song 04")

    def test_a_song_that_is_gone(self):
        fake, p = self.both()
        with self.assertRaises(DlnaNotFound):
            p.play(self.server, self.album, song_id="no such song")
        # With a place to fall back on, the place is played.
        p.play(self.server, self.album, 1, song_id="no such song")
        self.playing("Song 02", 1)

    def test_an_album_from_a_song_on(self):
        fake, p = self.both()
        p.play(self.server, self.album, 1)
        self.playing("Song 02", 1)
        self.assertEqual(p.status()["count"], 4)
        self.assertEqual(p.status()["duration_ms"], 185_000)
        self.assertTrue(unquote(fake.uri).endswith("/file/song 0-1?a=1&b=2"), fake.uri)
        self.armed(fake, "0-2")
        # The SR11 goes on by itself; the old position is not shown.
        fake.jump_near_end()
        self.playing("Song 03", 2)
        self.assertLess(p.status()["position_ms"], 5000)
        self.armed(fake, "0-3")
        self.assertEqual(fake.actions.count("SetAVTransportURI"), 1)

    def test_the_last_song_ends_the_queue(self):
        fake, p = self.both()
        p.play(self.server, self.album, 3)
        self.playing("Song 04", 3)
        fake.jump_near_end()
        self.until(lambda: p.status()["state"] == "stopped", "end")
        self.assertIsNone(p.status()["problem"])
        self.assertEqual(p.status()["index"], 0)
        p.resume()
        self.playing("Song 01", 0)

    def test_goes_on_when_the_sr11_does_not(self):
        fake, p = self.both(takes_next=False)
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        fake.jump_near_end()
        self.playing("Song 02", 1)
        # Refused once; not asked again and again.
        time.sleep(0.4)
        self.assertLessEqual(fake.actions.count("SetNextAVTransportURI"), 2)

    def test_buttons(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        p.pause()
        self.assertEqual((p.status()["state"], fake.state), ("paused", "PAUSED_PLAYBACK"))
        time.sleep(0.2)
        self.assertEqual(p.status()["state"], "paused")
        p.resume()
        self.assertEqual(fake.state, "PLAYING")
        p.seek(90_000)
        self.assertEqual(p.status()["position_ms"], 90_000)
        self.until(lambda: p.status()["position_ms"] >= 91_000, "moves on")
        p.previous()  # well into the song: back to its start
        self.playing("Song 01", 0)
        self.assertLess(p.status()["position_ms"], 5000)
        p.next()
        self.playing("Song 02", 1)
        p.previous()
        self.playing("Song 01", 0)
        p.jump(p.queue()["entries"][3]["entry"])
        self.playing("Song 04", 3)
        before = list(fake.actions)
        p.next()  # nothing follows
        self.assertEqual(fake.actions, before)
        p.clear()
        self.assertEqual(fake.state, "STOPPED")
        self.assertEqual((p.status()["count"], p.status()["current"]), (0, None))

    def test_the_title_is_always_the_song_that_plays(self):
        # As happened on the real SR11 on quick clicks.
        fake, p = self.both()
        p.play(self.server, self.album)
        p.play(self.server, self.album)
        p.next()
        self.assertIn("0-1", unquote(fake.heard))
        self.playing("Song 02", 1)
        p.next()
        p.next()
        self.assertIn("0-3", unquote(fake.heard))
        self.playing("Song 04", 3)
        p.pause()
        p.jump(p.queue()["entries"][2]["entry"])
        self.assertIn("0-2", unquote(fake.heard))
        self.playing("Song 03", 2)

    def test_never_stopped_while_paused_or_opening(self):
        # A Stop while paused left the real SR11 without an answer.
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        p.pause()
        p.jump(p.queue()["entries"][3]["entry"])
        self.playing("Song 04", 3)
        self.assertIn("0-3", unquote(fake.heard))
        p.pause()
        p.play(self.server, self.album, 1)
        self.playing("Song 02", 1)
        self.assertIn("0-1", unquote(fake.heard))
        self.assertNotIn("Stop", fake.actions)
        p.pause()
        p.clear()
        self.assertEqual(fake.state, "PAUSED_PLAYBACK")
        p.play(self.server, self.album, 2)
        self.assertIn("0-2", unquote(fake.heard))
        p.clear()  # while the song is still being opened
        self.assertEqual(fake.state, "STOPPED")
        self.assertFalse(fake.stuck)

    def test_the_next_song_is_not_told_too_early(self):
        # Told while it opened a song, the real SR11 reported the next one.
        fake, p = self.both()
        for position in (0, 2, 1):
            p.play(self.server, self.album, position)
            self.playing(f"Song {position + 1:02}", position)
            self.armed(fake, f"0-{position + 1}")
            self.assertEqual(fake.uri, fake.heard)
            time.sleep(1.2)  # so that an old position is there to be seen
        self.assertEqual(p.status()["index"], 1)

    def test_the_next_song_is_not_told_right_after_a_pause(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        p.pause()
        time.sleep(0.8)
        p.resume()
        self.armed(fake, "0-1")
        self.assertEqual(fake.uri, fake.heard)
        p.pause()
        p.add(self.server, self.album, 3, upcoming=True)
        p.resume()
        self.armed(fake, "0-3")
        self.assertEqual(fake.uri, fake.heard)

    def test_choosing_just_as_the_next_song_begins(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        self.armed(fake, "0-1")
        with p._lock:  # it went on, and the app has not seen it yet
            fake.jump_near_end(0)
            self.assertIn("0-1", unquote(fake.heard))
            p.jump(p.queue()["entries"][0]["entry"])
        self.until(lambda: "0-0" in unquote(fake.heard), "corrected")
        self.playing("Song 01", 0)

    def test_a_next_song_named_too_early_is_corrected(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        self.armed(fake, "0-1")
        with fake._lock:
            fake._uri, fake._next = fake._next, ""
        self.until(lambda: "0-0" in unquote(fake.uri), "corrected")
        self.playing("Song 01", 0)
        self.assertEqual(p.status()["duration_ms"], 180_000)

    def test_choosing_right_after_seeking(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        p.seek(60_000)
        p.next()
        self.assertIn("0-1", unquote(fake.heard))
        self.playing("Song 02", 1)

    def test_a_shorter_queue(self):
        _fake, p = self.both()
        p.play(self.server, "songs", 7)
        self.playing("Song 04", 7)
        p.play(self.server, self.album, 1)
        self.playing("Song 02", 1)
        self.assertEqual(p.status()["count"], 4)

    def test_the_wrong_song_is_noticed(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        time.sleep(0.4)
        with p._lock, mock.patch.object(p, "_settle"):
            fake._open_at = time.monotonic() + 1
            p.next()
            fake._open_at = 0.0
        self.assertIn("0-0", unquote(fake.heard))
        self.until(lambda: "0-1" in unquote(fake.heard), "corrected")
        self.playing("Song 02", 1)

    def test_seeking_past_the_end_stays_in_the_song(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        p.seek(10**9)
        self.assertEqual(p.status()["position_ms"], 179_000)

    def test_changing_the_queue(self):
        fake, p = self.both()
        p.add(self.server, self.album, 0)
        self.assertEqual((p.status()["state"], p.status()["count"]), ("stopped", 1))
        self.assertEqual(fake.actions, [])  # adding never starts anything
        p.resume()
        self.playing("Song 01", 0)
        p.add(self.server, "album & 1")
        self.armed(fake, "1-0")
        p.add(self.server, self.album, 3, upcoming=True)
        self.armed(fake, "0-3")
        entries = p.queue()["entries"]
        self.assertEqual([e["song"]["title"] for e in entries],
                         ["Song 01", "Song 04", "Song 01", "Song 02", "Song 03", "Song 04"])
        self.assertNotIn("http", json.dumps(entries))
        p.remove(entries[1]["entry"])
        self.armed(fake, "1-0")
        with self.assertRaisesRegex(PlayerError, "is playing"):
            p.remove(entries[0]["entry"])
        for entry in entries[2:]:
            p.remove(entry["entry"])
        self.armed(fake, "")
        with self.assertRaises(DlnaNotFound):
            p.jump(entries[2]["entry"])

    def test_the_same_song_twice(self):
        fake, p = self.both()
        p.add(self.server, self.album, 0)
        p.add(self.server, self.album, 0)
        p.resume()
        self.playing("Song 01", 0)
        self.armed(fake, "0-0")
        p.seek(179_500)
        self.until(lambda: p.status()["index"] == 1, "second time")
        self.playing("Song 01", 1)

    def test_long_lists(self):
        self.browser.songs = mock.Mock(return_value=[
            {"position": place, "uri": "http://127.0.0.1/x", "title": str(place),
             "protocol_info": "http-get:*:audio/flac:*", "duration_ms": 180_000}
            for place in range(5000, 6000)])
        _fake, p = self.both()
        p.play(self.server, "songs", 5000)
        self.browser.songs.assert_called_with(self.server, "songs", 5000, MAX_QUEUE)
        self.playing("5000", 0)
        with self.assertRaisesRegex(PlayerError, "1,000"):
            p.add(self.server, "songs", 5001)


class TroubleTests(PlayerCase):
    def test_no_sr11(self):
        p = self.player()
        p._timeout = 0.3
        with self.assertRaisesRegex(PlayerError, "Turn its knob to DLNA"):
            p.play(self.server, self.album)
        self.assertEqual(p.status()["count"], 0)

    def test_other_players_are_left_alone(self):
        television, p = self.both(model="Living Room TV")
        p._timeout = 0.5
        with self.assertRaisesRegex(PlayerError, "Turn its knob to DLNA"):
            p.play(self.server, self.album)
        self.assertEqual(television.actions, [])

    def test_a_song_that_cannot_be_played(self):
        fake, p = self.both()
        fake.unplayable.add("0-1")
        p.play(self.server, self.album, 1)
        self.until(lambda: p.status()["state"] == "stopped", "gives up")
        self.assertIn("“Song 02”", p.status()["problem"])
        p.next()
        self.playing("Song 03", 2)
        self.assertIsNone(p.status()["problem"])

    def test_an_unplayable_next_song(self):
        fake, p = self.both()
        fake.unplayable.add("0-1")
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        self.armed(fake, "0-1")
        fake.jump_near_end()
        self.until(lambda: p.status()["state"] == "stopped", "gives up")
        self.assertIn("“Song 02”", p.status()["problem"])

    def test_stopped_elsewhere(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        time.sleep(0.5)
        fake.stop()
        self.until(lambda: p.status()["state"] == "stopped", "notices")
        self.assertIsNone(p.status()["problem"])
        self.assertEqual(p.status()["index"], 0)  # did not go on

    def test_another_app_takes_over(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        time.sleep(0.5)
        fake.play_something_else()
        self.until(lambda: p.status()["state"] == "stopped", "notices")
        self.assertIn("Another app", p.status()["problem"])
        before = list(fake.actions)
        time.sleep(0.3)
        self.assertEqual(fake.actions, before)  # and leaves it alone
        p.clear()
        self.assertEqual(fake.actions, before)

    def test_lost_and_back(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        fake.silent = True
        self.until(lambda: p.status()["state"] == "lost", "lost")
        self.assertIn("knob", p.status()["problem"])
        with self.assertRaises(PlayerError):
            p.next()
        fake.silent = False
        p.resume()
        self.until(lambda: p.status()["state"] == "playing", "back")

    def test_clearing_works_without_the_sr11(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        fake.silent = True
        with self.assertRaises(PlayerError):
            p.clear()
        self.assertEqual((p.status()["state"], p.status()["count"]), ("stopped", 0))

    def test_closing_leaves_the_music_on(self):
        fake, p = self.both()
        p.play(self.server, self.album)
        self.playing("Song 01", 0)
        started = time.monotonic()
        p.close()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(fake.state, "PLAYING")


class SongAddressTests(unittest.TestCase):
    server = Server("id", "n", None, "192.168.1.9", "http://192.168.1.9:8200/ctl", "t")

    def uri(self, text):
        return _song_uri(self.server, mock.Mock(text=text))

    def test_always_on_the_server(self):
        for given, expected in (
            ("http://192.168.1.9:8200/a/22.flac", "http://192.168.1.9:8200/a/22.flac"),
            ("http://nas.local:8200/22.flac?x=1&y=2", "http://192.168.1.9:8200/22.flac?x=1&y=2"),
            ("http://10.0.0.1/admin/reset", "http://192.168.1.9:80/admin/reset"),
            ("/MediaItems/22.flac", "http://192.168.1.9:8200/MediaItems/22.flac"),
            ("http://x:8200/a b/ü.flac", "http://192.168.1.9:8200/a%20b/%C3%BC.flac"),
            ("https://192.168.1.9/22.flac", None), ("file:///etc/hosts", None),
            ("http://x:99999/22.flac", None), ("http://x/", None), (None, None),
        ):
            with self.subTest(given=given):
                self.assertEqual(self.uri(given), expected)


class ApiTests(PlayerCase):
    def setUp(self):
        super().setUp()
        self.fake, p = self.both()
        self.api = LocalHTTPAPI(
            config=HTTPAPIConfig(token="secret"), cached_library=mock.Mock(),
            dlna=self.browser, dlna_player=p,
        )
        self.api.start()
        self.addCleanup(self.api.stop)

    def ask(self, path, body=None):
        request = Request(
            f"http://127.0.0.1:{self.api.port}/v1/local/dlna/{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer secret",
                     "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def test_everything_the_app_uses(self):
        place = {"server": self.server, "id": self.album}
        self.assertEqual(self.ask("player")["count"], 0)
        answer = self.ask("player/play", {**place, "position": 1})
        self.assertEqual((answer["index"], answer["count"]), (1, 4))
        self.playing("Song 02", 1)
        self.assertEqual(self.ask("player/add", {**place, "position": 0})["count"], 5)
        self.assertEqual(self.ask("player/add", {**place, "upcoming": True})["count"], 9)
        self.assertEqual(self.ask("player/pause", {})["state"], "paused")
        self.assertEqual(self.ask("player/resume", {})["state"], "playing")
        self.assertEqual(self.ask("player/seek", {"position_ms": 60_000})["position_ms"], 60_000)
        self.assertEqual(self.ask("player/next", {})["index"], 2)
        self.assertEqual(self.ask("player/previous", {})["index"], 1)
        entries = self.ask("player/queue")["entries"]
        self.assertEqual(self.ask("player/jump", {"entry": entries[8]["entry"]})["index"], 8)
        self.assertEqual(self.ask("player/remove", {"entry": entries[0]["entry"]})["index"], 7)
        self.assertEqual(self.ask("player/clear", {})["count"], 0)

    def test_a_favourite_song_by_its_id(self):
        place = {"server": self.server, "id": self.album}
        songs = self.browser.songs(self.server, self.album)
        answer = self.ask("player/play", {**place, "song": songs[2]["id"]})
        self.assertEqual((answer["index"], answer["count"]), (2, 4))
        self.playing("Song 03", 2)
        current = self.ask("player")["current"]["song"]
        self.assertEqual((current["server"], current["list"]), (self.server, self.album))
        self.assertNotIn("uri", current)
        answer = self.ask("player/add", {**place, "song": songs[0]["id"]})
        self.assertEqual(answer["count"], 5)

    def test_errors(self):
        for expected, path, body in (
            (404, "player/jump", {"entry": 99}), (422, "player/jump", {"entry": "1"}),
            (422, "player/seek", {"position_ms": -1}), (422, "player/seek", {}),
            (422, "player/play", {"server": self.server}),
            (422, "player/play", {"server": self.server, "id": "x", "position": True}),
            (404, "player/play", {"server": self.server, "id": self.album, "position": 50}),
            (404, "player/play", {"server": self.server, "id": self.album, "song": "gone"}),
            (422, "player/play", {"server": self.server, "id": self.album, "song": ""}),
            (422, "player/add", {"server": self.server, "id": self.album, "song": 3}),
            (502, "player/seek", {"position_ms": 5}), (404, "player/dance", {}),
        ):
            with self.subTest(path=path, body=body):
                with self.assertRaises(HTTPError) as caught:
                    self.ask(path, body)
                self.assertEqual(caught.exception.code, expected)
                caught.exception.close()


if __name__ == "__main__":
    unittest.main()
