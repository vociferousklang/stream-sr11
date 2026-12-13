"""Offline integration of the queue policy with synthetic LOCAL playback."""
import unittest

from streamsr11 import queue_policy as policy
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


class QueuePolicyTests(unittest.TestCase):
    def harness(self):
        h = test_queue.QueueTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        return h

    def test_manual_wrap_in_both_directions(self):
        h = self.harness()
        h.queue.play_album(h.album_a)
        h.queue.set_repeat("all")
        self.assertEqual(h.queue.previous()["current"]["title"], "A4")
        self.assertEqual(h.queue.next()["current"]["title"], "A1")
        self.assertEqual(len(h.controller.calls), 3)

    def test_policy_decisions(self):
        self.assertEqual(policy.manual("all", False, False), policy.Step.LAST)
        self.assertEqual(policy.manual("all", True, False), policy.Step.FIRST)
        self.assertEqual(policy.manual("off", True, False), policy.Step.STOP)
        self.assertEqual(policy.manual("off", True, True), policy.Step.ADJACENT)
        self.assertEqual(policy.transition("one", True, 0, 950, 1000, 0, 0),
                         policy.Transition.DETACH_WITH_HINT)
        self.assertEqual(policy.transition("off", True, 0, 0, 1000, 0, 0),
                         policy.Transition.ADVANCE)
        self.assertEqual(policy.transition("off", None, 0, 0, 1000, 0, 0),
                         policy.Transition.FINISH)
        self.assertFalse(policy.watch(0, 1000, 1000))
        self.assertTrue(policy.watch(1, 950.5, 1000))
        self.assertFalse(policy.watch(1, 0, 2**64))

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
