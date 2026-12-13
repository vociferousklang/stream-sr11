"""Optional LOCAL playback observation and stateless queue bindings."""
from collections import deque
from copy import deepcopy
import json
import logging
from pathlib import Path
import sys
import weakref

from .playback import PlaybackState
from .protocol import ProtocolError

_ROOT = Path(__file__).resolve().parents[1]
_NAME = "libsr11_playback_bridge." + ("dylib" if sys.platform == "darwin" else "so")
_DEVELOPMENT = _ROOT / "rust/playback-bridge/target/release" / _NAME
_BUNDLED = _ROOT.parent.parent / "Frameworks" / _NAME
_LOG = logging.getLogger(__name__)
_native = None


class QueueBinding:
    def __init__(self, lib):
        import ctypes as c
        for name, count in (("step", 3), ("transition", 7), ("watch", 3)):
            fn = getattr(lib, f"sr11_queue_{name}_v1")
            fn.argtypes = (c.c_int64,) * count
            fn.restype = c.c_int64
            setattr(self, name, fn)
        self.order = getattr(lib, "sr11_queue_order_v1", None)
        if self.order is not None:
            self.order.argtypes = (c.POINTER(c.c_uint32), c.c_size_t, c.c_size_t,
                                   c.c_uint8, c.c_uint8, c.c_size_t, c.c_size_t)
            self.order.restype = c.c_int64


class Binding:
    def __init__(self, path):
        import ctypes as c
        lib = c.PyDLL(str(path))
        try:
            self.queue = QueueBinding(lib)
        except AttributeError:
            self.queue = None  # Older playback libraries still support observation.
        self.open = lib.sr11_playback_open_v1
        self.open.argtypes = ()
        self.open.restype = c.c_uint64
        self.close = lib.sr11_playback_close_v1
        self.close.argtypes = (c.c_uint64,)
        self.close.restype = None
        self.apply = lib.sr11_playback_apply_v1
        self.apply.argtypes = (c.c_uint64, c.c_uint8, c.c_char_p, c.c_size_t,
                               c.c_void_p, c.c_size_t)
        self.apply.restype = c.c_int64
        self.buffer = c.create_string_buffer
        self.batch = getattr(lib, "sr11_playback_batch_v1", None)
        if self.batch is not None:
            self.batch.argtypes = (c.c_char_p, c.c_size_t, c.POINTER(c.c_uint16),
                                   c.c_size_t, c.c_uint64, c.POINTER(c.c_int64))
            self.batch.restype = c.c_int32


def configure(enabled=False, *, combined=True):
    """Configure future sessions before starting the backend's workers."""
    global _native
    _native = None
    bundled = _ROOT.parent.name == "Resources"
    path = _BUNDLED if bundled else _DEVELOPMENT
    if not enabled and not (bundled and path.is_file()):
        return False
    try:
        binding = Binding(path)
        if not combined:
            binding.batch = None
        probe = RustPlayback(binding)
        try:
            probe.observe_status(b'{"state":0}', {"state": 0})
            probe.observe_progress(b"000003e8")
            if not probe.native or probe.snapshot() != dict(
                    status={"state": 0}, playback="playing", progress_ms=1000, revision=2):
                raise ValueError("incompatible observer")
        finally:
            probe.close()
        _native = binding
    except (ImportError, OSError, AttributeError, ValueError):
        _LOG.warning("Rust playback unavailable. Using Python.")
    return _native is not None


def queue_binding():
    return None if _native is None else _native.queue


def disable_queue():
    if _native is not None:
        _native.queue = None


def new_playback():
    return RustPlayback(_native) if _native is not None else PlaybackState()


def _compatible(value):
    # serde_json may silently round integers outside its exact integer range.
    if type(value) is int:
        return -(1 << 63) <= value < (1 << 64)
    if isinstance(value, dict):
        return all(_compatible(v) for v in value.values())
    if isinstance(value, list):
        return all(_compatible(v) for v in value)
    return True


def _copy_patch(fields):
    """Detach callback-owned containers while sharing immutable JSON scalars."""
    return {k: deepcopy(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}


class RustPlayback(PlaybackState):
    """Keep the last committed snapshot available for a one-way Python fallback."""

    def __init__(self, binding):
        super().__init__()
        self._binding = binding
        self._handle = None
        self._release = None
        self._buffer = None
        self._label = "unknown"
        self.staged = deque()

    @property
    def batch(self):
        return self._binding.batch if self._handle != 0 else None

    def take_change(self, frame):
        expected, code = self.staged.popleft()
        if expected is not frame:
            self._fallback()
            return None
        return code

    @property
    def native(self):
        return self._handle is not None and self._handle != 0

    def close(self):
        self.staged.clear()
        if self._release is not None:
            self._release()
        self._handle = 0
        self._buffer = None

    def handle(self):
        if self._handle is None:
            handle = self._binding.open()
            if not handle:
                raise ValueError("observer unavailable")
            self._release = weakref.finalize(self, self._binding.close, handle)
            self._handle = handle
        return self._handle

    def _apply(self, progress, raw):
        self.handle()
        if self._buffer is None:
            self._buffer = self._binding.buffer(128 * 1024)
        payload = bytes(raw)
        return self._binding.apply(self._handle, progress, payload, len(payload),
                                   self._buffer, len(self._buffer))

    def _fallback(self):
        self.close()
        _LOG.warning("Using Python playback for the remainder of this LOCAL session.")

    def observe_status(self, raw, update, change=None):
        if not update:
            return
        if self._handle != 0:
            try:
                # Python treats bools like integers and rejects unhashable states.
                # Keep nonstandard identity types on the original implementation.
                song = update.get("song", {})
                if (isinstance(update.get("state"), (bool, list, dict))
                        or any(type(song.get(k)) in (bool, float, list, dict) for k in ("id", "pos_id"))
                        or not _compatible(update)):
                    raise ValueError("use reference semantics")
                if change is not None:
                    if not -6 <= change <= -1:
                        raise ValueError("unusable status change")
                    # Keep Python metadata for callbacks and rollback. Rust has
                    # already resolved the merged state and track boundary.
                    self._merge(update, change <= -4, _copy_patch)
                    self._label = ("playing", "paused", "unknown")[(-change - 1) % 3]
                    return
                n = self._apply(False, raw)
                if not 0 < n <= len(self._buffer):
                    raise ValueError("snapshot unavailable")
                data = json.loads(self._buffer[:n])
                status, progress = data["status"], data["progress_ms"]
                label, revision = data["playback"], data["revision"]
                if (not isinstance(status, dict) or type(revision) is not int
                        or revision != self.revision + 1
                        or label not in ("playing", "paused", "unknown")
                        or (progress is not None and (type(progress) is not int
                            or progress != self.progress_ms))):
                    raise ValueError("invalid snapshot")
                self.status, self.progress_ms = status, progress
                self._label, self.revision = label, revision
                return
            except (ValueError, OSError, TypeError, KeyError, RecursionError):
                self._fallback()
        super().update_status(update)

    def observe_progress(self, raw, change=None):
        if self._handle != 0:
            try:
                ms = self._apply(True, raw) if change is None else change
            except OSError:
                ms = -1
            if ms == (-2 if change is None else -8):
                raise ProtocolError("Invalid progress payload")
            if 0 <= ms <= 0xffffffff:
                self.progress_ms = ms
                self.revision += 1
                return ms
            self._fallback()
        return super().observe_progress(raw)

    def update_status(self, update):
        # A direct state injection has no original frame. Keep one owner.
        self.close()
        super().update_status(update)

    def update_progress(self, value):
        self.close()
        super().update_progress(value)

    def snapshot(self):
        if not self.native:
            return super().snapshot()
        return dict(status=deepcopy(self.status), progress_ms=self.progress_ms,
                    playback=self._label, revision=self.revision)
