"""Stateless queue policy. Only the existing Python controller may issue commands."""
from enum import IntEnum
import logging

from . import rust_playback

_LOG = logging.getLogger(__name__)
_MODES = ("off", "one", "all")


class Step(IntEnum):
    STOP = 0
    ADJACENT = 1
    FIRST = 2
    LAST = 3


class Transition(IntEnum):
    ADVANCE = 0
    FINISH = 1
    DETACH = 2
    DETACH_WITH_HINT = 3


def _native(name, *args):
    binding = rust_playback.queue_binding()
    if binding is None:
        return None
    if any(v is not None and (type(v) is not int or not 0 <= v <= 0xffffffff)
           for v in args):
        return None  # Preserve reference behaviour for nonstandard Python values.
    try:
        return getattr(binding, name)(*(-1 if v is None else v for v in args))
    except (OSError, ValueError, TypeError):
        _disable()
        return None


def _disable():
    rust_playback.disable_queue()
    _LOG.warning("Rust queue policy unavailable. Continuing with Python decisions.")


def manual(mode, forward, adjacent):
    # Independently check the result before allowing any user-directed selection.
    expected = Step.ADJACENT if adjacent else Step.STOP
    if not adjacent and mode == "all":
        expected = Step.FIRST if forward else Step.LAST
    if mode in _MODES:
        result = _native("step", _MODES.index(mode), int(forward), int(adjacent))
        if result is not None:
            if result == expected:
                return Step(result)
            _disable()
    return expected


def natural_hint(old, progress, duration, state, position):
    if not (old == 0 and progress is not None and duration and duration > 0):
        return False
    tolerance = min(5000, max(1, duration * 0.05))
    if progress < duration - tolerance:
        return False
    return bool(state == 2 or (position is not None and position <= 2000))


def transition(mode, matched, old, progress, duration, state, position):
    """matched is None at the end of the order, False for an unrelated track."""
    advance = matched is True and mode != "one"
    finish = matched is None and mode not in ("all", "one")
    if mode in _MODES:
        result = _native("transition", _MODES.index(mode),
                         None if matched is None else int(matched),
                         old, progress, duration, state, position)
        if result is not None:
            if (result in range(4) and (result == Transition.ADVANCE) == advance
                    and (result == Transition.FINISH) == finish):
                return Transition(result)
            _disable()
    if advance:
        return Transition.ADVANCE
    if finish:
        return Transition.FINISH
    if natural_hint(old, progress, duration, state, position):
        return Transition.DETACH_WITH_HINT
    return Transition.DETACH


def watch(state, progress, duration):
    result = _native("watch", state, progress, duration)
    if result in (0, 1):
        return bool(result)
    if result is not None:
        _disable()
    if duration and duration > 0:
        tolerance = min(5000, max(1, duration * 0.05))
        near_end = progress is None or progress >= duration - tolerance
    else:
        near_end = progress is None
    return state in (1, 2) and near_end
