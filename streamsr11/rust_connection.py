"""Optional scalar Rust policy for the single Python-owned LOCAL socket."""
import logging
import math
from pathlib import Path
import sys

from .lifecycle import CloseReason

_ROOT = Path(__file__).resolve().parents[1]
_NAME = "libsr11_connection_bridge." + ("dylib" if sys.platform == "darwin" else "so")
_DEVELOPMENT = _ROOT / "rust/connection-bridge/target/release" / _NAME
_BUNDLED = _ROOT.parent.parent / "Frameworks" / _NAME
_LOG = logging.getLogger(__name__)
_native = None
# Explicit ABI codes, independent of enum declaration order.
_CODES = {
    CloseReason.CLIENT_REQUEST: 0, CloseReason.PEER_FIN: 1, CloseReason.PEER_RST: 2,
    CloseReason.REFUSED: 3, CloseReason.CONNECT_TIMEOUT: 4, CloseReason.REQUEST_TIMEOUT: 5,
    CloseReason.EOF: 6, CloseReason.TRANSPORT_ERROR: 7, CloseReason.PROTOCOL_ERROR: 8,
    CloseReason.CANCELLED: 9, CloseReason.IDENTITY_MISMATCH: 8, CloseReason.UNKNOWN: 8,
}
FAILED = -1.0
CANCELLED = -2.0


class Binding:
    def __init__(self, path):
        import ctypes as c
        lib = c.PyDLL(str(path))
        self.failure = lib.sr11_connection_failure_v1
        self.failure.argtypes = (c.c_uint8, c.c_uint32, c.c_uint32, c.c_uint8,
                                 c.c_double, c.c_double, c.c_double)
        self.failure.restype = c.c_double
        self.current = lib.sr11_connection_current_v1
        self.current.argtypes = (c.c_uint8, c.c_uint64, c.c_uint64)
        self.current.restype = c.c_int32
        self.settle = lib.sr11_connection_settle_v1
        self.settle.argtypes = (c.c_double,) * 3
        self.settle.restype = c.c_double
        if (self.failure(3, 2, 3, 0, 2, 3, 2) != 3
                or self.failure(8, 1, 3, 0, 2, 3, 2) != FAILED
                or self.failure(3, 1, 3, 1, 2, 3, 2) != CANCELLED
                or self.current(1, 3, 2) != 0 or self.current(1, 3, 3) != 1
                or self.settle(2, 3, 2) != 1):
            raise ValueError("incompatible connection bridge")


def configure(enabled=False):
    global _native
    _native = None
    bundled = _ROOT.parent.name == "Resources"
    path = _BUNDLED if bundled else _DEVELOPMENT
    if not enabled and not (bundled and path.is_file()):
        return False
    try:
        _native = Binding(path)
    except (ImportError, OSError, AttributeError, ValueError):
        _disable()
    return _native is not None


def _disable():
    global _native
    _native = None
    _LOG.warning("Rust connection policy unavailable. Using Python for this backend.")


def current(state, generation):
    expected = state.is_current_generation(generation)
    binding = _native
    if binding is not None and all(type(n) is int and 0 <= n < 2**64
                                   for n in (state.generation, generation)):
        try:
            answer = binding.current(state.connected, state.generation, generation)
            if answer == expected:
                return bool(answer)
        except (OSError, ValueError, TypeError):
            pass
        _disable()
    return expected


def recovery(reason, attempt, limit, cancelled, initial, cap, multiplier, expected):
    """Check before waiting. A faulty bridge must never add an attempt."""
    binding = _native
    if (binding is None or limit > 0xffffffff
            or not all(type(v) in (int, float) and 0 <= v <= 2**53
                       for v in (initial, cap, multiplier))):
        return expected
    try:
        answer = binding.failure(_CODES[reason], attempt, limit, cancelled, initial, cap, multiplier)
        if answer == expected or (0 <= answer <= cap and expected >= 0
                                  and math.isclose(answer, expected, rel_tol=1e-14)):
            return answer
    except (OSError, ValueError, TypeError):
        pass
    _disable()
    return expected


def settle(closed, now, interval):
    expected = max(0.0, closed + interval - now)
    binding = _native
    if binding is not None:
        try:
            answer = binding.settle(closed, now, interval)
            if answer == expected:
                return answer
        except (OSError, ValueError, TypeError):
            pass
        _disable()
    return expected
