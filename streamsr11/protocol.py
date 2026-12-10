"""FiiO Link framing, based on a capture of the official app.

Only the observed ASCII header format is supported. Payloads remain opaque
bytes until their encoding and semantics are established from captures.
"""
from dataclasses import dataclass
import re

HEADER_SIZE = 8
MAX_FRAME_SIZE = 0xffff
_HEX4 = re.compile(rb'[0-9a-fA-F]{4}')


class ProtocolError(ValueError):
    """Malformed or incomplete frame; discard this connection rather than resync."""


@dataclass(frozen=True)
class Frame:
    command: str
    payload: bytes

    def encode(self) -> bytes:
        command = self.command.encode('ascii')
        if not _HEX4.fullmatch(command):
            raise ProtocolError('Command must contain four ASCII hexadecimal characters')
        length = HEADER_SIZE + len(self.payload)
        if length > MAX_FRAME_SIZE:
            raise ProtocolError('Frame exceeds four-character length field')
        return command + f'{length:04x}'.encode('ascii') + self.payload


class FrameDecoder:
    """Incremental TCP decoder; preserves incomplete frames between reads."""
    def __init__(self):
        self._buffer = bytearray()
        self._failed = False

    @property
    def buffered_bytes(self) -> int:
        """Number of bytes belonging to an incomplete frame."""
        return len(self._buffer)

    def feed(self, data: bytes) -> list:
        if self._failed:
            raise ProtocolError('Decoder failed; open a new connection')
        self._buffer.extend(data)
        frames = []
        offset = 0
        try:
            while len(self._buffer) - offset >= HEADER_SIZE:
                header = bytes(self._buffer[offset:offset + HEADER_SIZE])
                if not _HEX4.fullmatch(header[:4]) or not _HEX4.fullmatch(header[4:]):
                    raise ProtocolError('Invalid ASCII hexadecimal header')
                length = int(header[4:], 16)
                if length < HEADER_SIZE:
                    raise ProtocolError('Total length is shorter than header')
                if len(self._buffer) - offset < length:
                    break
                frames.append(Frame(header[:4].decode('ascii'),
                                    bytes(self._buffer[offset + HEADER_SIZE:offset + length])))
                offset += length
        except ProtocolError:
            self._failed = True
            self._buffer.clear()
            raise
        del self._buffer[:offset]
        return frames

    def finish(self):
        if self._failed or self._buffer:
            raise ProtocolError('Stream ended with malformed or incomplete data')


# Exact bytes from the 4 December report, not inferred command semantics.
IDENTIFY = Frame('0599', b'0000')
OBSERVED_SR11_IDENTITY = Frame('a599', b'0301')
