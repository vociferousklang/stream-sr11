"""Optional Rust frame decoder for identity and LOCAL connections.

Only the host owns unconsumed bytes. A native call sees the pending prefix and
one read, and commits nothing until all returned boundaries have been checked.
"""
import logging
from pathlib import Path
import sys

from .protocol import Frame, FrameDecoder, HEADER_SIZE, ProtocolError

_ROOT = Path(__file__).resolve().parents[1]
_NAME = "libsr11_decoder_bridge." + ("dylib" if sys.platform == "darwin" else "so")
_DEVELOPMENT = _ROOT / "rust/decoder-bridge/target/release" / _NAME
_BUNDLED = _ROOT.parent.parent / "Frameworks" / _NAME
_MAX_BYTES = 1 << 20
_LOG = logging.getLogger(__name__)
_native = None


def _load(path):
    import ctypes

    # Hold the GIL while this bounded, CPU-only function borrows the buffers.
    library = ctypes.PyDLL(str(path))
    decode = library.sr11_decode_v1
    decode.argtypes = (ctypes.c_char_p, ctypes.c_size_t,
                       ctypes.POINTER(ctypes.c_uint16), ctypes.c_size_t)
    decode.restype = ctypes.c_int32
    slots = (ctypes.c_uint16 * 3)()
    probe = b"a599000c0301a1030010"
    if (decode(probe, len(probe), slots, len(slots)) != 1
            or slots[0] != 16 or slots[1] != 12
            or decode(b"abcd0007", 8, slots, 3) != -2):
        raise ValueError("incompatible decoder")
    return decode


def configure(enabled=False):
    """Select once before backend workers start. Existing streams keep their decoder."""
    global _native
    _native = None
    bundled = _ROOT.parent.name == "Resources"
    path = _BUNDLED if bundled else _DEVELOPMENT
    if not enabled and not (bundled and path.is_file()):
        return False
    try:
        _native = _load(path)
    except (ImportError, OSError, AttributeError, ValueError):
        _LOG.warning("Rust decoder unavailable. Using Python framing.")
    return _native is not None


def new_decoder(playback=None):
    decode = _native
    if decode is not None and getattr(playback, "batch", None) is not None:
        return BatchDecoder(playback)
    return FrameDecoder() if decode is None else RustDecoder(decode)


class RustDecoder(FrameDecoder):
    def __init__(self, decode):
        import ctypes
        super().__init__()
        self._decode = decode
        self._slot = ctypes.c_uint16
        self._lengths = (self._slot * 513)()
        self._needed = HEADER_SIZE

    @property
    def native(self):
        return self._decode is not None

    def _fallback(self, data):
        self._decode = None
        _LOG.warning("Rust decoder unavailable for this stream. Using Python framing.")
        return super().feed(data)

    def _scan(self, wire, size, lengths):
        return self._decode(wire, size, lengths, len(lengths))

    def feed(self, data):
        if self._failed or self._decode is None:
            return super().feed(data)
        if type(data) is not bytes:
            # Use the exact byte count even for typed memoryviews.
            data = memoryview(data).tobytes()
        size = len(self._buffer) + len(data)
        if size < self._needed:
            self._buffer.extend(data)
            return []
        if size > _MAX_BYTES:
            return self._fallback(data)
        wire = bytes(self._buffer) + data if self._buffer else data
        slots = 1 + size // HEADER_SIZE
        if slots > len(self._lengths):
            self._lengths = (self._slot * slots)()
        lengths = self._lengths
        try:
            count = self._scan(wire, size, lengths)
        except OSError:
            return self._fallback(data)
        # One complete socket read needs no batch list or pending-buffer update.
        if count == 1 and not self._buffer and lengths[1] == size and not lengths[0]:
            try:
                return [Frame(wire[:4].decode("ascii"), wire[HEADER_SIZE:])]
            except UnicodeDecodeError:
                return self._fallback(data)
        if count in (-1, -2):
            self._failed = True
            self._buffer.clear()
            raise ProtocolError("Invalid ASCII hexadecimal header" if count == -1
                                else "Total length is shorter than header")
        if not 0 <= count < slots:
            return self._fallback(data)

        frames = []
        offset = 0
        for i in range(1, count + 1):
            length = lengths[i]
            end = offset + length
            if length < HEADER_SIZE or end > size:
                return self._fallback(data)
            try:
                command = wire[offset:offset + 4].decode("ascii")
            except UnicodeDecodeError:
                return self._fallback(data)
            frames.append(Frame(command, wire[offset + HEADER_SIZE:end]))
            offset = end
        pending = size - offset
        needed = lengths[0]
        if (pending < HEADER_SIZE and needed) or (pending >= HEADER_SIZE and needed <= pending):
            return self._fallback(data)
        self._buffer[:] = wire[offset:]
        self._needed = needed or HEADER_SIZE
        return frames


class BatchDecoder(RustDecoder):
    """Frame a LOCAL read and stage Rust observations until each frame is consumed."""

    def __init__(self, playback):
        import ctypes
        super().__init__(playback.batch)
        self._playback = playback
        self._result_type = ctypes.c_int64
        self._results = (self._result_type * len(self._lengths))()

    def _scan(self, wire, size, lengths):
        if len(lengths) > len(self._results):
            self._results = (self._result_type * len(lengths))()
        try:
            handle = self._playback.handle()
        except ValueError:
            return -3
        return self._decode(wire, size, lengths, len(lengths), handle, self._results)

    def _fallback(self, data):
        # An unusable reply might have advanced the private Rust observer.
        # Drop it before replaying just the unread prefix and current bytes.
        self._playback.close()
        return super()._fallback(data)

    def feed(self, data):
        state = self._playback
        if state.batch is None:
            self._decode = None
        frames = super().feed(data)
        if frames and self.native:
            for i, frame in enumerate(frames, 1):
                code = self._results[i]
                if frame.command.lower() in ("a103", "a202"):
                    state.staged.append((frame, code))
        return frames
