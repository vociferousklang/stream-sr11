"""Shared playback queue with local persistence and guarded advancement.

The queue is a controller-side concept.  It never changes the SR11 audio path,
never opens its own device session and never retries a potentially transmitted
selection command.  Album playback uses the verified album context so the SR11
can advance naturally; custom queues use the existing All Songs selection path
and are advanced only when the device reports a track change.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import functools
import json
import random
import sqlite3
import threading
import time
from typing import Callable, Iterable, Optional
import uuid

from .library import BrowseContext
from .service import SelectionRequest


class QueueError(RuntimeError):
    """Base error for queue operations."""


class QueueUnavailable(QueueError):
    """The live service is not connected or the queue is unavailable."""


class QueueStaleError(QueueError):
    """A queue entry no longer matches the current catalogue generation."""


class QueueUncertain(QueueError):
    """A previous queue selection outcome is uncertain."""


class QueueShutdownIncomplete(QueueError):
    """The queue could not confirm that no command is still in flight."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class QueueEntry:
    entry_id: str
    device_track_id: int
    title: str
    artist: str
    album: Optional[str] = None
    album_id: Optional[int] = None
    duration_ms: Optional[int] = None
    track_number: Optional[int] = None
    disc_number: Optional[int] = None
    all_songs_position: int = 0
    all_songs_total: int = 0
    album_context_name: Optional[str] = None
    album_context_position: Optional[int] = None
    album_context_total: Optional[int] = None
    generation_id: Optional[int] = None
    profile_key: Optional[str] = None
    stale: bool = False

    def as_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "device_track_id": self.device_track_id,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "album_id": self.album_id,
            "duration_ms": self.duration_ms,
            "track_number": self.track_number,
            "disc_number": self.disc_number,
            "all_songs_position": self.all_songs_position,
            "all_songs_total": self.all_songs_total,
            "album_context_name": self.album_context_name,
            "album_context_position": self.album_context_position,
            "album_context_total": self.album_context_total,
            "generation_id": self.generation_id,
            "profile_key": self.profile_key,
            "stale": self.stale,
        }

    @classmethod
    def from_dict(cls, value: dict) -> "QueueEntry":
        return cls(
            entry_id=str(value["entry_id"]),
            device_track_id=int(value["device_track_id"]),
            title=str(value.get("title") or ""),
            artist=str(value.get("artist") or ""),
            album=value.get("album"),
            album_id=value.get("album_id"),
            duration_ms=value.get("duration_ms"),
            track_number=value.get("track_number"),
            disc_number=value.get("disc_number"),
            all_songs_position=int(value.get("all_songs_position") or 0),
            all_songs_total=int(value.get("all_songs_total") or 0),
            album_context_name=value.get("album_context_name"),
            album_context_position=value.get("album_context_position"),
            album_context_total=value.get("album_context_total"),
            generation_id=value.get("generation_id"),
            profile_key=value.get("profile_key"),
            stale=bool(value.get("stale")),
        )


# Reasons the queue can detach (``QueueState.detach_reason``). Every detach
# also clears ``active``: the queue never keeps ownership once detached.
DETACH_DEVICE_MOVED = "device_moved"        # SR11 changed track on its own
DETACH_OWNER_SELECTION = "owner_selection"  # owner picked something else / paused
DETACH_REMOVED_CURRENT = "removed_current"  # owner removed the playing entry
DETACH_REASONS = (
    DETACH_DEVICE_MOVED, DETACH_OWNER_SELECTION, DETACH_REMOVED_CURRENT,
)


@dataclass
class QueueState:
    entries: list[QueueEntry] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    unshuffled_order: list[str] = field(default_factory=list)
    current_entry_id: Optional[str] = None
    requested_entry_id: Optional[str] = None
    active: bool = False
    shuffle: bool = False
    repeat: str = "off"  # off | one | all
    mode: str = "managed"  # album_native | managed
    base_mode: str = "managed"  # mode restored when shuffle is disabled
    generation_id: Optional[int] = None
    profile_key: Optional[str] = None
    completed: bool = False
    detached: bool = False
    # Why the queue detached, so the app can tell an unexpected track change
    # on the SR11 apart from the owner's own choice. Only meaningful while
    # ``detached`` is true. One of DETACH_REASONS.
    detach_reason: Optional[str] = None
    uncertain: bool = False
    message: Optional[str] = None
    last_device_track_id: Optional[int] = None
    last_device_state: Optional[int] = None
    last_device_progress_ms: Optional[int] = None
    last_device_duration_ms: Optional[int] = None
    last_request_id: Optional[str] = None
    last_outcome: Optional[str] = None
    last_requested_entry_id: Optional[str] = None
    pending_entry_id: Optional[str] = None
    pending_since: Optional[float] = None
    finish_watch_since: Optional[float] = None
    revision: int = 0
    updated_at: str = ""

    def entry(self, entry_id: Optional[str]) -> Optional[QueueEntry]:
        if entry_id is None:
            return None
        for item in self.entries:
            if item.entry_id == entry_id:
                return item
        return None

    @property
    def current(self) -> Optional[QueueEntry]:
        return self.entry(self.current_entry_id)

    @property
    def requested(self) -> Optional[QueueEntry]:
        return self.entry(self.requested_entry_id)

    def anchor_entry_id(self) -> Optional[str]:
        return self.current_entry_id or self.requested_entry_id

    def anchor_index(self) -> Optional[int]:
        anchor = self.anchor_entry_id()
        if anchor is None:
            return None
        try:
            return self.order.index(anchor)
        except ValueError:
            return None

    def ordered_entries(self) -> list[QueueEntry]:
        by_id = {item.entry_id: item for item in self.entries}
        result = [by_id[entry_id] for entry_id in self.order if entry_id in by_id]
        # Defensive: include entries that are not in the order list.
        for item in self.entries:
            if item not in result:
                result.append(item)
        return result

    def current_index(self) -> Optional[int]:
        if self.current_entry_id is None:
            return None
        try:
            return self.order.index(self.current_entry_id)
        except ValueError:
            return None

    def next_entry(self) -> Optional[QueueEntry]:
        index = self.anchor_index()
        if index is None:
            return self.ordered_entries()[0] if self.entries else None
        if index + 1 < len(self.order):
            return self.entry(self.order[index + 1])
        return None

    def previous_entry(self) -> Optional[QueueEntry]:
        index = self.anchor_index()
        if index is None:
            return None
        if index > 0:
            return self.entry(self.order[index - 1])
        return None

    def upcoming(self) -> list[QueueEntry]:
        index = self.anchor_index()
        if index is None:
            return self.ordered_entries()
        return [
            self.entry(entry_id)
            for entry_id in self.order[index + 1:]
            if self.entry(entry_id) is not None
        ]

    def as_dict(self) -> dict:
        entries = self.ordered_entries()
        current = self.current
        return {
            "entries": [item.as_dict() for item in entries],
            "order": list(self.order),
            "current_entry_id": self.current_entry_id,
            "current": current.as_dict() if current else None,
            "requested_entry_id": self.requested_entry_id,
            "requested": (
                self.requested.as_dict() if self.requested else None
            ),
            "active": self.active,
            "upcoming": [item.as_dict() for item in self.upcoming()],
            "shuffle": self.shuffle,
            "repeat": self.repeat,
            "mode": self.mode,
            "base_mode": self.base_mode,
            "generation_id": self.generation_id,
            "profile_key": self.profile_key,
            "completed": self.completed,
            "detached": self.detached,
            "detach_reason": self.detach_reason if self.detached else None,
            "uncertain": self.uncertain,
            "message": self.message,
            "last_device_track_id": self.last_device_track_id,
            "last_device_state": self.last_device_state,
            "last_request_id": self.last_request_id,
            "last_outcome": self.last_outcome,
            "revision": self.revision,
            "stale_entries": sum(1 for item in self.entries if item.stale),
            "updated_at": self.updated_at,
        }

    def to_payload(self) -> str:
        return json.dumps({
            "entries": [item.as_dict() for item in self.entries],
            "order": self.order,
            "unshuffled_order": self.unshuffled_order,
            "current_entry_id": self.current_entry_id,
            "requested_entry_id": self.requested_entry_id,
            "active": self.active,
            "shuffle": self.shuffle,
            "repeat": self.repeat,
            "mode": self.mode,
            "base_mode": self.base_mode,
            "generation_id": self.generation_id,
            "profile_key": self.profile_key,
            "completed": self.completed,
            "detached": self.detached,
            "detach_reason": self.detach_reason if self.detached else None,
            "uncertain": self.uncertain,
            "message": self.message,
            "last_device_track_id": self.last_device_track_id,
            "last_device_state": self.last_device_state,
            "last_device_progress_ms": self.last_device_progress_ms,
            "last_device_duration_ms": self.last_device_duration_ms,
            "last_request_id": self.last_request_id,
            "last_outcome": self.last_outcome,
            "last_requested_entry_id": self.last_requested_entry_id,
            "revision": self.revision,
        }, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_payload(cls, payload: str, *, updated_at: str = "") -> "QueueState":
        value = json.loads(payload)
        entries = [
            QueueEntry.from_dict(item) for item in value.get("entries") or []
        ]
        order = [str(item) for item in value.get("order") or []]
        unshuffled = [
            str(item) for item in value.get("unshuffled_order") or order
        ]
        state = cls(
            entries=entries,
            order=order,
            unshuffled_order=unshuffled,
            current_entry_id=value.get("current_entry_id"),
            requested_entry_id=None,
            active=False,
            shuffle=bool(value.get("shuffle")),
            repeat=str(value.get("repeat") or "off"),
            mode=str(value.get("mode") or "managed"),
            base_mode=str(
                value.get("base_mode") or value.get("mode") or "managed"
            ),
            generation_id=value.get("generation_id"),
            profile_key=value.get("profile_key"),
            completed=bool(value.get("completed")),
            detached=bool(value.get("detached")),
            detach_reason=(
                value.get("detach_reason")
                if value.get("detach_reason") in DETACH_REASONS else None
            ),
            uncertain=bool(value.get("uncertain")),
            message=value.get("message"),
            last_device_track_id=value.get("last_device_track_id"),
            last_device_state=value.get("last_device_state"),
            last_device_progress_ms=value.get("last_device_progress_ms"),
            last_device_duration_ms=value.get("last_device_duration_ms"),
            last_request_id=value.get("last_request_id"),
            last_outcome=value.get("last_outcome"),
            last_requested_entry_id=value.get("last_requested_entry_id"),
            revision=int(value.get("revision") or 0),
            updated_at=updated_at,
        )
        if not state.order:
            state.order = [item.entry_id for item in entries]
        if not state.unshuffled_order:
            state.unshuffled_order = list(state.order)
        return state


class QueueStore:
    """Small SQLite store for one persisted queue."""

    def __init__(self, path, *, clock: Callable[[], str] = _now_iso):
        self.path = str(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._connection: Optional[sqlite3.Connection] = None

    def open(self) -> "QueueStore":
        with self._lock:
            if self._connection is not None:
                return self
            from pathlib import Path
            Path(self.path).expanduser().parent.mkdir(
                parents=True, exist_ok=True,
            )
            self._connection = sqlite3.connect(
                self.path, isolation_level=None, check_same_thread=False,
            )
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = FULL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS queue_state (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            return self

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def load(self) -> Optional[QueueState]:
        with self._lock:
            if self._connection is None:
                self.open()
            row = self._connection.execute(
                "SELECT payload, updated_at FROM queue_state WHERE id = 1",
            ).fetchone()
            if row is None:
                return None
            try:
                return QueueState.from_payload(
                    row["payload"], updated_at=row["updated_at"],
                )
            except (ValueError, KeyError, TypeError):
                return None

    def save(self, state: QueueState) -> None:
        with self._lock:
            if self._connection is None:
                self.open()
            updated_at = self._clock()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    INSERT INTO queue_state(id, payload, updated_at)
                    VALUES (1, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        payload = excluded.payload,
                        updated_at = excluded.updated_at
                    """,
                    (state.to_payload(), updated_at),
                )
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            else:
                self._connection.execute("COMMIT")
            state.updated_at = updated_at

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _serialized(method):
    """Serialize queue ownership/membership mutations with dispatch."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._command_lock:
            return method(self, *args, **kwargs)
    return wrapper


class PlaybackQueue:
    """Queue management and guarded automatic advancement."""

    def __init__(self, *, library, controller, store: QueueStore,
                 clock: Callable[[], str] = _now_iso,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 shuffle_fn: Optional[Callable[[list], None]] = None,
                 poll_interval: float = 1.0,
                 selection_timeout: float = 30.0):
        self.library = library
        self.controller = controller
        self.store = store
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._shuffle = shuffle_fn or random.shuffle
        self.poll_interval = max(0.2, float(poll_interval))
        self.selection_timeout = max(5.0, float(selection_timeout))
        self._lock = threading.RLock()
        self._command_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._was_connected = False
        self._shutdown_complete = False
        self._shutdown_error: Optional[str] = None
        self._pending_since: Optional[float] = None
        self._state = store.load() or QueueState(updated_at=clock())
        if not self._state.order:
            self._state.order = [
                item.entry_id for item in self._state.entries
            ]
        if not self._state.unshuffled_order:
            self._state.unshuffled_order = list(self._state.order)

    # --- lifecycle -----------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._monitor, name="streamsr11-queue", daemon=True,
            )
            self._thread.start()

    def stop(self, *, timeout: float = 30.0) -> bool:
        """Stop the monitor and confirm no dispatch is still in flight.

        Returns ``False`` if a command holds the dispatch lock beyond the
        timeout. In that case shutdown has not completed; the caller must not
        close the store or report a clean shutdown.
        """
        if self._shutdown_complete:
            return True
        self._stop.set()
        self._before_shutdown_wait()
        acquired = self._command_lock.acquire(timeout=timeout)
        if not acquired:
            self._shutdown_complete = False
            self._shutdown_error = "a queue command is still in flight"
            with self._lock:
                self._state.message = (
                    "queue shutdown incomplete: a command is still in flight"
                )
                self._save()
            return False
        try:
            with self._lock:
                self._state.pending_entry_id = None
                self._pending_since = None
                self._state.requested_entry_id = None
                self._state.active = False
                self._touch()
                self._state.message = "queue shutdown"
                self._save()
            self._shutdown_complete = True
            self._shutdown_error = None
        finally:
            self._command_lock.release()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                self._shutdown_complete = False
                self._shutdown_error = "queue monitor did not stop"
                return False
        return True

    def close(self, *, timeout: float = 30.0) -> None:
        if not self.stop(timeout=timeout):
            raise QueueShutdownIncomplete(
                self._shutdown_error or "queue shutdown did not complete"
            )
        self.store.close()

    # --- snapshots -----------------------------------------------------

    def snapshot(self) -> dict:
        self._sync_uncertainty()
        self._reconcile_uncertainty()
        with self._lock:
            self._refresh_staleness()
            return self._state.as_dict()

    def _save(self) -> None:
        self._state.updated_at = self._clock()
        self.store.save(self._state)

    def _touch(self) -> None:
        self._state.revision += 1

    # --- entry construction -------------------------------------------

    def _generation(self) -> tuple[Optional[int], Optional[str]]:
        stats = self.library.stats()
        return stats.get("generation_id"), stats.get("profile_key")

    def _preview(self, device_track_id: int) -> dict:
        try:
            preview = self.library.selection_preview(device_track_id)
        except Exception as exc:
            raise QueueError(
                f"track {device_track_id} is not selectable: {exc}"
            ) from exc
        if not preview.get("verified"):
            raise QueueStaleError(
                f"track {device_track_id} has no verified All Songs mapping"
            )
        return preview

    def _entry_from_track(self, track: dict, *,
                          album_context_name: Optional[str] = None,
                          album_context_position: Optional[int] = None,
                          album_context_total: Optional[int] = None
                          ) -> QueueEntry:
        device_track_id = int(track["device_track_id"])
        preview = self._preview(device_track_id)
        generation, profile = self._generation()
        return QueueEntry(
            entry_id=uuid.uuid4().hex,
            device_track_id=device_track_id,
            title=str(track.get("title") or preview["title"]),
            artist=str(track.get("artist") or ""),
            album=track.get("album"),
            album_id=track.get("album_id"),
            duration_ms=track.get("duration_ms"),
            track_number=track.get("track_number"),
            disc_number=track.get("disc_number"),
            all_songs_position=int(preview["all_songs_position"]),
            all_songs_total=int(preview["all_songs_total"]),
            album_context_name=album_context_name,
            album_context_position=album_context_position,
            album_context_total=album_context_total,
            generation_id=preview.get("generation_id") or generation,
            profile_key=preview.get("device_profile_key") or profile,
        )

    def _album_entries(self, album_id: int
                       ) -> tuple[list[QueueEntry], dict, bool]:
        detail = self.library.album(album_id)
        album = detail["album"]
        display_tracks = detail["tracks"]
        try:
            context_tracks, ambiguous = self.library.album_context_tracks(
                str(album["name"]),
            )
        except Exception:
            context_tracks, ambiguous = [], True
        context_ids = [
            int(track["device_track_id"]) for track in context_tracks
        ]
        display_ids = {
            int(track["device_track_id"]) for track in display_tracks
        }
        native = bool(
            context_tracks
            and not ambiguous
            and len(context_ids) == len(set(context_ids))
            and set(context_ids) == display_ids
            # The validated album-context request encoding is ASCII-only.
            # Do not relax that protocol restriction without evidence; use
            # the All Songs position path for other names.
            and str(album["name"]).isascii()
        )
        tracks = context_tracks if native else display_tracks
        entries = []
        for index, track in enumerate(tracks):
            entries.append(self._entry_from_track(
                track,
                album_context_name=(
                    str(album["name"]) if native else None
                ),
                album_context_position=index if native else None,
                album_context_total=len(tracks) if native else None,
            ))
        return entries, detail, native

    def _track_entry(self, device_track_id: int) -> QueueEntry:
        track = self.library.track_by_device_id(device_track_id)
        return self._entry_from_track(track)

    def entry_for_track(self, device_track_id: int) -> QueueEntry:
        """Build one validated queue entry for a device track ID."""
        return self._track_entry(device_track_id)

    def _refresh_staleness(self) -> None:
        generation, profile = self._generation()
        self._state.generation_id = generation
        self._state.profile_key = profile
        for entry in self._state.entries:
            stale = (
                entry.generation_id is not None
                and generation is not None
                and entry.generation_id != generation
            )
            if not stale and entry.profile_key and profile:
                stale = entry.profile_key != profile
            entry.stale = bool(stale)

    # --- validation / ownership ---------------------------------------

    def _validate_expected(self, generation_id=None, profile_key=None):
        current_generation, current_profile = self._generation()
        if (
            generation_id is not None
            and current_generation is not None
            and generation_id != current_generation
        ):
            raise QueueStaleError(
                "the catalogue generation changed; refresh the library and "
                "reselect the original item"
            )
        if (
            profile_key is not None
            and current_profile is not None
            and profile_key != current_profile
        ):
            raise QueueStaleError(
                "the device profile changed; refresh the library and "
                "reselect the original item"
            )

    def _ensure_not_uncertain(self):
        if self._state.uncertain:
            raise QueueUncertain(
                "a previous queue command outcome is uncertain; inspect the "
                "device and reconcile before continuing"
            )

    @_serialized
    def detach_external(self, message: str = "queue paused for external playback") -> dict:
        """Disarm queue ownership for an explicit non-queue selection."""
        with self._lock:
            self._state.active = False
            self._state.detached = True
            self._state.detach_reason = DETACH_OWNER_SELECTION
            self._state.requested_entry_id = None
            self._state.message = message
            self._touch()
            self._save()
            return self._state.as_dict()

    # --- queue mutation ------------------------------------------------

    @_serialized
    def replace(self, entries: Iterable[QueueEntry], *,
                expected_generation_id=None, expected_profile_key=None) -> dict:
        self._validate_expected(
            expected_generation_id, expected_profile_key,
        )
        with self._lock:
            items = list(entries)
            self._state.entries = items
            self._state.order = [item.entry_id for item in items]
            self._state.unshuffled_order = list(self._state.order)
            self._state.current_entry_id = None
            self._state.requested_entry_id = None
            self._state.active = False
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._state.completed = False
            self._state.detached = False
            self._state.message = "queue replaced"
            self._touch()
            self._save()
            return self._state.as_dict()

    def clear(self) -> dict:
        return self.replace([])

    @_serialized
    def add_album(self, album_id: int, position: Optional[int] = None, *,
                  expected_generation_id=None, expected_profile_key=None) -> dict:
        self._validate_expected(
            expected_generation_id, expected_profile_key,
        )
        entries, detail, _native = self._album_entries(album_id)
        with self._lock:
            self._insert_entries(entries, position)
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._state.message = (
                f"added {len(entries)} tracks from {detail['album']['name']}"
            )
            self._touch()
            self._save()
            return self._state.as_dict()

    @_serialized
    def add_track(self, device_track_id: int,
                  position: Optional[int] = None, *,
                  expected_generation_id=None, expected_profile_key=None,
                  expected_title=None) -> dict:
        self._validate_expected(
            expected_generation_id, expected_profile_key,
        )
        entry = self._track_entry(device_track_id)
        if expected_title is not None and entry.title != expected_title:
            raise QueueStaleError(
                "the selected track no longer matches the catalogue; refresh "
                "the library and reselect"
            )
        with self._lock:
            self._insert_entries([entry], position)
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._state.message = f"added {entry.title}"
            self._touch()
            self._save()
            return self._state.as_dict()

    def _insert_entries(self, entries: list[QueueEntry],
                        position: Optional[int]) -> None:
        if not entries:
            return
        if position is None:
            index = len(self._state.order)
        else:
            index = max(0, min(int(position), len(self._state.order)))
        self._state.entries.extend(entries)
        ids = [item.entry_id for item in entries]
        self._state.order[index:index] = ids
        if self._state.shuffle:
            self._state.unshuffled_order.extend(ids)
        else:
            self._state.unshuffled_order[index:index] = ids
        if self._state.current_entry_id is None:
            # Adding to an empty queue does not start playback.
            self._state.completed = False

    @_serialized
    def remove(self, entry_id: str) -> dict:
        with self._lock:
            entry = self._state.entry(entry_id)
            if entry is None:
                raise QueueError("queue entry not found")
            was_current = self._state.current_entry_id == entry_id
            removed_index = self._state.current_index()
            self._state.entries = [
                item for item in self._state.entries
                if item.entry_id != entry_id
            ]
            self._state.order = [
                item for item in self._state.order if item != entry_id
            ]
            self._state.unshuffled_order = [
                item for item in self._state.unshuffled_order
                if item != entry_id
            ]
            if was_current:
                self._state.current_entry_id = None
                self._state.requested_entry_id = None
                self._state.active = False
                self._state.detached = True
                self._state.detach_reason = DETACH_REMOVED_CURRENT
                self._state.message = (
                    "removed the currently playing entry; queue paused"
                )
            else:
                self._state.message = f"removed {entry.title}"
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._touch()
            self._save()
            return self._state.as_dict()

    @_serialized
    def reorder(self, entry_id: str, new_index: int) -> dict:
        with self._lock:
            if entry_id not in self._state.order:
                raise QueueError("queue entry not found")
            new_index = max(0, min(int(new_index), len(self._state.order) - 1))
            self._state.order.remove(entry_id)
            self._state.order.insert(new_index, entry_id)
            if entry_id in self._state.unshuffled_order:
                self._state.unshuffled_order.remove(entry_id)
                self._state.unshuffled_order.insert(
                    min(new_index, len(self._state.unshuffled_order)),
                    entry_id,
                )
            if not self._state.shuffle:
                self._state.unshuffled_order = list(self._state.order)
            self._state.message = "queue reordered"
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._touch()
            self._save()
            return self._state.as_dict()

    @_serialized
    def clear_upcoming(self) -> dict:
        with self._lock:
            index = self._state.current_index()
            if index is None:
                self._state.order = []
                self._state.entries = []
            else:
                keep = self._state.order[:index + 1]
                self._state.order = keep
                keep_set = set(keep)
                self._state.entries = [
                    item for item in self._state.entries
                    if item.entry_id in keep_set
                ]
            self._state.unshuffled_order = list(self._state.order)
            self._state.requested_entry_id = None
            if not self._state.entries:
                self._state.active = False
            self._state.completed = False
            self._state.message = "cleared upcoming tracks"
            self._state.mode = "managed"
            self._state.base_mode = "managed"
            self._touch()
            self._save()
            return self._state.as_dict()

    @_serialized
    def set_shuffle(self, enabled: bool) -> dict:
        with self._lock:
            enabled = bool(enabled)
            if enabled == self._state.shuffle:
                return self._state.as_dict()
            if enabled:
                self._state.unshuffled_order = list(self._state.order)
                index = self._state.current_index()
                if index is None:
                    tail = list(self._state.order)
                    self._shuffle(tail)
                    self._state.order = tail
                else:
                    head = self._state.order[:index + 1]
                    tail = self._state.order[index + 1:]
                    self._shuffle(tail)
                    self._state.order = head + tail
                self._state.mode = "managed"
                self._state.message = "shuffle on"
            else:
                self._state.order = list(self._state.unshuffled_order)
                self._state.mode = self._state.base_mode
                self._state.message = "shuffle off"
            self._state.shuffle = enabled
            self._touch()
            self._save()
            return self._state.as_dict()

    @_serialized
    def set_repeat(self, mode: str) -> dict:
        if mode not in ("off", "one", "all"):
            raise ValueError("repeat must be off, one or all")
        with self._lock:
            self._state.repeat = mode
            self._state.message = f"repeat {mode}"
            self._touch()
            self._save()
            return self._state.as_dict()

    # --- playback ------------------------------------------------------

    def _safe_now_playing(self):
        try:
            return self.controller.now_playing()
        except Exception:
            return None

    def _current_for_selection(self, entry: QueueEntry):
        """Now playing, confirmed by the SR11 when ``entry`` may be playing.

        The SR11 reports a track only when it changes, so the identity counts
        as stale a few seconds into every song. If the last known track is the
        requested one, ask the device instead of selecting the song that is
        already playing, which the SR11 session refuses.
        """
        now = self._safe_now_playing()
        if (
            now is None
            or getattr(now, "track_id", None) != entry.device_track_id
            or getattr(now, "track_freshness", "fresh") == "fresh"
        ):
            return now
        refresh = getattr(self.controller, "refresh_now_playing", None)
        return refresh() if callable(refresh) else now

    def _resume_after_play_queue(self):
        with self._command_lock:
            with self._lock:
                if self._stop.is_set() or not self._state.active:
                    return
                resume_revision = self._state.revision
                resume_entry_id = self._state.current_entry_id
            self._before_resume(
                None, revision=resume_revision, entry_id=resume_entry_id,
            )
            with self._lock:
                invalid = (
                    self._stop.is_set()
                    or not self._state.active
                    or self._state.revision != resume_revision
                    or self._state.current_entry_id != resume_entry_id
                )
                if invalid:
                    self._state.requested_entry_id = None
                    self._state.message = "queue resume superseded"
                    self._save()
                    return
            if self._stop.is_set():
                with self._lock:
                    self._state.requested_entry_id = None
                    self._state.message = "queue resume aborted by shutdown"
                    self._save()
                return
            request_id = f"queue-resume-{uuid.uuid4().hex}"
            try:
                result = self.controller.play(request_id=request_id)
            except Exception as exc:
                with self._lock:
                    self._state.requested_entry_id = None
                    self._state.active = False
                    self._state.message = f"queue resume failed: {exc}"
                    self._save()
                return
            state = getattr(result.state, "value", str(result.state))
            self._after_resume(
                result, revision=resume_revision, entry_id=resume_entry_id,
            )
            with self._lock:
                superseded = (
                    self._stop.is_set()
                    or self._state.revision != resume_revision
                    or self._state.current_entry_id != resume_entry_id
                )
                self._state.requested_entry_id = None
                self._state.last_request_id = getattr(result, "request_id", request_id)
                self._state.last_outcome = state
                if superseded:
                    if state == "uncertain":
                        self._state.uncertain = True
                        self._state.message = (
                            "queue resume outcome is uncertain and was "
                            "superseded by a queue change; inspect the device"
                        )
                    else:
                        self._state.message = (
                            "queue resume result was superseded by a queue change"
                        )
                    self._state.last_outcome = f"superseded_{state}"
                    self._save()
                    return
                if state == "confirmed":
                    self._state.active = True
                    self._state.uncertain = False
                    self._state.message = "queue armed; device resumed"
                elif state == "uncertain":
                    self._state.uncertain = True
                    self._state.active = True
                    self._state.message = (
                        "queue resume outcome is uncertain; inspect the device"
                    )
                else:
                    self._state.active = False
                    self._state.message = (
                        "queue resume rejected: "
                        f"{getattr(result, 'reason', None) or state}"
                    )
                self._save()

    @_serialized
    def play_album(self, album_id: int,
                   start_device_track_id: Optional[int] = None, *,
                   expected_generation_id=None, expected_profile_key=None,
                   expected_start_title=None) -> dict:
        self._validate_expected(
            expected_generation_id, expected_profile_key,
        )
        entries, detail, native = self._album_entries(album_id)
        if not entries:
            raise QueueError("album has no playable tracks")
        start_index = 0
        if start_device_track_id is not None:
            matches = [
                index for index, item in enumerate(entries)
                if item.device_track_id == start_device_track_id
            ]
            if not matches:
                raise QueueError("start track is not part of the album")
            start_index = matches[0]
            if (
                expected_start_title is not None
                and entries[start_index].title != expected_start_title
            ):
                raise QueueStaleError(
                    "the selected start track no longer matches the "
                    "catalogue; refresh the library and reselect"
                )
        target = entries[start_index]
        with self._lock:
            self._ensure_not_uncertain()
            self._state.entries = entries
            self._state.order = [item.entry_id for item in entries]
            self._state.unshuffled_order = list(self._state.order)
            self._state.current_entry_id = None
            self._state.requested_entry_id = target.entry_id
            self._state.active = True
            self._state.shuffle = False
            self._state.repeat = "off"
            self._state.mode = "album_native" if native else "managed"
            self._state.base_mode = self._state.mode
            self._state.completed = False
            self._state.detached = False
            self._state.finish_watch_since = None
            self._state.message = f"starting album {detail['album']['name']}"
            self._touch()
            self._save()
        self._select_entry(target)
        return self.snapshot()

    @_serialized
    def play_entry(self, entry_id: str) -> dict:
        with self._lock:
            self._ensure_not_uncertain()
            entry = self._state.entry(entry_id)
            if entry is None:
                raise QueueError("queue entry not found")
            self._state.requested_entry_id = entry_id
            self._state.active = True
            self._state.completed = False
            self._state.detached = False
            self._state.finish_watch_since = None
            self._state.message = f"starting {entry.title}"
            self._touch()
            self._save()
        self._select_entry(entry)
        return self.snapshot()

    @_serialized
    def play_queue(self) -> dict:
        with self._lock:
            self._ensure_not_uncertain()
            entry = (
                self._state.current
                or self._state.requested
                or self._state.next_entry()
            )
            if entry is None:
                raise QueueError("queue is empty")
            self._state.requested_entry_id = entry.entry_id
            self._state.active = True
            self._state.completed = False
            self._state.detached = False
            self._state.finish_watch_since = None
            self._state.message = f"starting {entry.title}"
            self._touch()
            self._save()
            already_current = self._state.current_entry_id == entry.entry_id
        if already_current:
            now = self._safe_now_playing()
            if now is not None and now.track_id == entry.device_track_id:
                if getattr(now, "state", None) == 1:
                    self._resume_after_play_queue()
                else:
                    with self._lock:
                        self._state.requested_entry_id = None
                        self._state.active = True
                        self._state.message = f"queue armed at {entry.title}"
                        self._save()
                return self.snapshot()
        self._select_entry(entry)
        return self.snapshot()

    @_serialized
    def next(self) -> dict:
        with self._lock:
            self._ensure_not_uncertain()
            entry = self._state.next_entry()
            if entry is None:
                if self._state.repeat == "all" and self._state.entries:
                    entry = self._state.ordered_entries()[0]
                else:
                    self._state.message = "end of queue"
                    self._save()
                    return self._state.as_dict()
            self._state.requested_entry_id = entry.entry_id
            self._state.active = True
            self._state.completed = False
            self._state.detached = False
            self._state.finish_watch_since = None
            self._state.message = f"starting {entry.title}"
            self._touch()
            self._save()
        self._select_entry(entry)
        return self.snapshot()

    @_serialized
    def previous(self) -> dict:
        with self._lock:
            self._ensure_not_uncertain()
            entry = self._state.previous_entry()
            if entry is None:
                if self._state.repeat == "all" and self._state.entries:
                    entry = self._state.ordered_entries()[-1]
                else:
                    self._state.message = "start of queue"
                    self._save()
                    return self._state.as_dict()
            self._state.requested_entry_id = entry.entry_id
            self._state.active = True
            self._state.completed = False
            self._state.detached = False
            self._state.finish_watch_since = None
            self._state.message = f"starting {entry.title}"
            self._touch()
            self._save()
        self._select_entry(entry)
        return self.snapshot()

    def _selection_request(
        self, entry: QueueEntry, *, current_track_id: Optional[int] = None,
    ) -> SelectionRequest:
        same_track = (
            current_track_id is not None
            and int(current_track_id) == int(entry.device_track_id)
        )
        use_album = (
            self._state.mode == "album_native"
            and entry.album_context_name is not None
            and entry.album_context_position is not None
        )
        if use_album:
            context = BrowseContext.ALBUM_TRACKS
            context_name = entry.album_context_name
            position = int(entry.album_context_position)
            expected_total = entry.album_context_total
        else:
            context = BrowseContext.ALL_SONGS
            context_name = None
            position = int(entry.all_songs_position)
            expected_total = entry.all_songs_total
        return SelectionRequest(
            context=context,
            position=position,
            expected_title=entry.title,
            context_name=context_name,
            expected_id=entry.device_track_id,
            expected_total=expected_total,
            # Fast selection rejects the currently playing track. Use the
            # full position path for a same-track target instead of weakening
            # that protocol guard.
            fast=not same_track,
            fallback_to_full=False,
            reject_current_track=False,
            readiness_timeout=20.0,
            listing_deadline=30.0,
            allow_cold_start=not same_track,
            context_name_verified=(
                use_album and not same_track
                and self._album_name_verified(entry)
            ),
            request_id=f"queue-{uuid.uuid4().hex}",
        )

    def _album_name_verified(self, entry: QueueEntry) -> bool:
        """Whether the current catalogue vouches for this album selection.

        Checked at dispatch, never stored with the entry. The published
        catalogue must be the entry's own generation, list the exact album
        name once, and hold this track at this album position with the same
        total. Anything else returns False, and the selection reads the full
        album listing from the device as before.
        """
        try:
            generation, profile = self._generation()
            if (
                generation is None
                or entry.generation_id != generation
                or entry.profile_key != profile
            ):
                return False
            album = self.library.album(entry.album_id)["album"]
            if album["name"] != entry.album_context_name:
                return False
            tracks, ambiguous = self.library.album_context_tracks(
                entry.album_context_name,
            )
            position = int(entry.album_context_position)
            return bool(
                not ambiguous
                and len(tracks) == entry.album_context_total
                and 0 <= position < len(tracks)
                and tracks[position]["device_track_id"] == entry.device_track_id
                and tracks[position]["title"] == entry.title
            )
        except Exception:
            return False

    # --- dispatch test seams ------------------------------------------

    def _before_dispatch(self, entry, *, automatic, revision):
        """Test seam: after validation, before controller dispatch."""

    def _after_dispatch(self, entry, result, *, automatic, revision):
        """Test seam: after the controller result, before publication."""

    def _before_pause(self, now, *, revision, entry_id):
        """Test seam: after the completion decision, before pause dispatch."""

    def _after_pause(self, result, *, revision, entry_id):
        """Test seam: after the pause result, before publication."""

    def _before_resume(self, now, *, revision, entry_id):
        """Test seam: after resume validation, before play dispatch."""

    def _after_resume(self, result, *, revision, entry_id):
        """Test seam: after the resume result, before publication."""

    def _before_poll(self):
        """Test seam: after the command lock is acquired by the monitor."""

    def _before_shutdown_wait(self):
        """Test seam: before waiting for an in-flight command at shutdown."""

    def _select_entry(self, entry: QueueEntry, *, automatic: bool = False,
                      expected_revision: Optional[int] = None) -> None:
        with self._command_lock:
            try:
                with self._lock:
                    if self._stop.is_set():
                        return
                    if self._state.entry(entry.entry_id) is None:
                        self._state.requested_entry_id = None
                        self._state.message = (
                            "queue entry was removed before selection"
                        )
                        self._save()
                        return
                    if automatic:
                        if not self._state.active:
                            return
                        if (
                            expected_revision is not None
                            and self._state.revision != expected_revision
                        ):
                            return
                    self._refresh_staleness()
                    if entry.stale:
                        raise QueueStaleError(
                            f"queue entry {entry.title!r} is stale; refresh "
                            "the catalogue and rebuild the queue"
                        )
                    self._ensure_not_uncertain()
                    self._state.pending_entry_id = entry.entry_id
                    self._pending_since = self._monotonic()
                    self._state.requested_entry_id = entry.entry_id
                    self._state.last_requested_entry_id = entry.entry_id
                    self._state.message = f"selecting {entry.title}"
                    dispatch_revision = self._state.revision
                    self._save()

                # Barrier: a mutation here must invalidate this dispatch.
                self._before_dispatch(
                    entry, automatic=automatic, revision=dispatch_revision,
                )
                with self._lock:
                    invalid = self._stop.is_set()
                    if not invalid and self._state.entry(entry.entry_id) is None:
                        invalid = True
                    if automatic and not invalid:
                        if (
                            not self._state.active
                            or self._state.revision != dispatch_revision
                        ):
                            invalid = True
                    if invalid:
                        self._state.pending_entry_id = None
                        self._pending_since = None
                        self._state.requested_entry_id = None
                        self._state.message = (
                            "queue selection superseded before dispatch"
                        )
                        self._save()
                        return

                status = self.controller.status()
                if self._stop.is_set():
                    with self._lock:
                        self._state.pending_entry_id = None
                        self._pending_since = None
                        self._state.requested_entry_id = None
                        self._state.message = (
                            "queue selection aborted by shutdown"
                        )
                        self._save()
                    return
                if (
                    getattr(status.state, "value", str(status.state)) != "running"
                    or not status.connected
                ):
                    raise QueueUnavailable(
                        "connect to the SR11 before playing the queue"
                    )
                now = self._current_for_selection(entry)
                current_track_id = None
                if (
                    now is not None
                    and getattr(now, "track_freshness", "fresh") == "fresh"
                ):
                    current_track_id = getattr(now, "track_id", None)
                if (
                    current_track_id is not None
                    and int(current_track_id) == int(entry.device_track_id)
                ):
                    # Selecting the currently playing track is not a supported
                    # write. Arm ownership at the selected entry without
                    # dispatching, preserving duplicate entries and Play Album
                    # from the playing track.
                    with self._lock:
                        self._state.pending_entry_id = None
                        self._pending_since = None
                        self._state.requested_entry_id = None
                        self._state.last_requested_entry_id = None
                        self._state.current_entry_id = entry.entry_id
                        self._state.active = True
                        self._state.uncertain = False
                        self._state.completed = False
                        self._state.detached = False
                        self._state.finish_watch_since = None
                        self._state.last_outcome = "already_current"
                        self._state.message = f"playing {entry.title}"
                        self._touch()
                        self._save()
                    if not automatic and getattr(now, "state", None) == 1:
                        # The owner asked to play it, so a paused song
                        # resumes. The service checks that it is still paused
                        # before sending its single play command.
                        self._resume_after_play_queue()
                    return
                request = self._selection_request(
                    entry, current_track_id=current_track_id,
                )
                if self._stop.is_set():
                    with self._lock:
                        self._state.pending_entry_id = None
                        self._pending_since = None
                        self._state.requested_entry_id = None
                        self._state.message = (
                            "queue selection aborted by shutdown"
                        )
                        self._save()
                    return
                result = self.controller.select_track(request)
            except BaseException as exc:
                # A pre-dispatch validation or status failure must not leave
                # ownership armed with a dangling requested entry.
                with self._lock:
                    self._state.pending_entry_id = None
                    self._pending_since = None
                    self._state.requested_entry_id = None
                    self._state.active = False
                    self._state.message = f"queue selection failed: {exc}"
                    self._touch()
                    self._save()
                if isinstance(
                    exc, (QueueUnavailable, QueueUncertain, QueueStaleError),
                ):
                    raise
                raise QueueError(f"queue selection failed: {exc}") from exc

            state = getattr(result.state, "value", str(result.state))
            request_id = getattr(result, "request_id", None)
            # Barrier: a mutation here must prevent the older result from
            # reactivating superseded ownership.
            self._after_dispatch(
                entry, result, automatic=automatic, revision=dispatch_revision,
            )
            with self._lock:
                superseded = (
                    self._stop.is_set()
                    or self._state.revision != dispatch_revision
                    or (automatic and not self._state.active)
                )
                self._state.pending_entry_id = None
                self._pending_since = None
                self._state.requested_entry_id = None
                self._state.last_request_id = request_id
                self._state.last_outcome = state
                if superseded:
                    if state == "uncertain":
                        self._state.uncertain = True
                        self._state.message = (
                            "queue selection outcome is uncertain and was "
                            "superseded by a queue change; inspect the device"
                        )
                    else:
                        self._state.message = (
                            "queue selection result was superseded by a "
                            "queue change"
                        )
                    self._state.last_outcome = f"superseded_{state}"
                    self._save()
                    return
                if state == "confirmed":
                    self._state.current_entry_id = entry.entry_id
                    self._state.active = True
                    self._state.uncertain = False
                    self._state.completed = False
                    self._state.detached = False
                    self._state.last_requested_entry_id = None
                    self._state.finish_watch_since = None
                    self._state.message = f"playing {entry.title}"
                elif state == "uncertain":
                    self._state.uncertain = True
                    self._state.active = True
                    self._state.message = (
                        "queue selection outcome is uncertain; inspect the "
                        "device. Automatic advancement is paused."
                    )
                else:
                    self._state.active = False
                    self._state.message = (
                        "queue selection rejected: "
                        f"{getattr(result, 'reason', None) or state}"
                    )
                self._touch()
                self._save()

    # --- automatic advancement ----------------------------------------

    def _monitor(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self._poll()
            except Exception as exc:
                with self._lock:
                    self._state.message = f"queue monitor error: {exc}"
                    self._save()

    @staticmethod
    def _is_natural_transition(previous_state, previous_progress,
                               previous_duration, new_state, new_progress):
        """Conservative natural-advance signal.

        The observed natural transition includes a transitional state ``2``
        and a track-identity change. A previous playing state whose progress
        is within five seconds of the known duration is also accepted as
        supporting evidence. Progress alone is never sufficient.
        """
        if not (
            previous_state == 0
            and previous_progress is not None
            and previous_duration
            and previous_duration > 0
        ):
            return False
        tolerance = min(5000, max(1, previous_duration * 0.05))
        if previous_progress < previous_duration - tolerance:
            return False
        # A transitional state or a progress reset is required in addition to
        # the end-of-track evidence. Either signal alone is insufficient.
        new_transitional = new_state == 2
        new_progress_reset = (
            new_progress is not None and new_progress <= 2000
        )
        return bool(new_transitional or new_progress_reset)

    def _update_device_snapshot(self, now) -> bool:
        changed = False
        state = getattr(now, "state", None)
        progress = getattr(now, "progress_ms", None)
        duration = getattr(now, "duration_ms", None)
        if state != self._state.last_device_state:
            self._state.last_device_state = state
            changed = True
        if progress != self._state.last_device_progress_ms:
            self._state.last_device_progress_ms = progress
            changed = True
        if duration != self._state.last_device_duration_ms:
            self._state.last_device_duration_ms = duration
            changed = True
        return changed

    def _check_finish_watchdog(self, now) -> None:
        if not self._state.active or self._state.uncertain:
            self._state.finish_watch_since = None
            return
        if self._state.detached:
            self._state.finish_watch_since = None
            return
        current = self._state.current
        if current is None:
            self._state.finish_watch_since = None
            return
        final = (
            self._state.next_entry() is None
            and self._state.repeat != "all"
        )
        if not final:
            self._state.finish_watch_since = None
            return
        state = getattr(now, "state", None)
        progress = getattr(now, "progress_ms", None)
        duration = getattr(now, "duration_ms", None) or current.duration_ms
        if duration and duration > 0:
            tolerance = min(5000, max(1, duration * 0.05))
            near_end = progress is None or progress >= duration - tolerance
        else:
            near_end = progress is None
        if state in (1, 2) and near_end:
            if self._state.finish_watch_since is None:
                self._state.finish_watch_since = self._monotonic()
            elif self._monotonic() - self._state.finish_watch_since >= 10.0:
                self._state.active = False
                self._state.completed = True
                self._state.finish_watch_since = None
                self._state.message = (
                    "queue finished; device paused or stopped at the end"
                )
                self._touch()
                self._save()
        else:
            self._state.finish_watch_since = None

    def _pause_after_completion(self, now) -> None:
        with self._command_lock:
            self._pause_after_completion_locked(now)

    def _pause_after_completion_locked(self, now) -> None:
        with self._lock:
            if not self._state.active or self._state.uncertain:
                return
            current = self._state.current
            if current is None:
                return
            if self._state.next_entry() is not None or self._state.repeat == "all":
                return
            if getattr(now, "state", None) == 1:
                self._state.active = False
                self._state.completed = True
                self._state.message = "queue finished; device already paused"
                self._touch()
                self._save()
                return
            pause_revision = self._state.revision
            pause_entry_id = current.entry_id
            self._state.message = "queue finished; pausing device"
            self._save()

        self._before_pause(
            now, revision=pause_revision, entry_id=pause_entry_id,
        )
        with self._lock:
            invalid = (
                self._stop.is_set()
                or not self._state.active
                or self._state.uncertain
                or self._state.revision != pause_revision
                or self._state.current_entry_id != pause_entry_id
                or self._state.next_entry() is not None
                or self._state.repeat == "all"
            )
            if invalid:
                self._state.message = "queue completion pause superseded"
                self._save()
                return

        if self._stop.is_set():
            with self._lock:
                self._state.message = "queue completion pause aborted by shutdown"
                self._save()
            return
        request_id = f"queue-pause-{uuid.uuid4().hex}"
        try:
            result = self.controller.pause(request_id=request_id)
        except Exception as exc:
            with self._lock:
                self._state.active = False
                self._state.completed = True
                self._state.message = (
                    f"queue finished; completion pause failed: {exc}"
                )
                self._touch()
                self._save()
            return
        state = getattr(result.state, "value", str(result.state))
        self._after_pause(
            result, revision=pause_revision, entry_id=pause_entry_id,
        )
        with self._lock:
            superseded = (
                self._stop.is_set()
                or self._state.revision != pause_revision
                or self._state.current_entry_id != pause_entry_id
            )
            self._state.last_request_id = getattr(result, "request_id", request_id)
            self._state.last_outcome = state
            if superseded:
                if state == "uncertain":
                    self._state.uncertain = True
                    self._state.message = (
                        "queue completion pause outcome is uncertain and was "
                        "superseded by a queue change; inspect the device"
                    )
                else:
                    self._state.message = (
                        "queue completion pause result was superseded by a "
                        "queue change"
                    )
                self._state.last_outcome = f"superseded_{state}"
                self._save()
                return
            if state == "confirmed":
                self._state.active = False
                self._state.completed = True
                self._state.message = "queue finished; device paused"
                self._touch()
            elif state == "uncertain":
                self._state.uncertain = True
                self._state.message = (
                    "queue completion pause outcome is uncertain; inspect the "
                    "device"
                )
                self._touch()
            else:
                self._state.active = False
                self._state.completed = True
                self._state.message = (
                    "queue finished; completion pause rejected: "
                    f"{getattr(result, 'reason', None) or state}"
                )
                self._touch()
            self._save()

    @_serialized
    def _poll(self) -> None:
        self._before_poll()
        try:
            status = self.controller.status()
        except Exception:
            return
        connected = bool(
            getattr(status.state, "value", str(status.state)) == "running"
            and status.connected
        )
        if not connected:
            if self._was_connected:
                self._was_connected = False
                with self._lock:
                    if self._state.active:
                        self._state.message = "disconnected; queue paused"
                        self._save()
            return
        if not self._was_connected:
            self._was_connected = True
            self._resync()
            self._sync_uncertainty()
        self._reconcile_uncertainty()
        now = self._safe_now_playing()
        if now is None:
            return
        track_id = getattr(now, "track_id", None)
        if track_id is None:
            return
        if getattr(now, "track_freshness", "fresh") != "fresh":
            # Nothing has changed for a while. That is also how the end of the
            # queue looks, so the finish check must still run.
            with self._lock:
                if (
                    getattr(now, "track_freshness", None) == "stale"
                    and self._state.pending_entry_id is None
                    and track_id == self._state.last_device_track_id
                    and getattr(now, "progress_ms", None) is not None
                ):
                    self._check_finish_watchdog(now)
            return
        with self._lock:
            if self._state.pending_entry_id is not None:
                if (
                    self._pending_since is not None
                    and self._monotonic() - self._pending_since
                    > self.selection_timeout
                ):
                    self._state.pending_entry_id = None
                    self._pending_since = None
                    self._state.uncertain = True
                    self._state.message = (
                        "queue selection did not confirm in time; inspect the "
                        "device. Automatic advancement is paused."
                    )
                    self._save()
                return
            if self._state.uncertain:
                return
            if not self._state.active:
                self._state.last_device_track_id = track_id
                if self._update_device_snapshot(now):
                    self._save()
                return
            if self._state.detached:
                self._state.last_device_track_id = track_id
                if self._update_device_snapshot(now):
                    self._save()
                return
            last_id = self._state.last_device_track_id
            if track_id == last_id:
                changed = self._update_device_snapshot(now)
                self._check_finish_watchdog(now)
                if changed:
                    self._save()
                return
            previous_state = self._state.last_device_state
            previous_progress = self._state.last_device_progress_ms
            previous_duration = (
                self._state.last_device_duration_ms
                or (self._state.current.duration_ms if self._state.current else None)
            )
            new_state = getattr(now, "state", None)
            new_progress = getattr(now, "progress_ms", None)
            self._state.last_device_track_id = track_id
            self._update_device_snapshot(now)
            self._state.finish_watch_since = None
            current = self._state.current
            if current is not None and track_id == current.device_track_id:
                self._save()
                return
            intended_next = self._state.next_entry()
            natural_hint = self._is_natural_transition(
                previous_state, previous_progress, previous_duration,
                new_state, new_progress,
            )
            if (
                self._state.repeat != "one"
                and intended_next is not None
                and track_id == intended_next.device_track_id
            ):
                # Native advancement to the intended next entry needs no write.
                self._state.current_entry_id = intended_next.entry_id
                self._state.requested_entry_id = None
                self._state.completed = False
                self._state.detached = False
                self._state.message = f"advanced to {intended_next.title}"
                self._touch()
                self._save()
                return
            # The available evidence cannot reliably distinguish natural
            # completion from an external selection. Relinquish ownership
            # without issuing a corrective selection or pause.
            self._state.active = False
            self._state.detached = True
            self._state.detach_reason = DETACH_DEVICE_MOVED
            if (
                intended_next is None
                and self._state.repeat not in ("all", "one")
            ):
                self._state.completed = True
                self._state.message = (
                    "queue finished; device playback is not owned because a "
                    "reliable natural-completion signal is unavailable"
                )
            else:
                self._state.message = (
                    "ambiguous track change; queue relinquished ownership "
                    "without a corrective selection or pause"
                    + (" (heuristic evidence only)" if natural_hint else "")
                )
            self._touch()
            self._save()
            return

    def _entry_by_device_id(self, track_id: int) -> Optional[QueueEntry]:
        for entry in self._state.entries:
            if entry.device_track_id == track_id:
                return entry
        return None

    def _resync(self) -> None:
        now = self._safe_now_playing()
        if now is None:
            return
        track_id = getattr(now, "track_id", None)
        with self._lock:
            self._state.last_device_track_id = track_id
            self._update_device_snapshot(now)
            if track_id is None:
                return
            if not self._state.active:
                # Restored/inactive queue: never arm or issue a command.
                self._save()
                return
            matching = self._entry_by_device_id(track_id)
            if matching is not None:
                self._state.current_entry_id = matching.entry_id
                self._state.requested_entry_id = None
                self._state.detached = False
                self._state.completed = False
                self._state.message = f"synced to {matching.title}"
                self._touch()
            elif self._state.entries:
                self._state.active = False
                self._state.detached = True
                self._state.detach_reason = DETACH_DEVICE_MOVED
                self._state.message = (
                    "device is playing a track outside the queue; queue paused"
                )
                self._touch()
            self._save()

    def _sync_uncertainty(self) -> None:
        method = getattr(self.controller, "uncertainty", None)
        if not callable(method):
            return
        try:
            report = method()
        except Exception:
            return
        if not getattr(report, "available", False):
            return
        blocking = bool(getattr(report, "blocking", ())) or bool(
            getattr(report, "pending_commit", False)
        )
        with self._lock:
            if blocking and not self._state.uncertain:
                self._state.uncertain = True
                self._state.message = (
                    "a playback command outcome is uncertain; queue "
                    "advancement is paused"
                )
                self._save()
            elif not blocking and self._state.uncertain:
                self._state.uncertain = False
                self._state.message = "playback uncertainty cleared"
                self._save()

    @staticmethod
    def _blocking_request_ids(report) -> set:
        ids = set()
        for item in getattr(report, "blocking", ()) or ():
            if isinstance(item, str):
                if item:
                    ids.add(item)
                continue
            request_id = getattr(item, "request_id", None)
            if request_id:
                ids.add(str(request_id))
        return ids

    def _reconcile_uncertainty(self) -> None:
        request_id = self._state.last_request_id
        if not self._state.uncertain or not request_id:
            return
        uncertainty = getattr(self.controller, "uncertainty", None)
        if callable(uncertainty):
            try:
                report = uncertainty()
            except Exception:
                return
            if getattr(report, "available", False):
                if getattr(report, "pending_commit", False):
                    # A pending commit cannot be attributed to this queue
                    # request; fail closed rather than reconciling by guess.
                    return
                if request_id not in self._blocking_request_ids(report):
                    # The uncertainty belongs to another request (or has
                    # cleared). Do not reconcile this queue's older request.
                    return
        method = getattr(self.controller, "command_outcome", None)
        if not callable(method):
            return
        try:
            outcome = method(request_id)
        except Exception:
            return
        if outcome is None:
            return
        state = getattr(
            getattr(outcome, "state", None), "value",
            str(getattr(outcome, "state", "")),
        )
        durable = getattr(outcome, "durable", None)
        with self._lock:
            if state in ("confirmed", "reconciled") and durable:
                self._state.uncertain = False
                target = self._state.last_requested_entry_id
                if target and self._state.entry(target) is not None:
                    # Reconciliation records the outcome; it never grants
                    # playback ownership. Revoked/detached ownership stays
                    # revoked.
                    if self._state.active and not self._state.detached:
                        self._state.current_entry_id = target
                        self._state.completed = False
                self._state.last_requested_entry_id = None
                self._state.message = (
                    "uncertain queue command reconciled; ownership unchanged"
                )
                self._save()
            elif state in (
                "rejected_before_transmission", "cancelled_before_transmission",
            ):
                self._state.uncertain = False
                self._state.active = False
                self._state.last_requested_entry_id = None
                self._state.message = (
                    "uncertain queue command reconciled as rejected"
                )
                self._save()
