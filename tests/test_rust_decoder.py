"""Exercise the runtime binding independently of the standalone Rust example."""
import unittest
from unittest.mock import patch

from streamsr11 import rust_decoder as bridge
from streamsr11.protocol import Frame, FrameDecoder, ProtocolError
from tests import test_client, test_local


class DecoderFallbackTests(unittest.TestCase):
    def test_explicit_opt_in_and_unavailable_library(self):
        with patch.object(bridge, "_native", None), patch.object(
            bridge, "_load", side_effect=OSError
        ) as loader:
            self.assertFalse(bridge.configure())
            loader.assert_not_called()
            with self.assertLogs(bridge.__name__, level="WARNING"):
                self.assertFalse(bridge.configure(True))
            self.assertIs(type(bridge.new_decoder()), FrameDecoder)

    def test_bad_boundary_discards_entire_tentative_batch(self):
        def broken(data, size, slots, capacity):
            slots[1], slots[2] = 8, 7
            return 2

        decoder = bridge.RustDecoder(broken)
        self.assertEqual(decoder.feed(b"abcd0"), [])
        with self.assertLogs(bridge.__name__, level="WARNING"):
            self.assertEqual(decoder.feed(b"008FFFF0008"), [Frame("abcd", b""), Frame("FFFF", b"")])
        self.assertFalse(decoder.native)
        decoder.finish()


@unittest.skipUnless(bridge._DEVELOPMENT.is_file(), "Build rust/decoder-bridge first")
class RuntimeDecoderTests(unittest.TestCase):
    def setUp(self):
        self.decode = bridge._load(bridge._DEVELOPMENT)
        native = patch.object(bridge, "_native", self.decode)
        native.start()
        self.addCleanup(native.stop)

    def test_binary_and_maximum_payload(self):
        large = Frame("ABcd", bytes(65527))
        decoder = bridge.new_decoder()
        data = large.encode()
        self.assertEqual(decoder.feed(data[:-1]), [])
        with self.assertRaises(ProtocolError):
            decoder.finish()
        self.assertEqual(decoder.feed(data[-1:] + b"ABcd0008"), [large, Frame("ABcd", b"")])
        self.assertTrue(decoder.native)
        decoder.finish()

    def test_partial_payload_falls_back_without_repeating_previous_frame(self):
        decoder = bridge.new_decoder()
        self.assertEqual(decoder.feed(b"abcd0008BEEF000c\x00"), [Frame("abcd", b"")])
        self.assertEqual(decoder.buffered_bytes, 9)
        decoder._decode = lambda *args: -3
        with self.assertLogs(bridge.__name__, level="WARNING"):
            self.assertEqual(decoder.feed(b"\xffababc"), [Frame("BEEF", b"\x00\xffab")])
        self.assertFalse(decoder.native)
        self.assertEqual(decoder.feed(b"d0008"), [Frame("abcd", b"")])
        decoder.finish()

    def test_malformed_batch_poisons_only_one_connection(self):
        decoder = bridge.new_decoder()
        for data in (b"abcd0008zzzz0008", b"abcd0008", b""):
            with self.assertRaises(ProtocolError):
                decoder.feed(data)
        self.assertTrue(decoder.native)
        self.assertEqual(decoder.buffered_bytes, 0)
        with self.assertRaises(ProtocolError):
            decoder.finish()
        self.assertEqual(bridge.new_decoder().feed(b"abcd0008"), [Frame("abcd", b"")])

    def test_identity_uses_native_decoder(self):
        calls = []

        def counted(*args):
            calls.append(args[1])
            return self.decode(*args)

        with patch.object(bridge, "_native", counted):
            test_client.ClientTests().test_fragmented_identity()
        self.assertTrue(calls)

    def test_mid_session_failure_does_not_resend_status(self):
        def query(session):
            self.assertTrue(session.decoder.native)
            session.decoder._decode = lambda *args: -3
            result = session.status()
            self.assertFalse(session.decoder.native)
            return result

        h = test_local.LocalTests()
        steps = h.identity() + [(Frame("0202", b""), [Frame("a202", b'{"state":0}')])]
        with self.assertLogs(bridge.__name__, level="WARNING"):
            self.assertEqual(h.exchange(steps, query), {"state": 0})
