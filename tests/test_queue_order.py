"""Queue ordering and persistence with a local fake controller."""
import random
import unittest
from unittest.mock import Mock, patch

from streamsr11 import queue_order, rust_playback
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


@unittest.skipUnless(rust_playback._DEVELOPMENT.is_file(), "Build playback-bridge first")
class NativeOrderTests(unittest.TestCase):
    def setUp(self):
        native = patch.object(rust_playback, "_native", None)
        native.start()
        self.addCleanup(native.stop)
        self.assertTrue(rust_playback.configure(True))
        self.binding = rust_playback.queue_binding()
        self.assertIsNotNone(self.binding.order)
        self.h = test_queue.QueueTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.q = self.h.queue

    def test_native_random_shuffle_with_current_and_history(self):
        h, q = self.h, self.q
        q.play_album(h.album_a, h.tracks_a[1]["device_track_id"])
        q.add_album(h.album_a)
        q._shuffle = random.shuffle
        original = q._state.order.copy()
        with patch.object(self.binding, "order", wraps=self.binding.order) as edit:
            for _ in range(25):
                shuffled = q.set_shuffle(True)["order"]
                self.assertEqual(original[:2], shuffled[:2])
                self.assertCountEqual(original[2:], shuffled[2:])
                self.assertEqual(q.set_shuffle(False)["order"], original)
            self.assertEqual([c.args[4] for c in edit.call_args_list], [4, 6] * 25)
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
        self.assertIsNotNone(self.binding.order)

    def test_bad_result_does_not_publish_or_double_apply(self):
        q = self.q
        order = q.add_album(self.h.album_a)["order"]
        before = q._state.revision
        original = self.binding.order

        def corrupt(buf, *args):
            size = original(buf, *args)
            buf[0], buf[1] = buf[1], buf[0]  # valid membership, wrong move
            return size

        self.binding.order = corrupt
        with self.assertLogs(queue_order.__name__):
            q.reorder(order[3], 0)
        expected = [order[3], *order[:3]]
        saved = self.h.store.load()
        self.assertEqual(saved.order, expected)
        self.assertEqual(saved.unshuffled_order, expected)
        self.assertEqual(saved.revision, before+1)
        self.assertIsNone(self.binding.order)
        self.assertIs(rust_playback.queue_binding(), self.binding)
        self.assertFalse(self.h.controller.calls)

    def test_bridge_error_does_not_run_custom_shuffle_twice(self):
        order = self.q.add_album(self.h.album_a)["order"]
        self.q._shuffle = Mock(side_effect=lambda items: items.reverse())
        self.binding.order = Mock(side_effect=OSError)
        with self.assertLogs(queue_order.__name__):
            self.assertEqual(self.q.set_shuffle(True)["order"], order[::-1])
        self.q._shuffle.assert_called_once()
        self.assertEqual(self.q.set_shuffle(False)["order"], order)

    def test_current_protected_against_corrupt_shuffle(self):
        self.q._shuffle = random.shuffle
        initial = self.q.play_album(self.h.album_a)["order"]
        original = self.binding.order

        def damage(buf, *args):
            size = original(buf, *args)
            buf[0], buf[1] = buf[1], buf[0]
            return size

        self.binding.order = damage
        with self.assertLogs(queue_order.__name__):
            actual = self.q.set_shuffle(True)["order"]
        self.assertEqual(actual[0], initial[0])
        self.assertCountEqual(actual, initial)
        self.assertIsNone(self.binding.order)

    def test_legacy_bridge_and_large_queue_use_python(self):
        with patch.object(self.binding, "order", None):
            self.q.add_album(self.h.album_a)
        with patch.object(queue_order, "_LIMIT", 3), \
                patch.object(self.binding, "order", side_effect=AssertionError):
            self.q.set_shuffle(True)
            self.q.clear_upcoming()
        self.assertEqual(self.q._state.order, [])
        self.assertEqual(self.h.store.load().unshuffled_order, [])
