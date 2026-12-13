"""Queue ordering and persistence with a local fake controller."""
import random
import unittest
from unittest.mock import Mock

from streamsr11.queue import PlaybackQueue, QueueEntry, QueueState, QueueStore
from tests import test_queue


class SnapshotTests(unittest.TestCase):
    def test_repeated_tracks_and_incomplete_order(self):
        a, b, c = [QueueEntry(key, 7, key, "artist") for key in "abc"]
        state = QueueState(entries=[a, b, c], order=["a", "missing", "c"],
                           requested_entry_id="a")
        self.assertEqual(state.ordered_entries(), [a, c, b])
        self.assertEqual(state.upcoming(), [c])

    def test_irregular_duplicate_entry_ids_keep_old_lookup_rules(self):
        a, b, c = [QueueEntry(key, i, str(i), "artist") for i, key in enumerate("abb")]
        state = QueueState(entries=[a, b, c], order=["a", "b"], current_entry_id="a")
        self.assertEqual(state.ordered_entries(), [a, c, b])
        self.assertEqual(state.upcoming(), [b])


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.h = test_queue.QueueTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.q = self.h.queue

    def test_random_shuffle_with_current_and_history(self):
        h, q = self.h, self.q
        q.play_album(h.album_a, h.tracks_a[1]["device_track_id"])
        q.add_album(h.album_a)
        q._shuffle = random.shuffle
        original = q._state.order.copy()
        for _ in range(25):
            shuffled = q.set_shuffle(True)["order"]
            self.assertEqual(original[:2], shuffled[:2])
            self.assertCountEqual(original[2:], shuffled[2:])
            self.assertEqual(q.set_shuffle(False)["order"], original)
        self.assertEqual(len(h.controller.calls), 1)

    def test_shuffled_edits_survive_reopen(self):
        h, q = self.h, self.q
        initial = q.play_album(h.album_a)["order"]
        q.set_shuffle(True)
        q.add_track(h.tracks_a[0]["device_track_id"], 1)
        extra = q._state.order[1]
        self.assertNotEqual(extra, initial[0])
        q.remove(initial[2])
        q.reorder(extra, 2)
        live = q._state.order.copy()
        q.close()
        reopened = PlaybackQueue(library=h.cached, controller=h.controller,
                                 store=QueueStore(h.queue_path).open())
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.snapshot()["order"], live)
        self.assertFalse(reopened.snapshot()["active"])
        self.assertEqual(reopened.set_shuffle(False)["order"],
                         [initial[0], initial[1], extra, initial[3]])
        self.assertEqual(len(h.controller.calls), 1)

    def test_reorder_is_saved_once(self):
        q = self.q
        order = q.add_album(self.h.album_a)["order"]
        before = q._state.revision
        q.reorder(order[3], 0)
        expected = [order[3], *order[:3]]
        saved = self.h.store.load()
        self.assertEqual(saved.order, expected)
        self.assertEqual(saved.unshuffled_order, expected)
        self.assertEqual(saved.revision, before+1)
        self.assertFalse(self.h.controller.calls)

    def test_custom_shuffle_runs_once(self):
        order = self.q.add_album(self.h.album_a)["order"]
        self.q._shuffle = Mock(side_effect=lambda items: items.reverse())
        self.assertEqual(self.q.set_shuffle(True)["order"], order[::-1])
        self.q._shuffle.assert_called_once()
        self.assertEqual(self.q.set_shuffle(False)["order"], order)
