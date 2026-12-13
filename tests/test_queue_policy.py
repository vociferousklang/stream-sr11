"""Offline integration of the queue policy with synthetic LOCAL playback."""
import unittest
from unittest.mock import patch

from streamsr11 import queue_policy as policy, rust_playback
from streamsr11.playback import PlaybackState
from tests import test_queue


def local_sequences():
    start = {"state": 0, "song": {"id": 1, "pos_id": 1}}
    next_song = {"id": 3, "pos_id": 2}
    return {
        "local_steady_playback": [start, 1000, 2000, 3000, start],
        "local_track_change": [start, 9000, 10000, {"state": 1},
                               {"state": None, "song": next_song}, {"state": 0},
                               0, 1000, {"state": 0, "song": next_song}],
    }


@unittest.skipUnless(rust_playback._DEVELOPMENT.is_file(), "Build playback-bridge first")
class QueuePolicyTests(unittest.TestCase):
    def setUp(self):
        native = patch.object(rust_playback, "_native", None)
        native.start()
        self.addCleanup(native.stop)
        self.assertTrue(rust_playback.configure(True))
        self.binding = rust_playback.queue_binding()
        self.assertIsNotNone(self.binding)

    def harness(self):
        h = test_queue.QueueTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        return h

    def test_manual_wrap_in_both_directions(self):
        h = self.harness()
        h.queue.play_album(h.album_a)
        h.queue.set_repeat("all")
        with patch.object(self.binding, "step", wraps=self.binding.step) as step:
            self.assertEqual(h.queue.previous()["current"]["title"], "A4")
            self.assertEqual(h.queue.next()["current"]["title"], "A1")
            self.assertEqual(step.call_count, 2)
        self.assertEqual(len(h.controller.calls), 3)

    def test_misdirected_skip_falls_back_before_selection(self):
        h = self.harness()
        h.queue.play_album(h.album_a)
        with patch.object(self.binding, "step", return_value=policy.Step.LAST), \
                self.assertLogs(policy.__name__):
            self.assertEqual(h.queue.next()["current"]["title"], "A2")
        self.assertEqual(len(h.controller.calls), 2)
        self.assertIsNone(rust_playback.queue_binding())
        self.assertTrue(rust_playback.new_playback().batch)

    def test_invalid_advance_cannot_claim_unrelated_track(self):
        h = self.harness()
        h.queue.play_album(h.album_a)
        with patch.object(self.binding, "transition", return_value=policy.Transition.ADVANCE), \
                self.assertLogs(policy.__name__):
            h._poll_transition(h.controller.current, h.tracks_b[0]["device_track_id"])
        self.assertTrue(h.queue.snapshot()["detached"])
        self.assertEqual(len(h.controller.calls), 1)
        self.assertEqual(h.controller.pause_calls, 0)

    def test_failed_watch_and_nonstandard_input(self):
        with patch.object(self.binding, "watch", side_effect=OSError) as fn:
            self.assertTrue(policy.watch(1, 950.5, 1000))
            self.assertFalse(policy.watch(1, 0, 2**64))
            fn.assert_not_called()
            with self.assertLogs(policy.__name__):
                self.assertTrue(policy.watch(1, 950, 1000))
            fn.assert_called_once()
            self.assertIsNone(rust_playback.queue_binding())

    def test_old_library_without_queue_symbols(self):
        with patch.object(rust_playback._native, "queue", None):
            self.assertEqual(policy.manual("all", False, False), policy.Step.LAST)
            self.assertEqual(policy.transition("one", True, 0, 950, 1000, 0, 0),
                             policy.Transition.DETACH_WITH_HINT)
            self.assertFalse(policy.watch(0, 1000, 1000))

    def test_synthetic_events_with_synthetic_queue_orders(self):
        for name, rows in local_sequences().items():
            for match in (True, False):
                with self.subTest(trace=name, intended=match):
                    h = self.harness()
                    ids = [t["device_track_id"] for t in h.tracks_a]
                    # Map synthetic song identities onto the fixture catalogue.
                    mapping = {1: ids[0], 3: ids[1] if match else ids[2]}
                    h.queue.play_album(h.album_a)
                    h.queue._was_connected = True
                    h.controller.duration_ms = None
                    state = PlaybackState()
                    for row in rows:
                        if isinstance(row, dict):
                            state.update_status(row)
                        else:
                            state.update_progress(row)
                        h.controller.current = mapping[state.status["song"]["id"]]
                        h.controller.state = state.status.get("state")
                        h.controller.progress_ms = state.progress_ms
                        h.queue._poll()
                    result = h.queue.snapshot()
                    changed = name == "local_track_change"
                    self.assertEqual(result["detached"], changed and not match)
                    self.assertEqual(result["current"]["title"], "A2" if changed and match else "A1")
                    self.assertEqual((len(h.controller.calls), h.controller.pause_calls,
                                      h.controller.play_calls), (1, 0, 0))
                    self.assertIs(rust_playback.queue_binding(), self.binding)
