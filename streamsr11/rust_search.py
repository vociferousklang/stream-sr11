"""Optional local ranker. The library lock serializes requests and generation changes."""
from pathlib import Path
import re
import socket
import struct
import subprocess
import time

from .library_search import FoldedText

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT.parent.parent / "MacOS" / "sr11-search"
DEVELOPMENT = ROOT / "rust/search/target/release/sr11-search"
GROUPS = ("albums", "artists", "genres", "tracks")
_U32 = struct.Struct(">I")


def fallback_reason(exc, stderr=""):
    """Only log protocol diagnostics. Free-form errors can echo user input."""
    reason = type(exc).__name__
    if isinstance(exc, OSError) and exc.errno is not None:
        reason += f" (errno {exc.errno})"
    elif str(exc) in {
        "search message too large", "search field too large", "search index too large",
        "search version mismatch", "search helper closed", "invalid search total",
        "invalid search positions",
    }:
        reason += ": " + str(exc)
    stderr = stderr or getattr(exc, "helper_stderr", "")
    if stderr:
        # Rust main returns io::Result. Keep the error kind, never its payload.
        match = re.match(
            r"Error: (?:Kind\(|(?:Custom|Os) \{ (?:code: -?[0-9]+, )?kind: )"
            r"(InvalidData|InvalidInput|UnexpectedEof|BrokenPipe|ConnectionReset|"
            r"ConnectionAborted|WriteZero|Interrupted|TimedOut|OutOfMemory|Other)\b",
            stderr,
        )
        reason += "; search helper said: " + (match[1] if match else "[unrecognised error]")
    return reason


def bundled():
    return ROOT.parent.name == "Resources" and BUNDLED.is_file()


class _Message:
    def __init__(self, limit):
        self.data = bytearray()
        self.limit = limit

    def number(self, n):
        self.data.extend(_U32.pack(n))
        if len(self.data) > self.limit:
            raise ValueError("search message too large")

    def string(self, text):
        raw = text.encode("utf-8")
        self.number(len(raw))
        if len(raw) > 1 << 20 or len(self.data) + len(raw) > self.limit:
            raise ValueError("search field too large")
        self.data.extend(raw)


_VERSION = 2
_MAX_DIAGNOSTIC = 1000
_MAX_INDEX = 64 << 20
_MAX_ROWS = 500_000
_TRACK = struct.Struct(">5I")


def serialize(albums, artists, genres, display, rows):
    """Send exact text references and row relations, retaining only page lookups."""
    # Zero is a missing optional field. Keep exact spellings distinct even when
    # two names fold identically, especially when checking album credits.
    names = {"": 0}

    def ref(value):
        return names.setdefault(value or "", len(names))

    records = _Message(_MAX_INDEX)
    positions = {}
    records.number(len(albums))
    for i, album in enumerate(albums, 1):
        positions[album.id] = i
        records.number(ref(album.name))
        records.number(ref(display.get(album.id, {}).get("artist")))
    for items in (artists, genres):
        records.number(len(items))
        for item in items:
            records.number(ref(item.name))

    ids = []
    count_at = len(records.data)
    records.number(0)
    for track_id, album_id, title, artist, album_artist, album in rows:
        ids.append(track_id)
        records.data.extend(_TRACK.pack(
            ref(title), ref(artist), ref(album_artist), ref(album), positions.get(album_id, 0),
        ))
        if len(ids) > _MAX_ROWS or len(names) > _MAX_ROWS or len(records.data) > _MAX_INDEX:
            raise ValueError("search index too large")
    _U32.pack_into(records.data, count_at, len(ids))

    msg = _Message(_MAX_INDEX - len(records.data))
    msg.number(_VERSION)
    msg.number(len(names))
    for value in names:
        if value.isascii():
            msg.number(0)
            msg.string(value)
        else:
            # Preserve the running Python version's Unicode and casefold tables.
            msg.number(1)
            field = FoldedText.of(value)
            msg.string(field.literal)
            msg.string(field.phrase)
            msg.string(field.compact)
            msg.number(len(field.joined))
            for part in field.joined:
                msg.string(part)
    return (msg.data, records.data), dict(albums=albums, artists=artists, genres=genres, tracks=ids)


class Ranker:
    """One private socket pair, no listening endpoint or shared temporary files."""

    def __init__(self, albums, artists, genres, display, rows):
        buffers, self.entries = serialize(albums, artists, genres, display, rows)
        self.process = None
        self.diagnostic = ""
        self.sock, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [str(BUNDLED if bundled() else DEVELOPMENT)],
                    # The helper writes to stderr only when it stops, so the
                    # pipe cannot fill while it runs. close() reads it.
                    stdin=child, stdout=child, stderr=subprocess.PIPE, env={},
                )
            self.sock.settimeout(3.0)
            for data in buffers:
                self.sock.sendall(data)
            if self._read(4, time.monotonic() + 3.0) != _U32.pack(_VERSION):
                raise ValueError("search version mismatch")
        except BaseException as exc:
            if self.close():
                exc.helper_stderr = self.diagnostic
            raise

    def _read(self, size, deadline):
        data = bytearray()
        while len(data) < size:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.sock.settimeout(left)
            part = self.sock.recv(size - len(data))
            if not part:
                raise ConnectionError("search helper closed")
            data.extend(part)
        return data

    def search(self, parsed, scope, offset, limit):
        msg = _Message(1 << 20)
        msg.data.append(0 if scope == "all" else GROUPS.index(scope) + 1)
        msg.number(min(offset, 0xffffffff))
        msg.number(limit)
        msg.string(parsed._literal)
        msg.number(len(parsed._tokens))
        for token in parsed._tokens:
            msg.string(token.phrase)
        self.sock.settimeout(1.0)
        self.sock.sendall(msg.data)
        deadline = time.monotonic() + 1.0
        results = {}
        for name in GROUPS:
            if scope not in ("all", name):
                results[name] = (0, [])
                continue
            entries = self.entries[name]
            total, = _U32.unpack(self._read(4, deadline))
            if total > len(entries):
                raise ValueError("invalid search total")
            size = min(limit, max(0, total - offset))
            page = self._read(4 * size, deadline)
            positions = [i for i, in _U32.iter_unpack(page)]
            if len(set(positions)) != size or any(i >= len(entries) for i in positions):
                raise ValueError("invalid search positions")
            results[name] = (total, [entries[i] for i in positions])
        return results

    def close(self):
        """Stop the helper. Return what it wrote to stderr, as one short line."""
        self.sock.close()
        process, self.process = self.process, None
        if process is not None:
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            # The helper has exited, so this read ends at once.
            with process.stderr:
                raw = process.stderr.read(4 * _MAX_DIAGNOSTIC)
            text = " ".join(raw.decode("utf-8", "replace").split())
            if text:
                self.diagnostic = text[:_MAX_DIAGNOSTIC]
        return self.diagnostic
