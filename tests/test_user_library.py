"""Offline tests for favourites, play history and genre grouping."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from streamsr11.cached_library import CachedLibrary
from streamsr11.genre_groups import UNKNOWN, combined_groups, genre_groups
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library_engine import MusicLibrary
from streamsr11.user_library import (
    DlnaFavourite,
    PlayRecorder,
    UserLibrary,
    UserLibraryError,
    UserLibraryStore,
)

from tests.test_cached_library import _snapshot


ALBUMS = [
    ("Mira", [
        ("Sky Is Glowing", "Bob", {"genre": "Reggae"}),
        ("Mira", "Bob", {"genre": "Roots Reggae"}),
    ]),
    ("Twice", [
        ("Same", "Ann", {"genre": "Alternative-Rock"}),
        ("Same", "Ann", {"genre": "Alt. Rock"}),
    ]),
    ("Odd", [("Mystery", "Zed", {"genre": "未知风格"})]),
]


class GenreGroupTests(unittest.TestCase):
    def test_spellings_share_a_group(self):
        for tag in ("Alternative Rock", "Alternative-Rock", "Alt. Rock",
                    "AlternRock"):
            self.assertEqual(genre_groups(tag), ("Alternative",), tag)
        self.assertEqual(genre_groups("Джаз"), ("Jazz",))
        self.assertEqual(genre_groups("Jazz;Jazz"), ("Jazz",))

    def test_combined_tags_join_every_group(self):
        self.assertEqual(
            genre_groups("Funk/Soul/Reggae"), ("Reggae & Ska", "Soul & Funk"),
        )
        self.assertEqual(
            genre_groups("Soul - Funk"), ("Soul & Funk",),
        )
        # An ampersand inside a name is not a separator.
        self.assertEqual(genre_groups("Rock & Roll"), ("Rock & Roll",))
        self.assertEqual(genre_groups("Stage & Screen"), ("Soundtrack",))

    def test_unknown_and_unrecognised(self):
        for tag in (None, "", "  ", "未知风格", "Other"):
            self.assertEqual(genre_groups(tag), (UNKNOWN,))
        self.assertEqual(genre_groups("Christmas"), ("Christmas",))
        self.assertEqual(combined_groups(["Other", "Jazz"]), ("Jazz",))
        self.assertEqual(combined_groups([]), (UNKNOWN,))


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.cached = self.open_library("catalogue.sqlite", ALBUMS)
        self.clock = 0
        self.store = UserLibraryStore(
            self.directory / "user.sqlite", clock=self.tick,
        ).open()
        self.addCleanup(self.store.close)
        self.user = UserLibrary(library=self.cached, store=self.store)

    def tick(self):
        self.clock += 1
        return f"2026-12-10T10:00:{self.clock:02d}+00:00"

    def open_library(self, name, albums):
        path = self.directory / name
        library = MusicLibrary(path)
        library.import_catalogue(_snapshot(albums))
        library.close()
        cached = CachedLibrary(path, profile_key="mac-profile")
        self.addCleanup(cached.close)
        return cached

    def album_id(self, name, library=None):
        items = (library or self.cached).albums(limit=100)["items"]
        return next(item["id"] for item in items if item["name"] == name)


class FavouriteTests(_Case):
    def test_album_genre_groups(self):
        groups = {
            item["name"]: item["genre_groups"]
            for item in self.cached.albums(limit=100)["items"]
        }
        self.assertEqual(groups, {
            "Mira": ["Reggae & Ska"], "Twice": ["Alternative"],
            "Odd": [UNKNOWN],
        })

    def test_add_and_remove_each_kind(self):
        album = self.album_id("Mira")
        track = self.cached.album(album)["tracks"][0]
        self.user.set_favourite("album", album, True)
        self.user.set_favourite("album", album, True)  # twice is harmless
        self.user.set_favourite("artist", track["artist_id"], True)
        value = self.user.set_favourite("track", track["id"], True)
        self.assertEqual(value["album_ids"], [album])
        self.assertEqual(value["artist_ids"], [track["artist_id"]])
        self.assertEqual(value["track_ids"], [track["id"]])
        self.assertEqual(value["tracks"][0]["title"], track["title"])
        value = self.user.set_favourite("album", album, False)
        self.assertEqual(value["albums"], [])
        self.assertEqual(len(value["tracks"]), 1)

    def test_duplicate_copies_are_one_favourite(self):
        tracks = self.cached.album(self.album_id("Twice"))["tracks"]
        value = self.user.set_favourite("track", tracks[1]["id"], True)
        self.assertEqual(len(value["tracks"]), 1)
        self.assertEqual(
            set(value["track_ids"]), {item["id"] for item in tracks},
        )

    def test_names_survive_a_new_catalogue(self):
        self.user.set_favourite("album", self.album_id("Mira"), True)
        self.user.set_favourite("album", self.album_id("Odd"), True)
        self.store.add_play("Mira", "Bob", "Mira")
        rebuilt = self.open_library(
            "second.sqlite", [("New", [("N", "N", {})])] + ALBUMS[:2],
        )
        user = UserLibrary(library=rebuilt, store=self.store)
        value = user.favourites()
        self.assertEqual(value["album_ids"], [self.album_id("Mira", rebuilt)])
        self.assertEqual([item["name"] for item in value["missing"]], ["Odd"])
        self.assertEqual(
            user.history()["tracks"][0]["track"]["title"], "Mira",
        )

    def test_unknown_items_are_refused(self):
        with self.assertRaises(ValueError):
            self.user.set_favourite("genre", 1, True)
        with self.assertRaises(Exception):
            self.user.set_favourite("track", 9999, True)
        self.assertEqual(self.store.favourites(), [])

    def test_newer_or_broken_file_is_refused_untouched(self):
        newer = self.directory / "newer.sqlite"
        connection = sqlite3.connect(newer)
        connection.execute("PRAGMA user_version = 99")
        connection.close()
        broken = self.directory / "broken.sqlite"
        broken.write_bytes(b"not a database" * 100)
        for path in (newer, broken):
            before = path.read_bytes()
            with self.assertRaises(UserLibraryError):
                UserLibraryStore(path).open()
            self.assertEqual(path.read_bytes(), before)


def _dlna_song(**changes):
    fields = dict(
        kind="track", server_id="uuid:server-1", object_id="64$1$2",
        list_id="64$1", server_name="Shelf NAS", title="Mira",
        artist="Bob", album="Mira", duration_ms=185_000,
    )
    fields.update(changes)
    return DlnaFavourite(**fields)


class DlnaFavouriteTests(_Case):
    def test_add_and_remove_songs_and_albums(self):
        self.user.set_dlna_favourite(_dlna_song(), True)
        self.user.set_dlna_favourite(_dlna_song(), True)  # twice is harmless
        album = _dlna_song(kind="album", object_id="64$1", title="Mira",
                           album=None, duration_ms=None)
        value = self.user.set_dlna_favourite(album, True)
        self.assertEqual(
            [item["id"] for item in value["dlna"]["tracks"]], ["64$1$2"],
        )
        self.assertEqual(value["dlna"]["tracks"][0]["list"], "64$1")
        self.assertEqual(value["dlna"]["tracks"][0]["server_name"], "Shelf NAS")
        self.assertEqual(
            [item["id"] for item in value["dlna"]["albums"]], ["64$1"],
        )
        value = self.user.set_dlna_favourite(_dlna_song(), False)
        self.assertEqual(value["dlna"]["tracks"], [])
        self.assertEqual(len(value["dlna"]["albums"]), 1)

    def test_same_song_on_two_servers_is_two_favourites(self):
        self.user.set_dlna_favourite(_dlna_song(), True)
        value = self.user.set_dlna_favourite(
            _dlna_song(server_id="uuid:server-2"), True,
        )
        self.assertEqual(len(value["dlna"]["tracks"]), 2)

    def test_kept_apart_from_drive_favourites(self):
        # A DLNA song named like a song on the SR11's drive hearts only itself.
        value = self.user.set_dlna_favourite(_dlna_song(), True)
        self.assertEqual(value["track_ids"], [])
        self.assertEqual(value["tracks"], [])
        album = self.album_id("Mira")
        value = self.user.set_favourite("album", album, True)
        self.assertEqual(value["album_ids"], [album])
        self.assertEqual(value["dlna"]["albums"], [])
        value = self.user.set_dlna_favourite(_dlna_song(), False)
        self.assertEqual(value["album_ids"], [album])

    def test_invalid_entries_are_refused(self):
        for changes in ({"kind": "artist"}, {"server_id": ""},
                        {"title": None}, {"duration_ms": -1},
                        {"object_id": "x" * 9000}):
            with self.assertRaises(ValueError, msg=changes):
                _dlna_song(**changes)

    def test_existing_favourites_file_gains_the_table_untouched(self):
        # A file saved by 0.3.4, before DLNA favourites.
        path = self.directory / "old.sqlite"
        connection = sqlite3.connect(path)
        connection.executescript("""
            CREATE TABLE favourites (
                kind TEXT NOT NULL CHECK(kind IN ('album','artist','track')),
                name_key TEXT NOT NULL, name TEXT NOT NULL, artist TEXT,
                album TEXT, created_at TEXT NOT NULL,
                PRIMARY KEY(kind, name_key));
            CREATE TABLE plays (
                id INTEGER PRIMARY KEY AUTOINCREMENT, played_at TEXT NOT NULL,
                title TEXT NOT NULL, artist TEXT, album TEXT);
            INSERT INTO favourites VALUES
                ('album', '["mira", "bob"]', 'Mira', 'Bob', NULL,
                 '2026-12-01T10:00:00+00:00');
            INSERT INTO plays(played_at, title, artist, album) VALUES
                ('2026-12-01T10:00:00+00:00', 'Mira', 'Bob', 'Mira');
            PRAGMA user_version = 1;
        """)
        connection.close()
        store = UserLibraryStore(path).open()
        self.addCleanup(store.close)
        self.assertEqual([f.name for f in store.favourites()], ["Mira"])
        self.assertEqual(store.play_count(), 1)
        store.set_dlna_favourite(_dlna_song())
        self.assertEqual(len(store.dlna_favourites()), 1)
        version = store._execute("PRAGMA user_version")[0][0]
        # Unchanged, so that an older Stream SR11 can still open the file.
        self.assertEqual(version, 1)
        user = UserLibrary(library=self.cached, store=store)
        self.assertEqual(user.favourites()["album_ids"], [self.album_id("Mira")])


class HistoryTests(_Case):
    def setUp(self):
        super().setUp()
        self.recorder = PlayRecorder(
            controller=None, library=self.cached, store=self.store,
        )

    def play(self, track_id, start, stop, **changes):
        """Feed one look per second; return how many plays were saved."""
        saved = 0
        for position in range(start, stop + 1, 1000):
            values = dict(
                connected=True, track_id=track_id, state=0,
                progress_ms=position, progress_freshness="fresh",
                title=None, artist=None, album=None, duration_ms=200_000,
            )
            values.update(changes)
            saved += self.recorder.observe(SimpleNamespace(**values))
        return saved

    def test_counts_once_after_thirty_seconds(self):
        self.assertEqual(self.play(1, 0, 29_000), 0)
        self.assertEqual(self.play(1, 30_000, 190_000), 1)
        play = self.store.plays()[0]
        self.assertEqual(
            (play.title, play.artist, play.album),
            ("Sky Is Glowing", "Bob", "Mira"),
        )

    def test_skipped_paused_and_stale_do_not_count(self):
        self.play(1, 0, 20_000)
        self.play(2, 0, 20_000)
        self.play(3, 0, 60_000, state=1)
        self.play(4, 0, 60_000, progress_freshness="stale")
        self.play(5, 0, 60_000, connected=False)
        self.assertEqual(self.store.play_count(), 0)

    def test_seeking_is_not_listening(self):
        self.play(1, 0, 10_000)
        self.assertEqual(self.play(1, 150_000, 160_000), 0)

    def test_repeat_counts_again_but_reconnect_does_not(self):
        self.assertEqual(self.play(1, 0, 100_000), 1)
        self.play(1, 100_000, 101_000, connected=False)
        self.assertEqual(self.play(1, 110_000, 190_000), 0)
        self.assertEqual(self.play(1, 0, 60_000), 1)

    def test_short_song_counts_at_half(self):
        self.assertEqual(self.play(1, 0, 13_000, duration_ms=20_000), 1)

    def test_other_title_uses_the_devices_names(self):
        self.play(1, 0, 40_000, title="Else", artist="Who", album="Where")
        play = self.store.plays()[0]
        self.assertEqual((play.title, play.artist), ("Else", "Who"))
        entry = self.user.history()["tracks"][0]
        self.assertIsNone(entry["track"])
        self.assertEqual(entry["album"], "Where")

    def test_history_newest_first_with_each_album_once(self):
        for title, artist, album in (
            ("Sky Is Glowing", "Bob", "Mira"), ("Mystery", "Zed", "Odd"),
            ("Mira", "Bob", "Mira"),
        ):
            self.store.add_play(title, artist, album)
        value = self.user.history(limit=2)
        self.assertEqual(
            [item["title"] for item in value["tracks"]], ["Mira", "Mystery"],
        )
        self.assertEqual(
            [item["album"]["name"] for item in value["albums"]],
            ["Mira", "Odd"],
        )
        self.assertEqual(value["total"], 3)
        self.assertEqual(self.user.clear_history()["total"], 0)

    def test_recorder_thread_survives_errors(self):
        class Broken:
            def now_playing(self):
                raise RuntimeError("no service")
        recorder = PlayRecorder(
            controller=Broken(), library=self.cached, store=self.store,
            poll_interval=0.2,
        )
        recorder.start()
        thread = recorder._thread
        thread.join(0.5)
        self.assertTrue(thread.is_alive())
        recorder.stop()
        self.assertFalse(thread.is_alive())
        self.assertIn("no service", recorder.last_error)


class UserAPITests(_Case):
    def start(self, user):
        api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(token="test-token", shutdown_service=False),
            cached_library=self.cached, user_library=user,
        )
        api.start()
        self.addCleanup(api.stop)
        return api.port

    def request(self, port, path, body=None):
        connection = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            headers = {"Authorization": "Bearer test-token"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(
                "GET" if body is None else "POST", path,
                body=None if body is None else json.dumps(body),
                headers=headers,
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_routes(self):
        port = self.start(self.user)
        path = "/v1/local/user/favourites"
        album = self.album_id("Mira")
        status, value = self.request(
            port, path, {"kind": "album", "id": album, "favourite": True},
        )
        self.assertEqual((status, value["album_ids"]), (200, [album]))
        self.assertEqual(self.request(port, path)[1], value)
        for body, expected in (
            ({"kind": "album", "id": album}, 422),
            ({"kind": "genre", "id": 1, "favourite": True}, 422),
            ({"kind": "album", "id": 9999, "favourite": True}, 404),
            ({"kind": "track", "id": 9999, "favourite": True}, 404),
        ):
            self.assertEqual(self.request(port, path, body)[0], expected, body)
        dlna = {
            "kind": "track", "server": "uuid:server-1", "id": "64$1$2",
            "list": "64$1", "server_name": "Shelf NAS", "title": "Mira",
            "artist": "Bob", "duration_ms": 185000, "favourite": True,
        }
        status, value = self.request(port, path + "/dlna", dlna)
        self.assertEqual(status, 200)
        self.assertEqual(value["dlna"]["tracks"][0]["id"], "64$1$2")
        self.assertEqual(value["album_ids"], [album])
        for changes in ({"favourite": None}, {"kind": "genre"},
                        {"server": ""}, {"list": None}, {"artist": ""},
                        {"duration_ms": "long"}):
            body = dict(dlna, **changes)
            self.assertEqual(
                self.request(port, path + "/dlna", body)[0], 422, changes,
            )
        status, value = self.request(port, path + "/dlna",
                                     dict(dlna, favourite=False))
        self.assertEqual(value["dlna"]["tracks"], [])
        self.store.add_play("Mira", "Bob", "Mira")
        status, value = self.request(port, "/v1/local/user/history?limit=5")
        self.assertEqual((status, value["total"]), (200, 1))
        status, value = self.request(port, "/v1/local/user/history/clear", {})
        self.assertEqual((status, value["total"]), (200, 0))

    def test_unavailable_store_leaves_browsing_working(self):
        port = self.start(None)
        self.assertEqual(
            self.request(port, "/v1/local/user/favourites")[0], 503,
        )
        self.assertEqual(self.request(port, "/v1/local/albums")[0], 200)


if __name__ == "__main__":
    unittest.main()
