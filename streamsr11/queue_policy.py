"""Stateless queue policy. Only the existing Python controller may issue commands."""
from enum import IntEnum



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


def manual(mode, forward, adjacent):
    if adjacent:
        return Step.ADJACENT
    if mode == "all":
        return Step.FIRST if forward else Step.LAST
    return Step.STOP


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
    if advance:
        return Transition.ADVANCE
    if finish:
        return Transition.FINISH
    if natural_hint(old, progress, duration, state, position):
        return Transition.DETACH_WITH_HINT
    return Transition.DETACH


def watch(state, progress, duration):
    if duration and duration > 0:
        tolerance = min(5000, max(1, duration * 0.05))
        near_end = progress is None or progress >= duration - tolerance
    else:
        near_end = progress is None
    return state in (1, 2) and near_end
