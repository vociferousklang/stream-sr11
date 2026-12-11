"""Technical details of songs, learned while they play and kept on this Mac.

The SR11's lists hold only titles, artists, albums and genres.  Its ordinary
status message also describes the song that is playing: length, sample rate, bit
depth, bitrate, channels and whether it is DSD.  Stream SR11 already receives
that message; this module only remembers it.  Nothing here sends anything to the
SR11 or changes the catalogue.

Details are saved by name, because catalogue ids change when the library is
scanned again.  The SR11's own song id is kept as well, to tell apart songs
that share the same title, artist and album.  The values are what the SR11
reports, not a measurement.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Callable, Mapping, Optional

from .library_store import LibraryNotFoundError
from .user_library import entry_key, fold_name


SCHEMA_VERSION = 1

# saved name -> (SR11 status field, largest believable value)
_NUMBERS = {
    "duration_ms": ("song_duration_time", 7 * 24 * 3600 * 1000),
    "sample_rate_hz": ("song_sample_rate", 100_000_000),
    "bit_depth": ("song_encoding_rate", 64),
    "bit_rate_kbps": ("song_bit_rate", 1_000_000),
    "channel_count": ("song_channel", 64),
}
_FLAGS = {"is_dsd": "is_dsd", "is_sacd": "is_sacd"}
FIELDS = tuple(_NUMBERS) + tuple(_FLAGS)
# Status text may be cut short; only a long beginning identifies a title.
_MIN_CUT_TITLE = 16


class SongDetailsError(RuntimeError):
    """Saved song details could not be read or written."""


def details_from_status(song: Mapping) -> dict:
    """The believable technical fields of one SR11 status song object."""
    details = {}
    for name, (field, largest) in _NUMBERS.items():
        value = song.get(field)
        if type(value) is int and 0 < value <= largest:
            details[name] = value
    for name, field in _FLAGS.items():
        value = song.get(field)
        if type(value) is bool:
            details[name] = value
    return details


def _same_title(catalogue: str, reported: Optional[str]) -> bool:
    wanted, seen = fold_name(catalogue), fold_name(reported).rstrip("�")
    if not seen:
        return False
    return wanted == seen or (
        len(seen) >= _MIN_CUT_TITLE and wanted.startswith(seen)
    )


class SongDetailsStore:
    """Small SQLite store with a copy in memory for quick lists."""

    def __init__(self, path, *, clock: Optional[Callable[[], str]] = None):
        self.path = Path(path).expanduser()
        self._clock = clock or (
            lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        self._lock = threading.RLock()
        self._connection: Optional[sqlite3.Connection] = None
        # name key -> {SR11 song id: details}, oldest first
        self._known = {}

    def open(self) -> "SongDetailsStore":
        with self._lock:
            if self._connection is not None:
                return self
            connection = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(
                    str(self.path), isolation_level=None,
                    check_same_thread=False,
                )
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise SongDetailsError(
                        "song details were saved by a newer Stream SR11 version"
                    )
                connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(
                    f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS song_details (
                        name_key TEXT NOT NULL,
                        device_track_id INTEGER NOT NULL,
                        duration_ms INTEGER,
                        sample_rate_hz INTEGER,
                        bit_depth INTEGER,
                        bit_rate_kbps INTEGER,
                        channel_count INTEGER,
                        is_dsd INTEGER,
                        is_sacd INTEGER,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(name_key, device_track_id)
                    );
                    PRAGMA user_version = {SCHEMA_VERSION};
                    COMMIT;
                    """
                )
                rows = connection.execute(
                    f"SELECT name_key, device_track_id, {', '.join(FIELDS)} "
                    "FROM song_details ORDER BY updated_at, rowid"
                ).fetchall()
                for key, device_id, *values in rows:
                    details = {
                        name: bool(value) if name in _FLAGS else value
                        for name, value in zip(FIELDS, values)
                        if value is not None
                    }
                    self._known.setdefault(
                        tuple(json.loads(key)), {},
                    )[device_id] = details
            except (OSError, ValueError, sqlite3.Error) as exc:
                if connection is not None:
                    connection.close()
                self._known = {}
                raise SongDetailsError(
                    f"song details are unavailable: {exc}"
                ) from exc
            except SongDetailsError:
                connection.close()
                raise
            self._connection = connection
            return self

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def count(self) -> int:
        with self._lock:
            return sum(len(copies) for copies in self._known.values())

    def save(self, key: tuple, device_track_id: int, details: Mapping) -> bool:
        """Remember details; ``True`` when something new was saved."""
        details = {name: details[name] for name in FIELDS if name in details}
        if not details:
            return False
        with self._lock:
            before = self._known.get(key, {}).get(device_track_id, {})
            merged = {**before, **details}
            if merged == before:
                return False
            if self._connection is None:
                raise SongDetailsError("song details are closed")
            try:
                self._connection.execute(
                    "INSERT OR REPLACE INTO song_details("
                    f"name_key, device_track_id, {', '.join(FIELDS)}, "
                    f"updated_at) VALUES ({', '.join('?' * (len(FIELDS) + 3))})",
                    (json.dumps(key, ensure_ascii=False), device_track_id,
                     *(merged.get(name) for name in FIELDS), self._clock()),
                )
            except sqlite3.Error as exc:
                raise SongDetailsError(
                    f"song details could not be saved: {exc}"
                ) from exc
            copies = self._known.setdefault(key, {})
            copies.pop(device_track_id, None)  # newest goes last
            copies[device_track_id] = merged
            return True

    def has(self, key: tuple) -> bool:
        with self._lock:
            return key in self._known

    def lookup(self, key: tuple, device_track_id: int, *,
               only_copy: bool) -> dict:
        """Details for one catalogue song, or ``{}``.

        After a new scan the SR11's ids may differ.  The name alone is then
        enough, but only when no other song in the library has the same name.
        """
        with self._lock:
            copies = self._known.get(key)
            if not copies:
                return {}
            if device_track_id in copies:
                return dict(copies[device_track_id])
            if only_copy:
                return dict(list(copies.values())[-1])
            return {}


class SongDetailsRecorder:
    """Saves the details of each song seen playing. Reads local state only."""

    def __init__(self, *, controller, library, store: SongDetailsStore,
                 poll_interval: float = 0.5):
        self.controller = controller
        self.library = library
        self.store = store
        self.poll_interval = max(0.2, float(poll_interval))
        self.last_error: Optional[str] = None
        self._last = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="streamsr11-song-details", daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def close(self) -> None:
        self.stop()
        self.store.close()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self.observe(self.controller.now_playing())
                self.last_error = None
            except Exception as exc:  # details must never disturb playback
                self.last_error = f"{type(exc).__name__}: {exc}"

    def observe(self, now) -> bool:
        """Take one look at the player; ``True`` when details were saved."""
        if (not now.connected or now.track_id is None or not now.details
                or now.track_provenance != "observed"):
            return False
        seen = (
            self.library.current_generation_id(), now.track_id, now.title,
            tuple(sorted(now.details.items())),
        )
        if seen == self._last:
            return False
        try:
            track = self.library.track_by_device_id(now.track_id)
        except LibraryNotFoundError:
            track = None  # not in the saved library
        saved = False
        # An out-of-date library can hold another song under this id.
        if track is not None and _same_title(track["title"], now.title):
            key = entry_key(
                "track", track["title"], track["artist"], track["album"],
            )
            saved = self.store.save(key, now.track_id, now.details)
        self._last = seen
        return saved
