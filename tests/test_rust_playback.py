"""Operational LOCAL observer tests. No player or live controller required."""
import unittest
from unittest.mock import patch

from streamsr11 import rust_playback as bridge
from streamsr11.local import LocalSession
from streamsr11.playback import PlaybackState
from streamsr11.protocol import Frame, ProtocolError
from tests import test_local

START = Frame("a202", b'{"state":0,"song":{"id":1,"pos_id":1,"name":"first"}}')
TICK = Frame("a103", b"000003e8")
PAUSE = Frame("a202", b'{"state":1}')


class ConfigurationTests(unittest.TestCase):
    def test_no_native_library(self):
        with patch.object(bridge, "_native", None), patch.object(bridge, "Binding",
                                                               side_effect=OSError) as loader:
            self.assertFalse(bridge.configure())
            loader.assert_not_called()
            with self.assertLogs(bridge.__name__, level="WARNING"):
                self.assertFalse(bridge.configure(True))
            self.assertIs(type(bridge.new_playback()), PlaybackState)


@unittest.skipUnless(bridge._DEVELOPMENT.is_file(), "Build rust/playback-bridge first")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        native = patch.object(bridge, "_native", None)
        native.start()
        self.addCleanup(native.stop)
        self.assertTrue(bridge.configure(True, combined=False))
        self.session = LocalSession("127.0.0.1")
        self.addCleanup(self.session.close)
        self.session._observe(START)
        self.session._observe(TICK)
        self.state = self.session.playback
        self.assertTrue(self.state.native)

    def test_partial_status_duplicate_track_and_independent_snapshot(self):
        self.session._observe(PAUSE)
        paused = self.state.snapshot()
        self.assertEqual((paused["playback"], paused["progress_ms"]), ("paused", 1000))
        paused["status"]["song"].clear()
        self.assertEqual(self.state.snapshot()["status"]["song"]["name"], "first")
        self.session._observe(Frame("a202", b'{"song":{"id":1,"pos_id":2}}'))
        self.assertIsNone(self.state.progress_ms)
        self.assertNotIn("name", self.state.status["song"])
        self.assertTrue(self.state.native)

    def test_bad_frame_is_atomic(self):
        before = self.state.snapshot()
        for frame in [Frame("a202", b'{"song":null}'), Frame("a103", b"+0000001")]:
            with self.assertRaises(ProtocolError):
                self.session._observe(frame)
            self.assertEqual(self.state.snapshot(), before)
        self.session._observe(Frame("A103", b"FFFFFFFF"))
        self.assertEqual(self.state.progress_ms, 0xffffffff)
        self.assertTrue(self.state.native)

    def test_unsupported_values_keep_exact_python_semantics(self):
        with self.assertLogs(bridge.__name__, level="WARNING"):
            self.session._observe(Frame("a202", b'{"state":true,"code":18446744073709551619}'))
        self.assertFalse(self.state.native)
        self.assertEqual(self.state.status["code"], 18446744073709551619)
        self.assertEqual(self.state.snapshot()["playback"], "paused")

    def test_failure_after_native_commit_publishes_once(self):
        events = []
        self.session.frame_observer = lambda *event: events.append(event)
        original = self.state._binding.apply

        def lost_reply(*args):
            self.assertGreater(original(*args), 0)
            return -1

        with patch.object(self.state._binding, "apply", lost_reply), \
                self.assertLogs(bridge.__name__, level="WARNING"):
            self.session._observe(PAUSE)
        self.assertEqual(events, [("a202", {"state": 1}, None)])
        self.assertFalse(self.state.native)
        self.assertEqual(self.state.snapshot()["revision"], 3)
        self.assertEqual(self.state.progress_ms, 1000)
        self.session._observe(Frame("a202", b'{"song":{"id":2}}'))
        self.assertIsNone(self.state.progress_ms)

    def test_shutdown_releases_handle_without_clearing_last_snapshot(self):
        before = self.state.snapshot()
        handle = self.state._handle
        self.session.close()
        self.session.close()
        self.assertFalse(self.state.native)
        self.assertEqual(self.state.snapshot(), before)
        self.assertEqual(self.state._binding.apply(handle, 1, TICK.payload, 8,
                                                  self.state._binding.buffer(1), 1), -1)

    def test_pre_identity_notifications_and_no_repeat_on_failure(self):
        harness = test_local.LocalTests()
        steps = [(Frame("0599", b"0000"), [START, TICK, Frame("a599", b"0301")]),
                 (Frame("0202", b""), [PAUSE])]

        def action(session):
            state = session.playback
            self.assertTrue(state.native)
            with patch.object(state._binding, "apply", return_value=-1), \
                    self.assertLogs(bridge.__name__, level="WARNING"):
                session.status()
            self.assertFalse(state.native)
            return state.snapshot()

        after = harness.exchange(steps, action)
        self.assertEqual(after["revision"], 3)
        self.assertEqual(after["progress_ms"], 1000)
        self.assertEqual(after["status"]["song"]["id"], 1)
        self.assertEqual(after["playback"], "paused")

    def test_oversized_merged_metadata_preserves_last_committed_fields(self):
        import json
        def patch_field(name):
            self.session._observe(Frame("a202", json.dumps({name: "x" * 50000}).encode()))
        patch_field("alpha")
        patch_field("beta")
        self.assertTrue(self.state.native)
        with self.assertLogs(bridge.__name__, level="WARNING"):
            patch_field("gamma")
        self.assertFalse(self.state.native)
        self.assertEqual(self.state.revision, 5)
        for key in ("alpha", "beta", "gamma"):
            self.assertEqual(len(self.state.status[key]), 50000)
        self.assertEqual(self.state.progress_ms, 1000)
