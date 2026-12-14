"""Offline tests for saved playlists, with an invented library."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from streamsr11.cached_library import CachedLibrary
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library_engine import MusicLibrary
from streamsr11.playlists import (
    MAX_NAME,
    PlaylistError,
    PlaylistNotFound,
    Playlists,
    PlaylistStore,
)

from tests.test_cached_library import _snapshot


ALBUMS = [
    ("Harbour Lights", [
        ("Low Tide", "Ann Marlow", {}),
        ("Gulls", "Ann Marlow", {}),
        ("Pier", "Ann Marlow", {}),
    ]),
    ("Night Shift", [("Neon", "The Pylons", {})]),
]


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.cached = self.open_library("catalogue.sqlite", ALBUMS)
        self.clock = 0
        self.store = PlaylistStore(
            self.directory / "playlists.sqlite", clock=self.tick,
        ).open()
        self.addCleanup(self.store.close)
        self.lists = Playlists(library=self.cached, store=self.store)

    def tick(self):
        self.clock += 1
        return f"2026-12-13T10:00:{self.clock:02d}+00:00"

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

    def tracks(self, album, library=None):
        library = library or self.cached
        return library.album(self.album_id(album, library))["tracks"]


class PlaylistTests(_Case):
    def titles(self, value):
        return [song["title"] for song in value["songs"]]

    def test_rapid_edits_are_visible_to_the_sidebar(self):
        store = PlaylistStore(self.directory / "rapid.sqlite").open()
        self.addCleanup(store.close)
        lists = Playlists(library=self.cached, store=store)
        value = lists.create("Rapid", album_id=self.album_id("Harbour Lights"))
        moved = lists.move(value["id"], value["songs"][0]["entry"], 2)
        self.assertNotEqual(value["updated_at"], moved["updated_at"])
        self.assertEqual(moved["updated_at"], lists.summaries()["playlists"][0]["updated_at"])

    def test_create_rename_delete(self):
        value = self.lists.create("  Sunday   morning ")
        self.assertEqual(value["name"], "Sunday morning")
        self.assertEqual(value["songs"], [])
        value = self.lists.rename(value["id"], "Late nights")
        self.assertEqual(value["name"], "Late nights")
        self.lists.create("ambient")
        names = [item["name"] for item in self.lists.summaries()["playlists"]]
        self.assertEqual(names, ["ambient", "Late nights"])  # by name
        remaining = self.lists.delete(value["id"])["playlists"]
        self.assertEqual([item["name"] for item in remaining], ["ambient"])
        with self.assertRaises(PlaylistNotFound):
            self.lists.detail(value["id"])

    def test_names_are_checked(self):
        for name in ("", "   ", None, "x" * (MAX_NAME + 1)):
            with self.assertRaises(ValueError, msg=name):
                self.lists.create(name)
        self.assertEqual(self.lists.summaries()["playlists"], [])

    def test_add_songs_and_albums_in_order(self):
        neon = self.tracks("Night Shift")[0]
        value = self.lists.create("Mix", [neon["id"]])
        value = self.lists.add(value["id"], album_id=self.album_id("Harbour Lights"))
        self.assertEqual(self.titles(value), ["Neon", "Low Tide", "Gulls", "Pier"])
        self.assertEqual(value["songs"][0]["track"]["device_track_id"],
                         neon["device_track_id"])
        # The same song twice is allowed.
        value = self.lists.add(value["id"], [neon["id"]])
        self.assertEqual(self.titles(value)[-1], "Neon")
        self.assertEqual(self.lists.summaries()["playlists"][0]["count"], 5)

    def test_reorder_and_remove(self):
        value = self.lists.create(
            "Harbour", album_id=self.album_id("Harbour Lights"))
        entries = [song["entry"] for song in value["songs"]]
        value = self.lists.move(value["id"], entries[2], 0)
        self.assertEqual(self.titles(value), ["Pier", "Low Tide", "Gulls"])
        value = self.lists.move(value["id"], entries[2], 99)
        self.assertEqual(self.titles(value), ["Low Tide", "Gulls", "Pier"])
        value = self.lists.remove(value["id"], entries[1])
        self.assertEqual(self.titles(value), ["Low Tide", "Pier"])
        with self.assertRaises(PlaylistNotFound):
            self.lists.remove(value["id"], entries[1])
        other = self.lists.create("Other")
        with self.assertRaises(PlaylistNotFound):
            self.lists.move(other["id"], entries[0], 0)

    def test_songs_survive_a_new_scan(self):
        value = self.lists.create(
            "Harbour", album_id=self.album_id("Harbour Lights"))
        value = self.lists.add(value["id"], [self.tracks("Night Shift")[0]["id"]])
        # A new scan: ids change, one album is gone, one song moved.
        rebuilt = self.open_library("second.sqlite", [
            ("New", [("Fresh", "Nobody", {})]),
            ("Harbour Lights", [("Pier", "Ann Marlow", {}),
                                ("Low Tide", "Ann Marlow", {}),
                                ("Gulls", "Ann Marlow", {})]),
        ])
        lists = Playlists(library=rebuilt, store=self.store)
        value = lists.detail(value["id"])
        self.assertEqual(self.titles(value), ["Low Tide", "Gulls", "Pier", "Neon"])
        new_ids = {track["title"]: track["id"]
                   for track in self.tracks("Harbour Lights", rebuilt)}
        self.assertEqual(value["songs"][0]["track"]["id"], new_ids["Low Tide"])
        # Kept for when it returns.
        self.assertIsNone(value["songs"][3]["track"])
        self.assertEqual(value["missing_count"], 1)

    def test_selected_take_survives_reopening_rescan_and_temporary_removal(self):
        first = ("Song", "Artist", {"track_number": 1, "duration_ms": 120000})
        second = ("Song", "Artist", {"track_number": 2, "duration_ms": 240000})
        original = self.open_library("takes.sqlite", [("Record", [first, second])])
        lists = Playlists(library=original, store=self.store)
        selected = self.tracks("Record", original)[1]["id"]
        value = lists.create("Mix", [selected])
        self.assertEqual(value["songs"][0]["track"]["id"], selected)
        value = lists.add(value["id"], album_id=self.album_id("Record", original))
        self.assertEqual([s["track"]["duration_ms"] for s in value["songs"]],
                         [240000, 120000, 240000])
        self.store.close()
        self.store.open()
        self.assertEqual(lists.detail(value["id"]), value)
        lists.library = self.open_library("gone.sqlite", [("Record", [first])])
        missing = lists.detail(value["id"])
        self.assertEqual(missing["missing_count"], 2)
        self.assertIsNone(missing["songs"][0]["track"])
        lists.library = self.open_library("back.sqlite", [("Record", [second, first])])
        restored = lists.detail(value["id"])
        self.assertEqual([s["track"]["device_track_id"] for s in restored["songs"]],
                         [1, 2, 1])

    def test_each_recording_hint_distinguishes_takes_after_ids_change(self):
        for field, a, b in (("disc_number", 1, 2), ("track_number", 1, 2),
                            ("duration_ms", 120000, 240000),
                            ("file_path", "/example/first", "/example/second")):
            with self.subTest(field=field):
                pair = [("Song", "Artist", {field: v}) for v in (a, b)]
                lib = self.open_library(field + ".sqlite", [("Record", pair)])
                lists = Playlists(library=lib, store=self.store)
                value = lists.create("Mix", [self.tracks("Record", lib)[1]["id"]])
                lists.library = self.open_library(field + "-new.sqlite",
                                                  [("Record", pair[::-1])])
                result = lists.detail(value["id"])
                self.assertEqual(result["songs"][0]["track"]["device_track_id"], 1)
                self.assertNotIn("/example/", json.dumps(result))
                self.assertNotIn("path_hash", json.dumps(result))
        self.store.close()
        self.assertNotIn(b"/example/", self.store.path.read_bytes())

    def test_identical_takes_use_device_id_only_in_original_catalogue(self):
        song = ("Song", "Artist", {})
        lib = self.open_library("same.sqlite", [("Record", [song, song])])
        lists = Playlists(library=lib, store=self.store)
        value = lists.create("Mix", [self.tracks("Record", lib)[1]["id"]])
        self.assertEqual(value["songs"][0]["track"]["device_track_id"], 2)
        lists.library = self.open_library("one.sqlite", [("Record", [song])])
        self.assertIsNone(lists.detail(value["id"])["songs"][0]["track"])

    def test_build_16_rows_preserve_order_and_never_guess_between_takes(self):
        value = self.lists.create("Legacy", album_id=self.album_id("Harbour Lights"))
        self.store.close()
        db = sqlite3.connect(self.store.path)
        db.execute("DROP TABLE playlist_recordings")  # original Build 16 schema
        db.close()
        self.store.open()
        self.assertEqual(self.lists.detail(value["id"]), value)
        rows = ALBUMS[0][1]
        self.lists.library = self.open_library("more.sqlite", [
            ("Harbour Lights", rows + [rows[0]]),
        ])
        result = self.lists.detail(value["id"])
        self.assertEqual(self.titles(result), self.titles(value))
        self.assertEqual(result["missing_count"], 1)
        self.assertIsNone(result["songs"][0]["track"])

    def test_unknown_songs_add_nothing(self):
        value = self.lists.create("Mix")
        with self.assertRaises(Exception):
            self.lists.add(value["id"], [9999])
        with self.assertRaises(ValueError):
            self.lists.add(value["id"])
        self.assertEqual(self.lists.detail(value["id"])["songs"], [])
        with self.assertRaises(Exception):
            self.lists.create("Broken", [9999])
        self.assertEqual(len(self.lists.summaries()["playlists"]), 1)

    def test_newer_or_broken_file_is_refused_untouched(self):
        newer = self.directory / "newer.sqlite"
        connection = sqlite3.connect(newer)
        connection.execute("PRAGMA user_version = 99")
        connection.close()
        broken = self.directory / "broken.sqlite"
        broken.write_bytes(b"not a database" * 100)
        for path in (newer, broken):
            before = path.read_bytes()
            with self.assertRaises(PlaylistError):
                PlaylistStore(path).open()
            self.assertEqual(path.read_bytes(), before)

    def test_reopened(self):
        value = self.lists.create(
            "Harbour", album_id=self.album_id("Harbour Lights"))
        self.store.close()
        store = PlaylistStore(self.directory / "playlists.sqlite").open()
        self.addCleanup(store.close)
        lists = Playlists(library=self.cached, store=store)
        self.assertEqual(self.titles(lists.detail(value["id"])),
                         ["Low Tide", "Gulls", "Pier"])


class PlaylistAPITests(_Case):
    def start(self, playlists):
        api = LocalHTTPAPI(
            config=HTTPAPIConfig(token="test-token"),
            cached_library=self.cached, playlists=playlists,
        )
        api.start()
        self.addCleanup(api.stop)
        return api.port

    def request(self, port, path, body=None):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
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
        port = self.start(self.lists)
        base = "/v1/local/user/playlists"
        status, value = self.request(port, base, {
            "name": "Harbour", "album_id": self.album_id("Harbour Lights"),
        })
        self.assertEqual((status, value["count"]), (200, 3))
        playlist = f"{base}/{value['id']}"
        neon = self.tracks("Night Shift")[0]["id"]
        status, value = self.request(port, playlist + "/add", {"track_ids": [neon]})
        self.assertEqual((status, value["count"]), (200, 4))
        entries = [song["entry"] for song in value["songs"]]
        status, value = self.request(
            port, playlist + "/move", {"entry": entries[3], "index": 0})
        self.assertEqual(value["songs"][0]["title"], "Neon")
        status, value = self.request(
            port, playlist + "/remove", {"entry": entries[0]})
        self.assertEqual(value["count"], 3)
        status, value = self.request(port, playlist + "/rename", {"name": "Sea"})
        self.assertEqual(value["name"], "Sea")
        self.assertEqual(self.request(port, playlist)[1]["name"], "Sea")
        status, value = self.request(port, base)
        self.assertEqual([item["name"] for item in value["playlists"]], ["Sea"])
        for path, body, expected in (
            (base, {"name": ""}, 422),
            (base, {"name": "x", "track_ids": ["1"]}, 422),
            (base, {"name": "x", "track_ids": [9999]}, 404),
            (playlist + "/move", {"entry": entries[1], "index": -1}, 422),
            (playlist + "/remove", {"entry": 9999}, 404),
            (playlist + "/add", {}, 422),
            (playlist + "/dance", {}, 404),
            (f"{base}/0/rename", {"name": "x"}, 422),
            (f"{base}/999/rename", {"name": "x"}, 404),
        ):
            self.assertEqual(self.request(port, path, body)[0], expected, (path, body))
        self.assertEqual(self.request(port, f"{base}/abc")[0], 422)
        status, value = self.request(port, playlist + "/delete", {})
        self.assertEqual((status, value["playlists"]), (200, []))
        self.assertEqual(self.request(port, playlist)[0], 404)

    def test_unavailable_store_leaves_browsing_working(self):
        port = self.start(None)
        self.assertEqual(self.request(port, "/v1/local/user/playlists")[0], 503)
        self.assertEqual(self.request(port, "/v1/local/albums")[0], 200)


if __name__ == "__main__":
    unittest.main()
