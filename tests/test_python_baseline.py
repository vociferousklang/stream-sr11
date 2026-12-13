"""Language-neutral behavioural contract for the offline decoder benchmark."""
import json
from pathlib import Path
import unittest

from streamsr11.protocol import Frame, FrameDecoder, ProtocolError


class DecoderBaseline(unittest.TestCase):
    def test_vectors(self):
        path = Path(__file__).with_name("fixtures") / "decoder-baseline.json"
        for vector in json.loads(path.read_text(encoding="utf-8")):
            with self.subTest(vector=vector["name"]):
                decoder = FrameDecoder()
                for encoded, expected in zip(vector["chunks"], vector["outputs"], strict=True):
                    chunk = bytes.fromhex(encoded)
                    if expected == "error":
                        with self.assertRaises(ProtocolError):
                            decoder.feed(chunk)
                        with self.assertRaises(ProtocolError):
                            decoder.feed(b"0599000c0000")
                    else:
                        actual = [[f.command, f.payload.hex()] for f in decoder.feed(chunk)]
                        self.assertEqual(actual, expected)
                if vector.get("truncated") or "error" in vector["outputs"]:
                    with self.assertRaises(ProtocolError):
                        decoder.finish()
                else:
                    decoder.finish()

    def test_length_boundary(self):
        frame = Frame("a402", bytes(65535 - 8))
        wire = frame.encode()
        self.assertEqual(wire[:8], b"a402ffff")
        decoder = FrameDecoder()
        self.assertEqual(decoder.feed(wire[:-1]), [])
        self.assertEqual(decoder.feed(wire[-1:]), [frame])
        decoder.finish()
        with self.assertRaises(ProtocolError):
            Frame("a402", frame.payload + b"x").encode()
