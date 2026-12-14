"""Offline tests for the shared playback queue and advancement policy."""
from dataclasses import replace
import json
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from streamsr11.cached_library import CachedLibrary
from streamsr11.library import BrowseContext
from streamsr11.library_engine import MusicLibrary
from streamsr11.queue import (
    PlaybackQueue,
    QueueError,
    QueueState,
    QueueStaleError,
    QueueStore,
    QueueUncertain,
    QueueUnavailable,
)

from tests.test_cached_library import _snapshot


ALBUMS = [
    ("Album A", [
        ("A1", "Artist A", {
            "genre": "Rock", "duration_ms": 1000, "track_number": 1,
        }),
        ("A2", "Artist A", {
            "genre": "Rock", "duration_ms": 2000, "track_number": 2,
        }),
        ("A3", "Artist A", {
            "genre": "Rock", "duration_ms": 3000, "track_number": 3,
        }),
        ("A4", "Artist A", {
            "genre": "Rock", "duration_ms": 4000, "track_number": 4,
        }),
    ]),
    ("Album B", [
        ("B1", "Artist B", {
            "genre": "Jazz", "duration_ms": 5000, "track_number": 1,
        }),
        ("B2", "Artist B", {
            "genre": "Jazz", "duration_ms": 6000, "track_number": 2,
        }),
    ]),
    # Insertion/context order differs from the display sort order.
    ("Album C", [
        ("C2", "Artist C", {
            "genre": "Rock", "duration_ms": 2000, "track_number": 2,
        }),
        ("C1", "Artist C", {
            "genre": "Rock", "duration_ms": 1000, "track_number": 1,
        }),
        ("C3", "Artist C", {
            "genre": "Rock", "duration_ms": 3000, "track_number": 3,
        }),
    ]),
]


class FakeController:
    def __init__(self, *, outcome="confirmed"):
        self.connected = True
        self.running = True
        self.current = None
        self.outcome = outcome
        self.calls = []
        self.state = 0
        self.progress_ms = 0
        self.duration_ms = 1000
        self.pause_calls = 0
        self.play_calls = 0
        self.uncertainty_report = None
        self.outcomes = {}
        self.pos_id = None
        self.block_select = False
        self.select_started = threading.Event()
        self.select_release = threading.Event()
        self.block_status = False
        self.status_started = threading.Event()
        self.status_release = threading.Event()

    def status(self):
        if self.block_status:
            self.status_started.set()
            self.status_release.wait(5)
        return SimpleNamespace(
            state=SimpleNamespace(
                value="running" if self.running else "stopped",
            ),
            connected=self.connected,
        )

    def now_playing(self):
        return SimpleNamespace(
            track_id=self.current, track_freshness="fresh",
            state=self.state, progress_ms=self.progress_ms,
            duration_ms=self.duration_ms, pos_id=self.pos_id,
        )

    def select_track(self, request):
        self.calls.append(request)
        if self.block_select:
            self.select_started.set()
            self.select_release.wait(2)
        if self.outcome == "uncertain":
            return SimpleNamespace(
                state=SimpleNamespace(value="uncertain"), reason=None,
                request_id="uncertain-request",
            )
        if self.outcome == "rejected":
            return SimpleNamespace(
                state=SimpleNamespace(value="rejected_before_transmission"),
                reason="synthetic rejection", request_id="rejected-request",
            )
        self.current = request.expected_id
        self.state = 0
        self.progress_ms = 0
        return SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), reason=None,
            request_id="confirmed-request",
        )

    def pause(self, *, request_id=None):
        self.pause_calls += 1
        self.state = 1
        return SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), reason=None,
            request_id=request_id or "pause-request",
        )

    def play(self, *, request_id=None):
        self.play_calls += 1
        self.state = 0
        return SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), reason=None,
            request_id=request_id or "play-request",
        )

    def uncertainty(self):
        if self.uncertainty_report is None:
            return SimpleNamespace(
                available=False, blocking=(), pending_commit=False,
            )
        return self.uncertainty_report

    def command_outcome(self, request_id):
        return self.outcomes.get(request_id)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot(ALBUMS))
        library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.directory / "artwork.sqlite",
            artwork_dir=self.directory / "artwork",
        )
        self.addCleanup(self.cached.close)
        self.queue_path = self.directory / "queue.sqlite"
        self.store = QueueStore(self.queue_path).open()
        self.controller = FakeController()
        self.queue = PlaybackQueue(
            library=self.cached, controller=self.controller, store=self.store,
            shuffle_fn=lambda items: items.reverse(),
        )
        self.addCleanup(self.queue.close)
        albums = self.cached.albums(limit=100)["items"]
        self.album_a = next(a["id"] for a in albums if a["name"] == "Album A")
        self.album_b = next(a["id"] for a in albums if a["name"] == "Album B")
        self.album_c = next(a["id"] for a in albums if a["name"] == "Album C")
        self.tracks_a = self.cached.album(self.album_a)["tracks"]
        self.tracks_b = self.cached.album(self.album_b)["tracks"]
        self.tracks_c = self.cached.album(self.album_c)["tracks"]

    def _titles(self):
        return [item["title"] for item in self.queue.snapshot()["entries"]]

    def _poll_transition(self, current_id, new_id, *, progress=950,
                         new_state=0, new_progress=0, duration=1000):
        self.queue._was_connected = True
        self.queue._state.last_device_track_id = current_id
        self.queue._state.last_device_state = 0
        self.queue._state.last_device_progress_ms = progress
        self.queue._state.last_device_duration_ms = duration
        self.controller.current = new_id
        self.controller.state = new_state
        self.controller.progress_ms = new_progress
        self.controller.duration_ms = duration
        self.queue._poll()

    def test_play_album_starts_at_first_with_album_context(self):
        state = self.queue.play_album(self.album_a)
        self.assertEqual(state["current"]["title"], "A1")
        self.assertEqual(state["mode"], "album_native")
        self.assertEqual(self._titles(), ["A1", "A2", "A3", "A4"])
        request = self.controller.calls[-1]
        self.assertEqual(request.context, BrowseContext.ALBUM_TRACKS)
        self.assertEqual(request.context_name, "Album A")
        self.assertEqual(request.position, 0)
        self.assertEqual(
            request.expected_id, self.tracks_a[0]["device_track_id"],
        )

    # --- album name vouched for by the catalogue ---

    def test_album_selection_is_verified_by_the_catalogue(self):
        self.queue.play_album(self.album_a)
        self.assertTrue(self.controller.calls[-1].context_name_verified)
        self.queue.next()
        self.assertTrue(self.controller.calls[-1].context_name_verified)

    def test_all_songs_selection_is_never_marked_verified(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        self.queue.play_queue()
        request = self.controller.calls[-1]
        self.assertEqual(request.context, BrowseContext.ALL_SONGS)
        self.assertFalse(request.context_name_verified)

    def test_album_is_not_verified_when_the_catalogue_cannot_vouch(self):
        self.queue.play_album(self.album_a)
        entry = self.queue._state.current
        self.assertTrue(self.queue._album_name_verified(entry))
        for changed in (
            {"generation_id": entry.generation_id + 1},
            {"generation_id": None},
            {"profile_key": "other-profile"},
            {"album_context_name": "Album B"},
            {"album_context_name": "Unknown"},
            {"album_id": None},
            {"album_context_position": entry.album_context_position + 1},
            {"album_context_total": entry.album_context_total + 1},
            {"title": "Other"},
            {"device_track_id": entry.device_track_id + 1000},
        ):
            with self.subTest(**changed):
                self.assertFalse(
                    self.queue._album_name_verified(replace(entry, **changed)),
                )
        tracks, _ = self.cached.album_context_tracks("Album A")
        with patch.object(self.cached, "album_context_tracks",
                          return_value=(tracks, True)):
            self.assertFalse(self.queue._album_name_verified(entry))
        with patch.object(self.cached, "album_context_tracks",
                          side_effect=RuntimeError("catalogue closed")):
            self.assertFalse(self.queue._album_name_verified(entry))

    def test_play_album_from_selected_track(self):
        start = self.tracks_a[1]["device_track_id"]
        state = self.queue.play_album(
            self.album_a, start_device_track_id=start,
        )
        self.assertEqual(state["current"]["title"], "A2")
        self.assertEqual(self.controller.calls[-1].position, 1)
        self.assertEqual(self._titles(), ["A1", "A2", "A3", "A4"])

    def test_next_and_previous_use_album_context(self):
        self.queue.play_album(self.album_a)
        self.queue.next()
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A2")
        self.assertEqual(
            self.controller.calls[-1].context, BrowseContext.ALBUM_TRACKS,
        )
        self.assertEqual(self.controller.calls[-1].position, 1)
        self.queue.previous()
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A1")

    def test_add_album_and_duplicate_tracks_have_distinct_ids(self):
        self.queue.add_album(self.album_a)
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        state = self.queue.snapshot()
        self.assertEqual(len(state["entries"]), 6)
        ids = [item["entry_id"] for item in state["entries"]]
        self.assertEqual(len(set(ids)), 6)
        self.assertEqual(
            sum(
                1 for item in state["entries"]
                if item["device_track_id"] == self.tracks_a[0]["device_track_id"]
            ),
            3,
        )
        self.assertIsNone(state["current"])

    def test_remove_reorder_and_clear_upcoming(self):
        self.queue.add_album(self.album_a)
        state = self.queue.snapshot()
        ids = [item["entry_id"] for item in state["entries"]]
        self.queue.reorder(ids[2], 0)
        self.assertEqual(self._titles(), ["A3", "A1", "A2", "A4"])
        self.queue.remove(ids[1])
        self.assertEqual(self._titles(), ["A3", "A1", "A4"])
        self.queue.play_entry(ids[2])
        self.queue.clear_upcoming()
        self.assertEqual(self._titles(), ["A3"])
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A3")

    def test_clear_and_replace(self):
        self.queue.add_album(self.album_a)
        self.queue.clear()
        self.assertEqual(self.queue.snapshot()["entries"], [])
        entries = self.queue._album_entries(self.album_b)[0]
        state = self.queue.replace(entries)
        self.assertEqual([item["title"] for item in state["entries"]], ["B1", "B2"])
        self.assertIsNone(state["current"])

    def test_shuffle_preserves_current_and_restores_order(self):
        self.queue.play_album(self.album_a)
        self.queue.next()
        before = self._titles()
        self.assertEqual(before[1], "A2")
        shuffled = self.queue.set_shuffle(True)
        self.assertTrue(shuffled["shuffle"])
        after = self._titles()
        self.assertEqual(after[0], "A1")
        self.assertEqual(after[1], "A2")
        self.assertEqual(after[2:], ["A4", "A3"])
        self.assertEqual(sorted(after), sorted(before))
        restored = self.queue.set_shuffle(False)
        self.assertFalse(restored["shuffle"])
        self.assertEqual(self._titles(), before)

    def test_repeat_modes_validate_and_persist(self):
        self.queue.set_repeat("one")
        self.assertEqual(self.queue.snapshot()["repeat"], "one")
        self.queue.set_repeat("all")
        self.assertEqual(self.queue.snapshot()["repeat"], "all")
        with self.assertRaises(ValueError):
            self.queue.set_repeat("sometimes")

    def test_native_advancement_does_not_send_a_command(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[1]["device_track_id"],
            progress=0,
        )
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A2")
        self.assertEqual(len(self.controller.calls), calls)

    def test_double_advancement_is_prevented(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[1]["device_track_id"],
            progress=0,
        )
        self.queue._poll()
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A2")
        self.assertEqual(len(self.controller.calls), calls)

    def test_external_change_detaches_album_native_queue(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=100,
        )
        state = self.queue.snapshot()
        self.assertTrue(state["detached"])
        self.assertFalse(state["active"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_managed_queue_relinquishes_on_non_native_change(self):
        self.queue.add_album(self.album_a)
        first = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(first["entry_id"])
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_repeat_one_unrelated_track_does_not_reselect(self):
        self.queue.play_album(self.album_a)
        self.queue.set_repeat("one")
        calls = len(self.controller.calls)
        self.controller.current = self.tracks_b[0]["device_track_id"]
        self.queue._was_connected = True
        self.queue._state.last_device_track_id = (
            self.tracks_a[0]["device_track_id"]
        )
        self.queue._poll()
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A1")
        self.assertEqual(len(self.controller.calls), calls)
        self.assertTrue(self.queue.snapshot()["detached"])

    def test_repeat_one_relinquishes_on_track_change(self):
        self.queue.play_album(self.album_a)
        self.queue.set_repeat("one")
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[1]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_managed_queue_completes_without_corrective_pause(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertTrue(state["completed"])
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_repeat_all_does_not_correctively_wrap(self):
        self.queue.play_album(self.album_a)
        last = self.queue.snapshot()["entries"][-1]
        self.queue.play_entry(last["entry_id"])
        self.queue.set_repeat("all")
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[-1]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A4")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_uncertain_outcome_pauses_and_blocks_further_selection(self):
        self.controller.outcome = "uncertain"
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        self.assertTrue(state["uncertain"])
        with self.assertRaises(QueueUncertain):
            self.queue.next()

    def test_rejected_selection_does_not_advance(self):
        self.controller.outcome = "rejected"
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        self.assertFalse(state["uncertain"])
        self.assertIn("rejected", state["message"])
        self.assertIsNone(self.controller.current)

    def test_connection_loss_and_resync(self):
        self.queue.play_album(self.album_a)
        self.controller.connected = False
        self.queue._was_connected = True
        self.queue._poll()
        self.assertIn("disconnected", self.queue.snapshot()["message"])
        self.controller.connected = True
        self.controller.current = self.tracks_a[1]["device_track_id"]
        self.queue._poll()
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A2")
        self.assertFalse(state["detached"])

    def test_stale_generation_marks_and_blocks_selection(self):
        self.queue.play_album(self.album_a)
        entry = self.queue._state.entries[0]
        entry.generation_id = -1
        state = self.queue.snapshot()
        self.assertEqual(state["stale_entries"], 1)
        with self.assertRaises(QueueStaleError):
            self.queue.play_entry(entry.entry_id)

    def test_stale_pre_dispatch_failure_rolls_back_ownership(self):
        self.queue.add_album(self.album_a)
        for entry in self.queue._state.entries:
            entry.generation_id = 999
        entry = self.queue.snapshot()["entries"][0]
        with self.assertRaises(QueueStaleError):
            self.queue.play_entry(entry["entry_id"])
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertIsNone(state["requested_entry_id"])
        self.assertIsNone(self.queue._state.pending_entry_id)
        self.assertIn("selection failed", state["message"])
        self.assertEqual(self.controller.calls, [])
        self.assertNotIn('"active":true', self.queue._state.to_payload())

    def test_play_requires_a_connected_service(self):
        self.controller.connected = False
        with self.assertRaises(QueueUnavailable):
            self.queue.play_album(self.album_a)

    def test_persistence_round_trip_and_no_auto_play(self):
        self.queue.add_album(self.album_a)
        self.queue.set_repeat("all")
        state = self.queue.snapshot()
        self.queue.stop()
        controller = FakeController()
        store = QueueStore(self.queue_path).open()
        restored = PlaybackQueue(
            library=self.cached, controller=controller, store=store,
        )
        try:
            snapshot = restored.snapshot()
            self.assertEqual(
                [item["entry_id"] for item in snapshot["entries"]],
                [item["entry_id"] for item in state["entries"]],
            )
            self.assertEqual(snapshot["repeat"], "all")
            self.assertEqual(controller.calls, [])
        finally:
            restored.close()

    def test_empty_queue_operations_are_safe(self):
        state = self.queue.next()
        self.assertIn("end of queue", state["message"])
        state = self.queue.previous()
        self.assertIn("start of queue", state["message"])
        with self.assertRaises(QueueError):
            self.queue.play_entry("missing")


    # --- regressions -----------------------------------------

    def test_add_and_restore_do_not_activate(self):
        self.queue.add_album(self.album_a)
        self.assertFalse(self.queue.snapshot()["active"])
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        self.assertFalse(self.queue.snapshot()["active"])
        self.queue.stop()
        controller = FakeController()
        store = QueueStore(self.queue_path).open()
        restored = PlaybackQueue(
            library=self.cached, controller=controller, store=store,
        )
        try:
            self.assertFalse(restored.snapshot()["active"])
            controller.current = self.tracks_a[0]["device_track_id"]
            restored._was_connected = True
            restored._poll()
            self.assertFalse(restored.snapshot()["active"])
            self.assertEqual(controller.calls, [])
        finally:
            restored.close()

    def test_detach_external_prevents_override(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self.queue.detach_external()
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_batch_preserves_order_repeats_and_checks_the_total_once(self):
        ids = [t["device_track_id"] for t in self.tracks_a]
        ids = [ids[1], ids[0], ids[1]]
        statements = []
        db = self.cached._store.connection
        db.set_trace_callback(statements.append)
        try:
            entries = self.queue.entries_for_tracks(ids)
        finally:
            db.set_trace_callback(None)
        self.assertEqual(sum("COUNT(*) FROM track_positions" in sql for sql in statements), 1)
        self.assertEqual(len({e.entry_id for e in entries}), 3)
        for entry, device_id in zip(entries, ids):
            expected = self.queue.entry_for_track(device_id)
            self.assertEqual(replace(entry, entry_id=expected.entry_id), expected)

    def test_batch_crosses_sql_page_boundary_without_reordering(self):
        path = self.directory / "long.sqlite"
        library = MusicLibrary(path)
        library.import_catalogue(_snapshot([
            ("Long", [(f"Song {i}", "Band", {}) for i in range(505)]),
        ]))
        library.close()
        cached = CachedLibrary(path, profile_key="mac-profile")
        self.addCleanup(cached.close)
        ids = list(range(505, 0, -1)) + [505, 1]
        with patch.object(self.queue, "library", cached):
            entries = self.queue.entries_for_tracks(ids)
        self.assertEqual([entry.device_track_id for entry in entries], ids)
        self.assertEqual([entry.all_songs_position for entry in entries], [i - 1 for i in ids])
        self.assertTrue(all(entry.all_songs_total == 505 for entry in entries))

    def test_batch_rejects_unverified_mapping(self):
        import sqlite3
        ids = [t["device_track_id"] for t in self.tracks_a]
        db = sqlite3.connect(self.catalogue)
        self.addCleanup(db.close)
        with db:
            db.execute("UPDATE playback_mappings SET verified=0 WHERE device_track_id=?",
                       (ids[-1],))
        with self.assertRaises(QueueError):
            self.queue.entries_for_tracks(ids)
        self.assertFalse(self.cached._store.connection.in_transaction)
        self.assertFalse(self.controller.calls)

    def test_reconnect_preserves_current_repeat_and_pauses_if_ambiguous(self):
        a, b = [t["device_track_id"] for t in self.tracks_a[:2]]
        entries = self.queue.entries_for_tracks([a, b, a])
        self.queue.replace(entries)
        self.queue.play_entry(entries[2].entry_id)
        calls = len(self.controller.calls)
        self.controller.current = a
        self.queue._poll()
        self.assertEqual(self.queue._state.current_entry_id, entries[2].entry_id)
        self.assertEqual(len(self.controller.calls), calls)
        self.queue.play_entry(entries[1].entry_id)
        calls = len(self.controller.calls)
        self.controller.connected = False
        self.queue._poll()
        self.controller.connected = True
        self.controller.current = a
        self.queue._poll()
        self.assertTrue(self.queue.snapshot()["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_reconnect_does_not_claim_stale_track_ids(self):
        self.queue.play_album(self.album_a)
        self.queue._state.entries[0].generation_id = -1
        self.controller.current = self.tracks_a[0]["device_track_id"]
        calls = len(self.controller.calls)
        self.queue._poll()
        self.assertTrue(self.queue.snapshot()["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_reconnect_active_queue_resyncs_without_command(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self.controller.connected = False
        self.queue._was_connected = True
        self.queue._poll()
        self.controller.connected = True
        self.controller.current = self.tracks_a[1]["device_track_id"]
        self.queue._poll()
        state = self.queue.snapshot()
        self.assertTrue(state["active"])
        self.assertEqual(state["current"]["title"], "A2")
        self.assertEqual(len(self.controller.calls), calls)

    def test_reconnect_waits_for_fresh_identity_before_resync(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        self.controller.connected = False
        self.queue._poll()
        self.controller.connected = True
        self.controller.current = None
        self.queue._poll()
        stale = self.controller.now_playing()
        stale.track_id = self.tracks_b[0]["device_track_id"]
        stale.track_freshness = "stale"
        with patch.object(self.controller, "now_playing", return_value=stale):
            self.queue._poll()
        self.assertTrue(self.queue.snapshot()["active"])
        self.controller.current = self.tracks_a[2]["device_track_id"]
        self.queue._poll()
        state = self.queue.snapshot()
        self.assertTrue(state["active"])
        self.assertEqual(state["current"]["title"], "A3")
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_stale_first_report_cannot_detach_on_reconnect(self):
        self.queue.play_album(self.album_a)
        self.controller.connected = False
        self.queue._poll()
        self.controller.connected = True
        stale = self.controller.now_playing()
        stale.track_id = self.tracks_b[0]["device_track_id"]
        stale.track_freshness = "stale"
        with patch.object(self.controller, "now_playing", return_value=stale):
            self.queue._poll()
        self.assertFalse(self.queue.snapshot()["detached"])
        self.controller.current = stale.track_id
        self.queue._poll()
        self.assertTrue(self.queue.snapshot()["detached"])

    def test_disconnected_time_does_not_finish_the_queue(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        self.queue.play_entry(self.queue.snapshot()["entries"][0]["entry_id"])
        self.controller.state = 1
        self.controller.progress_ms = 95000
        self.controller.duration_ms = 100000
        self.queue._poll()
        self.queue._state.finish_watch_since = self.queue._monotonic() - 11
        self.controller.connected = False
        self.queue._poll()
        self.controller.connected = True
        self.queue._poll()
        self.assertTrue(self.queue.snapshot()["active"])
        self.assertFalse(self.queue.snapshot()["completed"])

    def test_shuffled_managed_queue_relinquishes_on_ambiguous_change(self):
        self.queue.play_album(self.album_a)
        self.queue.set_shuffle(True)
        state = self.queue.snapshot()
        self.assertEqual(
            [item["title"] for item in state["entries"]],
            ["A1", "A4", "A3", "A2"],
        )
        self.assertEqual(state["mode"], "managed")
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[1]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_managed_native_match_does_not_send_command(self):
        self.queue.play_album(self.album_a)
        self.queue.set_shuffle(True)
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[3]["device_track_id"],
            progress=950,
        )
        self.assertEqual(self.queue.snapshot()["current"]["title"], "A4")
        self.assertEqual(len(self.controller.calls), calls)

    def test_duplicate_adjacent_entries_remain_distinct(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entries = self.queue.snapshot()["entries"]
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0]["entry_id"], entries[1]["entry_id"])
        self.queue.play_entry(entries[0]["entry_id"])
        self.assertEqual(
            self.queue.snapshot()["current_entry_id"], entries[0]["entry_id"],
        )
        self.queue.play_entry(entries[1]["entry_id"])
        self.assertEqual(
            self.queue.snapshot()["current_entry_id"], entries[1]["entry_id"],
        )

    def test_same_track_selection_does_not_dispatch(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        state = self.queue.play_album(self.album_a)
        self.assertTrue(state["active"])
        self.assertEqual(state["current"]["title"], "A1")
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(state["last_outcome"], "already_current")

    def test_album_context_order_used_for_native_queue(self):
        state = self.queue.play_album(self.album_c)
        self.assertEqual(
            [item["title"] for item in state["entries"]],
            ["C2", "C1", "C3"],
        )
        self.assertEqual(state["mode"], "album_native")
        request = self.controller.calls[-1]
        self.assertEqual(request.context, BrowseContext.ALBUM_TRACKS)
        self.assertEqual(request.position, 0)
        self.assertEqual(
            request.expected_id, state["entries"][0]["device_track_id"],
        )

    def test_stale_generation_and_title_rejected(self):
        with self.assertRaises(QueueStaleError):
            self.queue.play_album(self.album_a, expected_generation_id=-1)
        with self.assertRaises(QueueStaleError):
            self.queue.add_track(
                self.tracks_a[0]["device_track_id"],
                expected_title="Wrong title",
            )

    def test_completion_does_not_pause_external_change(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=100,
            duration=100000,
        )
        state = self.queue.snapshot()
        self.assertTrue(state["completed"])
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(self.controller.pause_calls, 0)

    def test_finish_watchdog_disarms_final_entry(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        self.queue._was_connected = True
        self.queue._state.last_device_track_id = (
            self.tracks_a[0]["device_track_id"]
        )
        self.queue._state.last_device_state = 1
        self.queue._state.last_device_progress_ms = 95000
        self.queue._state.last_device_duration_ms = 100000
        self.queue._state.finish_watch_since = self.queue._monotonic() - 11
        self.controller.current = self.tracks_a[0]["device_track_id"]
        self.controller.state = 1
        self.controller.progress_ms = 95000
        self.controller.duration_ms = 100000
        self.queue._poll()
        state = self.queue.snapshot()
        self.assertTrue(state["completed"])
        self.assertFalse(state["active"])

    def test_rejected_next_keeps_confirmed_current(self):
        self.queue.play_album(self.album_a)
        self.controller.outcome = "rejected"
        state = self.queue.next()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertIsNone(state["requested_entry_id"])
        self.assertIn("rejected", state["message"])

    def test_uncertain_clear_preserves_uncertainty(self):
        self.controller.outcome = "uncertain"
        self.queue.play_album(self.album_a)
        self.assertTrue(self.queue.snapshot()["uncertain"])
        state = self.queue.clear()
        self.assertTrue(state["uncertain"])
        self.assertEqual(state["entries"], [])

    def test_external_uncertainty_is_not_reconciled_with_queue_request(self):
        self.queue.play_album(self.album_a)
        self.controller.outcomes["confirmed-request"] = SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), durable=True,
        )
        self.controller.uncertainty_report = SimpleNamespace(
            available=True, blocking=("app-pause-123",), pending_commit=False,
        )
        calls = len(self.controller.calls)
        for _ in range(3):
            state = self.queue.snapshot()
            self.assertTrue(state["uncertain"])
            self.assertNotIn("reconciled", state["message"])
        with self.assertRaises(QueueUncertain):
            self.queue.next()
        self.assertEqual(len(self.controller.calls), calls)

    def test_pending_journal_commit_is_not_reconciled_by_guess(self):
        self.controller.outcome = "uncertain"
        self.queue.play_album(self.album_a)
        self.controller.outcomes["uncertain-request"] = SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), durable=True,
        )
        self.controller.uncertainty_report = SimpleNamespace(
            available=True, blocking=(), pending_commit=True,
        )
        state = self.queue.snapshot()
        self.assertTrue(state["uncertain"])
        self.assertNotIn("reconciled", state["message"])

    def test_uncertain_reconciles_confirmed(self):
        self.controller.outcome = "uncertain"
        self.queue.play_album(self.album_a)
        entry = self.queue.snapshot()["entries"][0]
        self.controller.outcomes["uncertain-request"] = SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), durable=True,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["uncertain"])
        self.assertEqual(state["current_entry_id"], entry["entry_id"])
        self.assertTrue(state["active"])

    def test_monitor_poll_runs_after_user_selection_releases_lock(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        order = []
        dispatch_reached = threading.Event()
        release_dispatch = threading.Event()

        def before_dispatch(entry, automatic, revision):
            order.append("dispatch")
            dispatch_reached.set()
            release_dispatch.wait(1)

        original_select = self.controller.select_track
        def select(request):
            order.append("select")
            return original_select(request)

        self.queue._before_dispatch = before_dispatch
        self.queue._before_poll = lambda: order.append("poll")
        self.controller.select_track = select
        poll_started = threading.Event()
        poll_done = threading.Event()
        def poll():
            poll_started.set()
            self.queue._poll()
            poll_done.set()

        user = threading.Thread(target=self.queue.next)
        poll_thread = threading.Thread(target=poll)
        try:
            user.start()
            self.assertTrue(dispatch_reached.wait(1))
            poll_thread.start()
            self.assertTrue(poll_started.wait(1))
            # The monitor cannot enter _poll while the user selection holds
            # the command lock.
            self.assertEqual(order, ["dispatch"])
            release_dispatch.set()
            user.join(2)
            poll_thread.join(2)
        finally:
            release_dispatch.set()
            self.queue._before_dispatch = (
                PlaybackQueue._before_dispatch.__get__(self.queue)
            )
            self.queue._before_poll = (
                PlaybackQueue._before_poll.__get__(self.queue)
            )
            self.controller.select_track = original_select
            user.join(2)
            poll_thread.join(2)
        self.assertFalse(user.is_alive())
        self.assertTrue(poll_done.is_set())
        self.assertEqual(order, ["dispatch", "select", "poll"])
        self.assertEqual(len(self.controller.calls), calls + 1)

    def test_user_selection_runs_after_monitor_poll_releases_lock(self):
        self.queue.play_album(self.album_a)
        calls = len(self.controller.calls)
        order = []
        poll_reached = threading.Event()
        release_poll = threading.Event()

        def before_poll():
            order.append("poll")
            poll_reached.set()
            release_poll.wait(1)

        def before_dispatch(entry, automatic, revision):
            order.append("dispatch")

        original_select = self.controller.select_track
        def select(request):
            order.append("select")
            return original_select(request)

        self.queue._before_poll = before_poll
        self.queue._before_dispatch = before_dispatch
        self.controller.select_track = select
        poll_done = threading.Event()
        def poll():
            self.queue._poll()
            poll_done.set()

        poll_thread = threading.Thread(target=poll)
        user = threading.Thread(target=self.queue.next)
        try:
            poll_thread.start()
            self.assertTrue(poll_reached.wait(1))
            user.start()
            # The user command is serialized behind the monitor poll.
            self.assertEqual(order, ["poll"])
            release_poll.set()
            poll_thread.join(2)
            user.join(2)
        finally:
            release_poll.set()
            self.queue._before_poll = (
                PlaybackQueue._before_poll.__get__(self.queue)
            )
            self.queue._before_dispatch = (
                PlaybackQueue._before_dispatch.__get__(self.queue)
            )
            self.controller.select_track = original_select
            poll_thread.join(2)
            user.join(2)
        self.assertFalse(poll_thread.is_alive())
        self.assertFalse(user.is_alive())
        self.assertTrue(poll_done.is_set())
        self.assertEqual(order, ["poll", "dispatch", "select"])
        self.assertEqual(len(self.controller.calls), calls + 1)


    # --- regressions -----------------------------------------

    def test_automatic_dispatch_invalidated_by_detach(self):
        self.queue.play_album(self.album_a)
        target = self.queue._state.entries[1]
        revision = self.queue._state.revision
        calls = len(self.controller.calls)
        self.queue.detach_external()
        self.queue._select_entry(
            target, automatic=True, expected_revision=revision,
        )
        self.assertEqual(len(self.controller.calls), calls)

    def test_automatic_dispatch_invalidated_by_mutation(self):
        self.queue.play_album(self.album_a)
        target = self.queue._state.entries[1]
        revision = self.queue._state.revision
        calls = len(self.controller.calls)
        self.queue.remove(target.entry_id)
        self.queue._select_entry(
            target, automatic=True, expected_revision=revision,
        )
        self.assertEqual(len(self.controller.calls), calls)

    def test_automatic_dispatch_invalidated_by_shutdown(self):
        self.queue.play_album(self.album_a)
        target = self.queue._state.entries[1]
        revision = self.queue._state.revision
        calls = len(self.controller.calls)
        self.queue._stop.set()
        try:
            self.queue._select_entry(
                target, automatic=True, expected_revision=revision,
            )
        finally:
            self.queue._stop.clear()
        self.assertEqual(len(self.controller.calls), calls)

    def test_automatic_dispatch_invalidated_by_ownership(self):
        self.queue.play_album(self.album_a)
        target = self.queue._state.entries[1]
        revision = self.queue._state.revision
        calls = len(self.controller.calls)
        self.queue._state.active = False
        self.queue._select_entry(
            target, automatic=True, expected_revision=revision,
        )
        self.assertEqual(len(self.controller.calls), calls)

    def test_mutations_bump_revision(self):
        self.queue.add_album(self.album_a)
        first = self.queue.snapshot()["revision"]
        entries = self.queue.snapshot()["entries"]
        self.queue.reorder(entries[-1]["entry_id"], 0)
        second = self.queue.snapshot()["revision"]
        self.queue.detach_external()
        third = self.queue.snapshot()["revision"]
        self.assertGreater(second, first)
        self.assertGreater(third, second)

    def test_state_two_alone_is_not_natural(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=100, new_state=2, new_progress=0, duration=100000,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_near_end_alone_is_not_natural(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=95000, new_state=0, new_progress=50000, duration=100000,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_repeat_one_ambiguous_change_detaches_without_action(self):
        self.queue.play_album(self.album_a)
        self.queue.set_repeat("one")
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=100, new_state=0, new_progress=0, duration=100000,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_remove_next_entry_preserves_order_and_relinquishes(self):
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        next_entry = state["entries"][1]
        self.queue.remove(next_entry["entry_id"])
        state = self.queue.snapshot()
        self.assertEqual(state["mode"], "managed")
        self.assertEqual(
            [item["title"] for item in state["entries"]],
            ["A1", "A3", "A4"],
        )
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_reorder_switches_to_managed_and_relinquishes(self):
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        last = state["entries"][-1]
        self.queue.reorder(last["entry_id"], 1)
        state = self.queue.snapshot()
        self.assertEqual(state["mode"], "managed")
        self.assertEqual(
            [item["title"] for item in state["entries"]],
            ["A1", "A4", "A2", "A3"],
        )
        calls = len(self.controller.calls)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_a[1]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    def test_remove_current_disarms(self):
        self.queue.play_album(self.album_a)
        current = self.queue.snapshot()["current"]
        calls = len(self.controller.calls)
        state = self.queue.remove(current["entry_id"])
        self.assertIsNone(state["current_entry_id"])
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(len(self.controller.calls), calls)

    # --- detach reasons --------------------------------------
    # Every detach clears ``active``, so the app cannot use ``active`` to tell
    # an unexpected track change apart from the owner's own choice. The
    # snapshot says why instead.

    def test_unexpected_track_change_reports_device_moved(self):
        self.queue.play_album(self.album_a)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(state["detach_reason"], "device_moved")

    def test_resync_outside_queue_reports_device_moved(self):
        self.queue.play_album(self.album_a)
        self.controller.connected = False
        self.queue._was_connected = True
        self.queue._poll()
        self.controller.connected = True
        self.controller.current = self.tracks_b[0]["device_track_id"]
        self.queue._poll()
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertEqual(state["detach_reason"], "device_moved")

    def test_owner_detach_reports_owner_selection_and_keeps_it(self):
        self.queue.play_album(self.album_a)
        self.queue.detach_external()
        self.assertEqual(
            self.queue.snapshot()["detach_reason"], "owner_selection",
        )
        # A later device change must not relabel the owner's own choice.
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        self.assertEqual(
            self.queue.snapshot()["detach_reason"], "owner_selection",
        )

    def test_removing_current_reports_removed_current(self):
        self.queue.play_album(self.album_a)
        current = self.queue.snapshot()["current"]
        state = self.queue.remove(current["entry_id"])
        self.assertEqual(state["detach_reason"], "removed_current")

    def test_detach_reason_is_null_while_attached(self):
        self.assertIsNone(self.queue.snapshot()["detach_reason"])
        self.queue.play_album(self.album_a)
        self.queue.detach_external()
        state = self.queue.play_album(self.album_a)
        self.assertFalse(state["detached"])
        self.assertIsNone(state["detach_reason"])

    def test_detach_reason_survives_restart(self):
        self.queue.play_album(self.album_a)
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=950,
        )
        self.queue.stop()
        store = QueueStore(self.queue_path).open()
        restored = PlaybackQueue(
            library=self.cached, controller=FakeController(), store=store,
        )
        try:
            state = restored.snapshot()
            self.assertTrue(state["detached"])
            self.assertEqual(state["detach_reason"], "device_moved")
        finally:
            restored.close()

    def test_unknown_persisted_detach_reason_is_dropped(self):
        payload = json.dumps({
            "entries": [], "order": [], "detached": True,
            "detach_reason": "something-else",
        })
        state = QueueState.from_payload(payload)
        self.assertTrue(state.detached)
        self.assertIsNone(state.detach_reason)


    # --- dispatch/publication barriers -----------------------

    def _armed_target(self):
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        target = self.queue._state.entries[1]
        revision = state["revision"]
        return target, revision

    def _assert_selection_barrier(self, mutation):
        target, revision = self._armed_target()
        calls = len(self.controller.calls)
        self.queue._before_dispatch = (
            lambda entry, automatic, revision: mutation()
        )
        try:
            self.queue._select_entry(
                target, automatic=True, expected_revision=revision,
            )
        finally:
            self.queue._before_dispatch = (
                PlaybackQueue._before_dispatch.__get__(self.queue)
            )
        self.assertEqual(len(self.controller.calls), calls)

    def test_selection_barrier_detach(self):
        self._assert_selection_barrier(self.queue.detach_external)

    def test_selection_barrier_append(self):
        self._assert_selection_barrier(
            lambda: self.queue.add_track(
                self.tracks_b[0]["device_track_id"],
            )
        )

    def test_selection_barrier_clear(self):
        self._assert_selection_barrier(self.queue.clear)

    def test_selection_barrier_replacement_playback(self):
        target, revision = self._armed_target()
        def replace_playback(entry, automatic, revision):
            self.queue._before_dispatch = lambda *args, **kwargs: None
            self.queue.play_album(self.album_b)

        self.queue._before_dispatch = replace_playback
        try:
            self.queue._select_entry(
                target, automatic=True, expected_revision=revision,
            )
        finally:
            self.queue._before_dispatch = (
                PlaybackQueue._before_dispatch.__get__(self.queue)
            )
        selected = [call.expected_id for call in self.controller.calls]
        self.assertNotIn(self.tracks_a[1]["device_track_id"], selected)
        self.assertIn(self.tracks_b[0]["device_track_id"], selected)

    def test_selection_barrier_shutdown(self):
        self._assert_selection_barrier(self.queue.stop)

    def test_selection_publication_guard_after_detach(self):
        self.queue.play_album(self.album_a)
        state = self.queue.snapshot()
        target = self.queue._state.entries[1]
        revision = state["revision"]
        current_before = state["current_entry_id"]
        self.queue._after_dispatch = (
            lambda entry, result, automatic, revision: (
                self.queue.detach_external()
            )
        )
        try:
            self.queue._select_entry(
                target, automatic=True, expected_revision=revision,
            )
        finally:
            self.queue._after_dispatch = (
                PlaybackQueue._after_dispatch.__get__(self.queue)
            )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertEqual(state["current_entry_id"], current_before)
        self.assertTrue(state["last_outcome"].startswith("superseded_"))

    def _completion_now(self, entry):
        return SimpleNamespace(
            state=0, track_id=entry["device_track_id"],
            progress_ms=0, duration_ms=entry["duration_ms"] or 1000,
        )

    def _assert_pause_barrier(self, mutation):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        now = self._completion_now(entry)
        self.queue._before_pause = (
            lambda now, revision, entry_id: mutation()
        )
        try:
            self.queue._pause_after_completion(now)
        finally:
            self.queue._before_pause = (
                PlaybackQueue._before_pause.__get__(self.queue)
            )
        self.assertEqual(self.controller.pause_calls, 0)

    def test_pause_barrier_detach(self):
        self._assert_pause_barrier(self.queue.detach_external)

    def test_pause_barrier_append(self):
        self._assert_pause_barrier(
            lambda: self.queue.add_track(
                self.tracks_b[0]["device_track_id"],
            )
        )

    def test_pause_barrier_clear(self):
        self._assert_pause_barrier(self.queue.clear)

    def test_pause_barrier_replacement_playback(self):
        self._assert_pause_barrier(
            lambda: self.queue.play_album(self.album_b)
        )

    def test_pause_barrier_shutdown(self):
        self._assert_pause_barrier(self.queue.stop)

    def test_pause_publication_guard_after_detach(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        now = self._completion_now(entry)
        self.queue._after_pause = (
            lambda result, revision, entry_id: self.queue.detach_external()
        )
        try:
            self.queue._pause_after_completion(now)
        finally:
            self.queue._after_pause = (
                PlaybackQueue._after_pause.__get__(self.queue)
            )
        state = self.queue.snapshot()
        self.assertFalse(state["active"])
        self.assertFalse(state["completed"])
        self.assertTrue(state["last_outcome"].startswith("superseded_"))

    def test_resume_barrier_detach(self):
        self.queue.play_album(self.album_a)
        self.controller.state = 1
        self.controller.current = self.tracks_a[0]["device_track_id"]
        self.queue._before_resume = (
            lambda now, revision, entry_id: self.queue.detach_external()
        )
        try:
            self.queue.play_queue()
        finally:
            self.queue._before_resume = (
                PlaybackQueue._before_resume.__get__(self.queue)
            )
        self.assertEqual(self.controller.play_calls, 0)
        self.assertFalse(self.queue.snapshot()["active"])

    def test_resume_publication_guard_after_detach(self):
        self.queue.play_album(self.album_a)
        self.controller.state = 1
        self.controller.current = self.tracks_a[0]["device_track_id"]
        self.queue._after_resume = (
            lambda result, revision, entry_id: self.queue.detach_external()
        )
        try:
            self.queue.play_queue()
        finally:
            self.queue._after_resume = (
                PlaybackQueue._after_resume.__get__(self.queue)
            )
        self.assertEqual(self.controller.play_calls, 1)
        self.assertFalse(self.queue.snapshot()["active"])


    # --- blockers --------------------------------------------

    def test_exact_heuristic_sequence_does_not_trigger_corrective_write(self):
        self.queue.add_track(self.tracks_a[0]["device_track_id"])
        entry = self.queue.snapshot()["entries"][0]
        self.queue.play_entry(entry["entry_id"])
        calls = len(self.controller.calls)
        # 99/100 seconds -> unrelated track -> state 2 / progress 0.
        self._poll_transition(
            self.tracks_a[0]["device_track_id"],
            self.tracks_b[0]["device_track_id"],
            progress=99000, new_state=2, new_progress=0, duration=100000,
        )
        state = self.queue.snapshot()
        self.assertEqual(state["current"]["title"], "A1")
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertTrue(state["completed"])
        self.assertEqual(len(self.controller.calls), calls)
        self.assertEqual(self.controller.pause_calls, 0)

    def test_shutdown_blocks_dispatch_after_status_validation(self):
        self.queue.play_album(self.album_a)
        target = self.queue._state.entries[1]
        revision = self.queue.snapshot()["revision"]
        calls = len(self.controller.calls)
        self.controller.block_status = True
        thread = threading.Thread(
            target=lambda: self.queue._select_entry(
                target, automatic=True, expected_revision=revision,
            )
        )
        thread.start()
        try:
            self.assertTrue(self.controller.status_started.wait(1))
            self.assertFalse(self.queue.stop(timeout=0.1))
            self.assertFalse(self.queue._shutdown_complete)
            self.controller.status_release.set()
            thread.join(2)
        finally:
            self.controller.status_release.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(self.controller.calls), calls)
        self.assertTrue(self.queue.stop(timeout=2))
        self.assertTrue(self.queue._shutdown_complete)

    def test_shutdown_waits_for_in_flight_selection(self):
        self.queue.play_album(self.album_a)
        self.controller.block_select = True
        user = threading.Thread(target=self.queue.next)
        wait_started = threading.Event()
        results = []
        self.queue._before_shutdown_wait = lambda: wait_started.set()

        def stop():
            results.append(self.queue.stop(timeout=2.0))

        stopper = threading.Thread(target=stop)
        try:
            user.start()
            self.assertTrue(self.controller.select_started.wait(1))
            stopper.start()
            self.assertTrue(wait_started.wait(1))
            self.assertEqual(results, [])
            self.controller.select_release.set()
            user.join(2)
            stopper.join(2)
        finally:
            self.controller.select_release.set()
            self.queue._before_shutdown_wait = (
                PlaybackQueue._before_shutdown_wait.__get__(self.queue)
            )
            user.join(2)
            stopper.join(2)
        self.assertFalse(user.is_alive())
        self.assertFalse(stopper.is_alive())
        self.assertEqual(results, [True])

    def test_reconciliation_does_not_restore_revoked_ownership(self):
        self.controller.outcome = "uncertain"
        self.queue._after_dispatch = (
            lambda entry, result, automatic, revision: (
                self.queue.detach_external()
            )
        )
        try:
            self.queue.play_album(self.album_a)
        finally:
            self.queue._after_dispatch = (
                PlaybackQueue._after_dispatch.__get__(self.queue)
            )
        state = self.queue.snapshot()
        self.assertTrue(state["uncertain"])
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])
        self.assertTrue(state["last_outcome"].startswith("superseded_"))
        self.controller.outcomes["uncertain-request"] = SimpleNamespace(
            state=SimpleNamespace(value="confirmed"), durable=True,
        )
        state = self.queue.snapshot()
        self.assertFalse(state["uncertain"])
        self.assertFalse(state["active"])
        self.assertTrue(state["detached"])


class UnicodeQueueTests(unittest.TestCase):
    def test_unicode_album_uses_all_songs_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            catalogue = directory / "catalogue.sqlite"
            library = MusicLibrary(catalogue)
            library.import_catalogue(_snapshot([
                ("Bend‐Able Keepsakes", [
                    ("T1", "Artist", {
                        "genre": "Rock", "duration_ms": 1000,
                        "track_number": 1,
                    }),
                    ("T2", "Artist", {
                        "genre": "Rock", "duration_ms": 1000,
                        "track_number": 2,
                    }),
                ]),
            ]))
            library.close()
            cached = CachedLibrary(
                catalogue, profile_key="mac-profile",
                artwork_db_path=directory / "artwork.sqlite",
                artwork_dir=directory / "artwork",
            )
            controller = FakeController()
            queue = PlaybackQueue(
                library=cached, controller=controller,
                store=QueueStore(directory / "queue.sqlite").open(),
            )
            try:
                album = cached.albums(limit=10)["items"][0]
                state = queue.play_album(album["id"])
                self.assertEqual(state["mode"], "managed")
                request = controller.calls[-1]
                self.assertEqual(request.context, BrowseContext.ALL_SONGS)
                self.assertIsNone(request.context_name)
                self.assertTrue(request.fast)
                self.assertTrue(state["active"])
            finally:
                queue.close()
                cached.close()


if __name__ == "__main__":
    unittest.main()
