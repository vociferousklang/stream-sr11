"""Combined LOCAL observer, exercised with in-memory reads and loopback only."""
import unittest
from unittest.mock import patch

from streamsr11 import rust_decoder, rust_playback
from streamsr11.local import LocalSession
from streamsr11.protocol import Frame, ProtocolError
from tests import test_local
from tests.test_rust_playback import START, TICK, PAUSE


def wire(*frames):
    return b"".join(frame.encode() for frame in frames)


@unittest.skipUnless(rust_decoder._DEVELOPMENT.is_file() and rust_playback._DEVELOPMENT.is_file(),
                     "Build both native bridges first")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        for module in (rust_decoder, rust_playback):
            native = patch.object(module, "_native", None)
            native.start()
            self.addCleanup(native.stop)
            self.assertTrue(module.configure(True))
        self.s = LocalSession("127.0.0.1")
        self.addCleanup(self.s.close)
        self.d, self.state = self.s.decoder, self.s.playback
        self.assertIsInstance(self.d, rust_decoder.BatchDecoder)
        self.events = []
        self.s.frame_observer = lambda *args: self.events.append(self.state.snapshot())

    def test_one_call_and_no_future_state(self):
        reply = Frame("a599", b"0301")
        change = Frame("A202", b'{"state":null,"song":{"id":3,"pos_id":4}}')
        with patch.object(self.d, "_decode", wraps=self.d._decode) as scan, \
                patch.object(self.state._binding, "apply", side_effect=AssertionError):
            frames = self.d.feed(wire(reply, START, TICK, PAUSE, change, START))
            self.assertEqual(self.state.revision, 0)
            for frame in frames:
                self.s._observe(frame)
            scan.assert_called_once()
        self.assertEqual([e["revision"] for e in self.events], list(range(1, 6)))
        self.assertEqual([e["progress_ms"] for e in self.events], [None, 1000, 1000, None, None])
        self.assertEqual([e["playback"] for e in self.events],
                         ["playing", "playing", "paused", "unknown", "playing"])
        self.assertNotIn("name", self.events[3]["status"]["song"])
        self.assertTrue(self.state.native)

    def test_callback_cannot_mutate_metadata(self):
        def mutate(command, update, ms):
            update["song"]["tags"][0].clear()
        self.s.frame_observer = mutate
        self.s._observe(self.d.feed(Frame("a202", b'{"song":{"tags":[{"a":2}]}}').encode())[0])
        self.assertEqual(self.state.status["song"]["tags"], [{"a": 2}])

    def test_bad_notifications_reported_in_order(self):
        frames = self.d.feed(wire(START, Frame("a202", b'{"song":null}'),
                                  Frame("a103", b"+0000001"), TICK))
        self.s._observe(frames[0])
        for frame in frames[1:3]:
            with self.assertRaises(ProtocolError):
                self.s._observe(frame)
            self.assertEqual(self.state.snapshot(), self.events[0])
        self.s._observe(frames[-1])
        self.assertEqual(self.state.progress_ms, 1000)
        self.assertEqual(len(self.events), 2)
        self.assertTrue(self.state.native)

    def test_bad_header_poisons_read(self):
        for chunk in (wire(START) + b"xxxx0008", wire(TICK)):
            with self.assertRaises(ProtocolError):
                self.d.feed(chunk)
        self.assertFalse(self.state.staged)
        self.assertEqual(self.state.revision, 0)

    def lost_reply(self, decoder):
        original = decoder._decode

        def lose(*args):
            self.assertGreater(original(*args), 0)
            return -3
        decoder._decode = lose

    def test_lost_reply_with_partial_prefix(self):
        first, = self.d.feed(wire(START) + wire(TICK)[:10])
        self.s._observe(first)
        self.lost_reply(self.d)
        with self.assertLogs(rust_decoder.__name__):
            for frame in self.d.feed(wire(TICK)[10:] + wire(PAUSE)):
                self.s._observe(frame)
        self.d.finish()
        self.assertFalse(self.d.native or self.state.native)
        self.assertEqual([e["revision"] for e in self.events], [1, 2, 3])
        self.assertEqual(self.state.progress_ms, 1000)
        self.assertEqual(self.state.snapshot()["playback"], "paused")

    def test_lost_reply_does_not_repeat_request(self):
        steps = [(Frame("0599", b"0000"), [START, TICK, Frame("a599", b"0301")]),
                 (Frame("0202", b""), [PAUSE])]

        def action(session):
            self.lost_reply(session.decoder)
            with self.assertLogs(rust_decoder.__name__):
                session.status()
            return session.playback.snapshot()

        result = test_local.LocalTests().exchange(steps, action)
        self.assertEqual((result["revision"], result["playback"]), (3, "paused"))

    def test_nonstandard_state_discards_future_changes(self):
        frames = self.d.feed(wire(START, Frame("a202", b'{"state":true}'), TICK))
        with self.assertLogs(rust_playback.__name__):
            for frame in frames:
                self.s._observe(frame)
        self.assertFalse(self.state.native or self.state.staged)
        self.assertEqual(self.state.snapshot()["playback"], "paused")
        self.assertEqual(self.state.revision, 3)
