import unittest
from streamsr11.protocol import Frame, FrameDecoder, ProtocolError, IDENTIFY, OBSERVED_SR11_IDENTITY

# Exact reported wire strings, not independently extracted from original PCAP.
FIXTURES = [b'0599000c0000', b'a599000c0301', b'05010008', b'0607000c0000',
            b'02020008', b'0100001f00000002Robin In Meadow',
            b'0100001f00010002Robin In Meadow', b'0201000c0000']


class ProtocolTests(unittest.TestCase):
    def test_reported_frames_round_trip(self):
        for raw in FIXTURES:
            with self.subTest(raw=raw):
                decoder = FrameDecoder()
                frames = decoder.feed(raw)
                self.assertEqual(len(frames), 1)
                self.assertEqual(frames[0].encode(), raw)
                decoder.finish()

    def test_every_two_chunk_boundary(self):
        for raw in FIXTURES:
            for n in range(len(raw) + 1):
                d = FrameDecoder()
                self.assertEqual([f.encode() for f in d.feed(raw[:n]) + d.feed(raw[n:])], [raw])
                d.finish()

    def test_coalesced_and_partial(self):
        d = FrameDecoder()
        raw = b''.join(FIXTURES)
        frames = d.feed(raw[:-1]) + d.feed(raw[-1:])
        self.assertEqual([f.encode() for f in frames], FIXTURES)
        d.finish()

    def test_bytewise(self):
        d = FrameDecoder()
        frames = []
        for byte in b''.join(FIXTURES):
            frames.extend(d.feed(bytes([byte])))
        self.assertEqual([f.encode() for f in frames], FIXTURES)
        d.finish()

    def test_invalid_headers(self):
        for raw in (b'zzzz0008', b'0100zzzz', b'01000007'):
            d = FrameDecoder()
            with self.assertRaises(ProtocolError):
                d.feed(raw)
            with self.assertRaises(ProtocolError):
                d.feed(FIXTURES[0])

    def test_truncated(self):
        for raw in (b'0599', b'0599000c00'):
            d = FrameDecoder()
            d.feed(raw)
            with self.assertRaises(ProtocolError):
                d.finish()

    def test_length_counts_bytes(self):
        self.assertEqual(Frame('0100', 'é'.encode()).encode(), b'0100000a\xc3\xa9')

    def test_invalid_encode(self):
        with self.assertRaises(ProtocolError):
            Frame('zzzz', b'').encode()
        with self.assertRaises(ProtocolError):
            Frame('0100', b'x' * 65528).encode()

    def test_identity_constants(self):
        self.assertEqual(IDENTIFY.encode(), FIXTURES[0])
        self.assertEqual(OBSERVED_SR11_IDENTITY.encode(), FIXTURES[1])
