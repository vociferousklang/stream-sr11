"""Prepare both queue orders without modifying the live queue or its store."""
from enum import IntEnum
import random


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


def plan(state, op, *, index=0, target=None, ids=(), shuffle=None):
    """Return the new play order and saved order without changing the live queue."""
    supplied = None
    if op == Edit.SHUFFLE and shuffle is not None and shuffle is not random.shuffle:
        tail = state.order[index:]
        shuffle(tail)
        supplied = state.order[:index] + tail
        op = Edit.INJECTED
    return _reference(state, op, index, target, ids, supplied)
