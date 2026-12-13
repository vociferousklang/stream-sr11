"""Prepare both queue orders without modifying the live queue or its store."""
from enum import IntEnum
import logging
import random

from . import rust_playback

_LOG = logging.getLogger(__name__)
_LIMIT = 65536


class Edit(IntEnum):
    INSERT = 0
    REMOVE = 1
    MOVE = 2
    KEEP = 3
    SHUFFLE = 4
    INJECTED = 5
    RESTORE = 6
    REPLACE = 7


def _reference(state, op, index, target, ids, supplied):
    order = state.order.copy()
    saved = state.unshuffled_order.copy()
    if op == Edit.INSERT:
        order[index:index] = ids
        at = len(saved) if state.shuffle else index
        saved[at:at] = ids
    elif op == Edit.REMOVE:
        order = [item for item in order if item != target]
        saved = [item for item in saved if item != target]
    elif op == Edit.MOVE:
        order.remove(target)
        order.insert(index, target)
        if not state.shuffle:
            saved = order.copy()
        elif target in saved:
            saved.remove(target)
            saved.insert(index, target)
    elif op == Edit.KEEP:
        order = order[:index]
        saved = order.copy()
    elif op == Edit.INJECTED:
        return supplied, order
    elif op == Edit.SHUFFLE:
        tail = order[index:]
        random.shuffle(tail)
        return order[:index] + tail, order
    elif op == Edit.RESTORE:
        order = saved.copy()
    elif op == Edit.REPLACE:
        return list(ids), list(ids)
    else:
        raise ValueError("unknown queue edit")
    return order, saved


def _native(fn, state, op, index, target, ids, supplied):
    import ctypes as c
    order = state.order
    n = len(order)
    pool = list(ids) if op == Edit.REPLACE else order + list(ids)
    capacity = max(1, n, len(pool))
    if capacity > _LIMIT:
        return None
    slots = {key: i for i, key in enumerate(order)}
    saved = state.unshuffled_order
    if (len(slots) != n or len(saved) != n or set(saved) != slots.keys()
            or len(set(pool)) != len(pool) or (target is not None and target not in slots)):
        return None  # Preserve legacy behaviour for irregular stored orders.
    buf = (c.c_uint32 * (2 * capacity))()
    buf[capacity:capacity+n] = [slots[key] for key in saved]
    if supplied is not None:
        buf[:n] = [slots[key] for key in supplied]
    a, b = index, 0
    if op == Edit.INSERT:
        b = len(ids)
    elif op == Edit.REPLACE:
        a = len(ids)
    elif op in (Edit.REMOVE, Edit.MOVE):
        a, b = slots[target], index
    size = fn(buf, capacity, n, state.shuffle, op, a, b)
    if not 0 <= size <= len(pool):
        raise ValueError("invalid queue length")
    return ([pool[i] for i in buf[:size]],
            [pool[i] for i in buf[capacity:capacity+size]])


def plan(state, op, *, index=0, target=None, ids=(), shuffle=None):
    """Check deterministic edits before committing. Draw a random suffix only once."""
    supplied = None
    if op == Edit.SHUFFLE and shuffle is not None and shuffle is not random.shuffle:
        tail = state.order[index:]
        shuffle(tail)
        supplied = state.order[:index] + tail
        op = Edit.INJECTED
    binding = rust_playback.queue_binding()
    fn = getattr(binding, "order", None)
    args = state, op, index, target, ids, supplied
    if fn is None:
        return _reference(*args)
    expected = None if op == Edit.SHUFFLE else _reference(*args)
    try:
        result = _native(fn, *args)
        if result is not None:
            if op == Edit.SHUFFLE:
                order, saved = result
                if (saved == state.order and order[:index] == saved[:index]
                        and len(order) == len(saved) and set(order) == set(saved)):
                    return result
            elif result == expected:
                return result
            raise ValueError("queue edit disagrees with reference")
    except (OSError, IndexError, KeyError, ValueError, TypeError, OverflowError):
        binding.order = None
        _LOG.warning("Rust queue ordering unavailable. Continuing with Python ordering.")
    return expected if expected is not None else _reference(*args)
