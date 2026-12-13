"""Opt-in, bounded comparison of DLNA observations. No device or API access."""
from collections import deque
from pathlib import Path
import re
import subprocess
import threading

_HELPER = Path(__file__).resolve().parents[1] / "rust/dlna/target/release/dlna_shadow"
_STATES = {"PLAYING": "Playing", "PAUSED_PLAYBACK": "Paused", "STOPPED": "Stopped",
           "TRANSITIONING": "Opening", "NO_MEDIA_PRESENT": "Empty"}
_CLOCK = re.compile(r"[0-9]{1,4}:[0-9]{1,2}:[0-9]{1,2}(?:\.[0-9]{1,12})?")
_REPLY = re.compile(r"(Playing|Paused|Stopped|Opening|Empty)\t(-|[0-9]{1,12})\t(-|[0-9]{1,12})\t([01])")
_FIELDS = ("state", "position", "duration", "movement")
_LIMIT = 16
_DECISIONS = {"Advance", "Adopt", "Finish", "Wait", "Hold", "Interrupt", "Recover", "Takeover"}


def _clock(value):
    if value in (None, "", "NOT_IMPLEMENTED"):
        return "-"
    if not isinstance(value, str) or len(value) > 24 or not _CLOCK.fullmatch(value):
        return None
    return value


def _number(value):
    return "-" if value is None else str(value)


def _compare(batch):
    payload = "".join(line for line, _ in batch).encode("ascii")
    result = subprocess.run([str(_HELPER)], input=payload, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env={}, timeout=1.0, check=True)
    lines = result.stdout.decode("ascii").splitlines()
    if len(lines) != len(batch):
        raise ValueError("incomplete comparison")
    differences = []
    for line, (_, expected) in zip(lines, batch):
        timing, sep, actual = line.rpartition("\t")
        if len(expected) == 4:
            timing, actual = line, None
        elif not sep or actual not in _DECISIONS:
            raise ValueError("invalid decision")
        reply = _REPLY.fullmatch(timing)
        if not reply:
            raise ValueError("invalid comparison")
        fields = [key for key, a, b in zip(_FIELDS, expected, reply.groups()) if a != b]
        differences.append((fields, actual))
    return differences


class DlnaShadow:
    """Background observer. Only aggregate counters leave this object."""

    def __init__(self):
        self._condition = threading.Condition()
        self._pending = deque()
        self._history = deque(maxlen=_LIMIT)
        self._pairs = {}
        self._closed = False
        self._counts = dict(submitted=0, compared=0, mismatches=0, skipped=0,
                            dropped=0, failures=0, decisions=0, decision_mismatches=0,
                            **dict.fromkeys(_FIELDS, 0))
        self._thread = threading.Thread(target=self._run, name="dlna-shadow", daemon=True)
        self._thread.start()

    def _context(self, decision, previous, state, position, duration):
        now, relation, following, recovering, catalogue, outcome = decision
        if relation not in ("same", "other", "next", "missing"):
            raise ValueError("invalid relation")
        if catalogue is not None and (type(catalogue) is not int or not 0 <= catalogue < 10**12):
            raise ValueError("invalid duration")
        if outcome not in _DECISIONS and outcome not in ("Wait", "Correct", "Failed"):
            raise ValueError("invalid outcome")
        if previous is None or recovering:
            self._history.clear()
        while self._history and now - self._history[0][0] > 3:
            self._history.popleft()
        context = [relation, str(int(following)), str(int(recovering)), _number(catalogue)]
        context.extend(f"{int((now - at) * 1000)}/{p}/{d}" for at, p, d in self._history)
        if state == "PLAYING" and relation == "same" and outcome in ("Hold", "Recover"):
            self._history.append((now, position, duration))
        else:
            self._history.clear()
        return ",".join(context), outcome

    def observe(self, state, relative, length, previous, position, duration, moves, *,
                decision=None, startup_ms=None):
        # Do not retain the source dictionary, URI, song, endpoint or metadata.
        raw_position, raw_duration = _clock(relative), _clock(length)
        with self._condition:
            if self._closed:
                return
            self._counts["submitted"] += 1
            if state not in _STATES or raw_position is None or raw_duration is None:
                self._history.clear()
                self._counts["skipped"] += 1
                return
            if len(self._pending) >= _LIMIT:
                self._history.clear()
                self._counts["dropped"] += 1
                return
            line = f"{state}\t{raw_position}\t{raw_duration}\t{_number(previous)}"
            expected = (_STATES[state], _number(position), _number(duration), str(int(moves)))
            if decision is not None:
                context, outcome = self._context(decision, previous, state, raw_position, raw_duration)
                if startup_ms is not None:
                    if type(startup_ms) is not int or startup_ms < 0:
                        raise ValueError("invalid start age")
                    context += f"|{min(startup_ms, 3000)}"
                line += "\t" + context
                expected += (outcome,)
            self._pending.append((line + "\n", expected))
            self._condition.notify()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending)
                self._condition.wait_for(lambda: self._closed or len(self._pending) >= _LIMIT,
                                         timeout=4)
                if not self._pending:
                    return
                batch = list(self._pending)
                self._pending.clear()
            try:
                differences = _compare(batch)
            except Exception:
                # A missing, hung or incompatible helper disables this observer.
                with self._condition:
                    self._counts["failures"] += 1
                    self._counts["dropped"] += len(batch) + len(self._pending)
                    self._pending.clear()
                    self._closed = True
                return
            with self._condition:
                for (_, expected), (fields, actual) in zip(batch, differences):
                    if actual is not None:
                        pair = f"{expected[-1]} -> {actual}"
                        self._pairs[pair] = self._pairs.get(pair, 0) + 1
                        self._counts["decisions"] += 1
                        self._counts["decision_mismatches"] += expected[-1] != actual
                    self._counts["compared"] += 1
                    self._counts["mismatches"] += bool(fields)
                    for key in fields:
                        self._counts[key] += 1

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._thread.join(2.5)
        with self._condition:
            return {**self._counts, "python_to_rust": dict(self._pairs),
                    "complete": not self._thread.is_alive()}
