from types import SimpleNamespace
import unittest

from streamsr11.cached_library import CachedLibrary
from streamsr11.observation import PlaybackObservationStore
from streamsr11.service import _now_playing
from streamsr11.song_details import (
    SongDetailsError,
    SongDetailsRecorder,
    SongDetailsStore,
    details_from_status,
)
from tests.test_user_library import _Case

# The shape of a real status message (captured 4 December 2026).
SONG = {
    "id": 1, "pos_id": 2, "song_name": "Sky Is Glowing",
    "song_duration_time": 147000, "song_sample_rate": 44100,
    "song_encoding_rate": 16, "song_bit_rate": 1411, "song_artist_name": "Bob",
    "song_album_name": "Mira", "song_style_name": "Jazz", "song_track": 15,
    "song_channel": 2, "is_sacd": False, "is_cue": False, "is_dsd": False,
}
DETAILS = {
    "duration_ms": 147000, "sample_rate_hz": 44100, "bit_depth": 16,
    "bit_rate_kbps": 1411, "channel_count": 2, "is_dsd": False,
    "is_sacd": False,
}


class StatusTests(unittest.TestCase):
    def test_reads_only_believable_values(self):
        self.assertEqual(details_from_status(SONG), DETAILS)
        self.assertEqual(details_from_status({
            "song_duration_time": 0, "song_sample_rate": "44100",
            "song_encoding_rate": 500, "song_bit_rate": -1,
            "song_channel": True, "is_dsd": "false",
        }), {})

    def test_details_follow_the_song(self):
        store = PlaybackObservationStore(clock=lambda: 1.0)
        store.mark_connected(1)
        store.observe_status({"song": SONG, "state": 0}, generation=1)
        self.assertEqual(store.snapshot().details, DETAILS)
        # A short update about the same song keeps what is known.
        store.observe_status({"song": {"id": 1}}, generation=1)
        self.assertEqual(store.snapshot().details, DETAILS)
        # The next song never inherits them.
        store.observe_status({"song": {"id": 2, "pos_id": 3}}, generation=1)
        self.assertIsNone(store.snapshot().details)


class LearningTests(_Case):
    def setUp(self):
        super().setUp()
        self.path = self.directory / "song-details.sqlite"
        self.details = self.open_details()
        self.cached = self.with_details("catalogue.sqlite")
        self.recorder = SongDetailsRecorder(
            controller=None, library=self.cached, store=self.details,
        )

    def open_details(self):
        store = SongDetailsStore(self.path, clock=self.tick).open()
        self.addCleanup(store.close)
        return store

    def with_details(self, name):
        cached = CachedLibrary(
            self.directory / name, profile_key="mac-profile",
            song_details=self.details,
        )
        self.addCleanup(cached.close)
        return cached

    def look(self, **changes):
        values = dict(
            connected=True, track_id=1, title="Sky Is Glowing",
            track_provenance="observed", details=DETAILS,
        )
        values.update(changes)
        return self.recorder.observe(SimpleNamespace(**values))

    def test_playing_song_fills_the_library_and_survives_a_restart(self):
        self.assertIsNone(self.cached.track_by_device_id(1)["sample_rate_hz"])
        self.assertTrue(self.look())
        self.assertFalse(self.look())
        self.details.close()
        self.details = self.open_details()
        track = self.with_details("catalogue.sqlite").track_by_device_id(1)
        self.assertEqual({name: track[name] for name in DETAILS}, DETAILS)
        self.assertIsNone(track["file_format"])
        other = self.cached.track_by_device_id(2)
        self.assertIsNone(other["sample_rate_hz"])

    def test_a_real_status_message_reaches_the_library(self):
        observed = PlaybackObservationStore()
        observed.mark_connected(1)
        observed.observe_status({"song": SONG, "state": 0}, generation=1)
        self.assertTrue(self.recorder.observe(_now_playing(observed.snapshot())))
        self.assertEqual(
            self.cached.track_by_device_id(1)["duration_ms"], 147000,
        )

    def test_album_total_needs_every_length(self):
        album = self.cached.album(self.album_id("Mira"))
        self.assertGreater(len(album["tracks"]), 1)
        self.look()
        album = self.cached.album(self.album_id("Mira"))
        self.assertIsNone(album["total_duration_ms"])
        for track in album["tracks"]:
            self.look(track_id=track["device_track_id"], title=track["title"])
        album = self.cached.album(self.album_id("Mira"))
        self.assertEqual(
            album["total_duration_ms"], 147000 * len(album["tracks"]),
        )

    def test_ignores_old_unknown_and_mismatched_songs(self):
        self.assertFalse(self.look(connected=False))
        self.assertFalse(self.look(track_provenance="cached"))
        self.assertFalse(self.look(track_id=999999))
        self.assertFalse(self.look(title="Another Song"))
        self.assertFalse(self.look(title="Sky"))
        self.assertFalse(self.look(title=None))
        self.assertFalse(self.look(details=None))
        self.assertEqual(self.details.count(), 0)

    def test_new_values_replace_old_ones(self):
        self.look()
        self.assertTrue(self.look(details={**DETAILS, "bit_depth": 24}))
        self.assertEqual(self.details.count(), 1)
        self.assertEqual(self.cached.track_by_device_id(1)["bit_depth"], 24)

    def test_same_name_copies_are_not_mixed_up(self):
        key = ("a", "b", "c")
        self.details.save(key, 7, {"bit_depth": 24})
        self.assertEqual(
            self.details.lookup(key, 7, only_copy=False), {"bit_depth": 24},
        )
        self.assertEqual(self.details.lookup(key, 8, only_copy=False), {})
        # One song whose id changed in a new scan.
        self.assertEqual(
            self.details.lookup(key, 8, only_copy=True), {"bit_depth": 24},
        )

    def test_newer_file_is_left_alone(self):
        self.details.close()
        import sqlite3
        with sqlite3.connect(self.path) as connection:
            connection.execute("PRAGMA user_version = 9")
        connection.close()
        with self.assertRaises(SongDetailsError):
            SongDetailsStore(self.path).open()


if __name__ == "__main__":
    unittest.main()
