"""Offline lifecycle state models for the connection engine.

These models are deliberately independent of sockets, CLI execution and any
graphical interface.  They describe what is known, how it was observed and when
it was observed.  They do not open connections, send commands or authorise
playback writes.

Connection generation and storage epoch are separate values.  A new TCP
session increments the connection generation, but it does not imply that the
library, storage or playback state changed.  A storage epoch changes only when
there is evidence of a storage change, a device restart or another explicit
invalidation event.
"""
from dataclasses import dataclass, replace
from enum import Enum
import time
from typing import Callable, Iterable, Mapping, Optional


class ConnectionPhase(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    IDENTIFIED = "identified"
    BACKOFF = "backoff"
    FAILED = "failed"
    ATTACHED = "attached"  # reserved for a future approved observation mode


class CloseReason(str, Enum):
    CLIENT_REQUEST = "client_request"
    PEER_FIN = "peer_fin"
    PEER_RST = "peer_rst"
    REFUSED = "refused"
    CONNECT_TIMEOUT = "connect_timeout"
    REQUEST_TIMEOUT = "request_timeout"
    EOF = "eof"
    TRANSPORT_ERROR = "transport_error"
    PROTOCOL_ERROR = "protocol_error"
    IDENTITY_MISMATCH = "identity_mismatch"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ConnectionState:
    """Immutable snapshot of the controller connection."""

    phase: ConnectionPhase = ConnectionPhase.DISCONNECTED
    generation: int = 0
    attempt: int = 0
    endpoint: Optional[str] = None
    identity: Optional[str] = None
    opened_at: Optional[float] = None
    last_activity_at: Optional[float] = None
    closed_at: Optional[float] = None
    close_reason: Optional[CloseReason] = None
    next_retry_at: Optional[float] = None
    backoff_seconds: Optional[float] = None

    @property
    def connected(self) -> bool:
        return self.phase in (ConnectionPhase.IDENTIFIED, ConnectionPhase.ATTACHED)

    def is_current_generation(self, generation: int) -> bool:
        return self.connected and generation == self.generation


class AvailabilityPhase(str, Enum):
    UNKNOWN = "unknown"
    DISCOVERED = "discovered"
    REACHABLE = "reachable"
    IDENTIFIED = "identified"
    UNAVAILABLE = "unavailable"
    REFUSED = "refused"


@dataclass(frozen=True)
class DeviceAvailability:
    """Device availability is independent of storage readiness and playback."""

    phase: AvailabilityPhase = AvailabilityPhase.UNKNOWN
    last_seen_at: Optional[float] = None
    last_probe_at: Optional[float] = None
    last_failure: Optional[CloseReason] = None
    next_probe_at: Optional[float] = None
    generation: Optional[int] = None


class DeviceAvailabilityTracker:
    """Small pure state holder; no discovery or sockets are performed here."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._state = DeviceAvailability()

    def snapshot(self) -> DeviceAvailability:
        return self._state

    def mark_discovered(self, *, now: Optional[float] = None, generation: Optional[int] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=AvailabilityPhase.DISCOVERED, last_seen_at=t,
            generation=generation,
        )
        return self._state

    def mark_reachable(self, *, now: Optional[float] = None, generation: Optional[int] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=AvailabilityPhase.REACHABLE, last_seen_at=t,
            last_probe_at=t, last_failure=None, next_probe_at=None,
            generation=generation,
        )
        return self._state

    def mark_identified(self, *, now: Optional[float] = None, generation: Optional[int] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=AvailabilityPhase.IDENTIFIED, last_seen_at=t,
            last_probe_at=t, last_failure=None, next_probe_at=None,
            generation=generation,
        )
        return self._state

    def mark_refused(self, *, now: Optional[float] = None,
                     next_probe_at: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=AvailabilityPhase.REFUSED, last_probe_at=t,
            last_failure=CloseReason.REFUSED, next_probe_at=next_probe_at,
        )
        return self._state

    def mark_unavailable(self, *, now: Optional[float] = None,
                         failure: CloseReason = CloseReason.TRANSPORT_ERROR,
                         next_probe_at: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=AvailabilityPhase.UNAVAILABLE, last_probe_at=t,
            last_failure=failure, next_probe_at=next_probe_at,
        )
        return self._state

    def mark_unknown(self):
        self._state = DeviceAvailability()
        return self._state


class StoragePhase(str, Enum):
    UNKNOWN = "unknown"
    CHECKING = "checking"
    COLD_INITIALISING = "cold_initialising"
    READY = "ready"
    ABSENT = "absent"
    UNRECOGNISED = "unrecognised"
    FAILED = "failed"
    INVALIDATED = "invalidated"


class StorageInvalidationReason(str, Enum):
    STORAGE_CHANGED = "storage_changed"
    STORAGE_DISAPPEARED = "storage_disappeared"
    DEVICE_RESTART = "device_restart"
    EXPLICIT_REFRESH = "explicit_refresh"
    UNRECOGNISED_ROOT = "unrecognised_root"


@dataclass(frozen=True)
class StorageState:
    phase: StoragePhase = StoragePhase.UNKNOWN
    epoch: int = 0
    checked_at: Optional[float] = None
    ready_at: Optional[float] = None
    path: Optional[str] = None
    settings_skipped: Optional[bool] = None
    invalidation_reason: Optional[StorageInvalidationReason] = None


class StorageReadinessModel:
    """Storage state plus an evidence-based storage epoch.

    The model never increments its epoch merely because a new TCP connection
    was opened.  Epoch changes require observed storage disappearance/reappear-
    ance, a device restart, an explicit refresh or an equivalent invalidation.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._state = StorageState()

    def snapshot(self) -> StorageState:
        return self._state

    @staticmethod
    def _known_usb(entries: Iterable[Mapping]) -> Optional[Mapping]:
        for entry in entries:
            if (entry.get("fileName") == "udisk1"
                    and entry.get("filePath") == "/tmp/udisk1"
                    and entry.get("isDir") is True):
                return entry
        return None

    def begin_check(self, *, now: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=StoragePhase.CHECKING, checked_at=t,
            invalidation_reason=None,
        )
        return self._state

    def mark_cold_initialising(self, *, now: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=StoragePhase.COLD_INITIALISING, checked_at=t,
            settings_skipped=False, invalidation_reason=None,
        )
        return self._state

    def observe_root(self, entries: Iterable[Mapping], *, now: Optional[float] = None,
                     settings_skipped: Optional[bool] = None):
        """Update state from one root listing.

        An empty or unrecognised root after a ready state is evidence that the
        storage changed and increments the epoch.  A recognised root after an
        absent/unrecognised/failed state is also evidence of a change.  Merely
        checking a stable ready root does not increment the epoch.
        """
        t = self._clock() if now is None else now
        entries = tuple(entries)
        usb = self._known_usb(entries)
        previous = self._state.phase
        epoch = self._state.epoch
        reason = None
        if usb is not None:
            if previous in (StoragePhase.ABSENT, StoragePhase.UNRECOGNISED,
                            StoragePhase.FAILED):
                epoch += 1
                reason = StorageInvalidationReason.STORAGE_CHANGED
            self._state = StorageState(
                phase=StoragePhase.READY, epoch=epoch, checked_at=t, ready_at=t,
                path=str(usb.get("filePath")), settings_skipped=settings_skipped,
                invalidation_reason=reason,
            )
            return self._state

        if not entries:
            if previous == StoragePhase.READY:
                epoch += 1
                reason = StorageInvalidationReason.STORAGE_DISAPPEARED
            self._state = StorageState(
                phase=StoragePhase.ABSENT, epoch=epoch, checked_at=t,
                path=None, settings_skipped=settings_skipped,
                invalidation_reason=reason,
            )
            return self._state

        if previous == StoragePhase.READY:
            epoch += 1
        reason = StorageInvalidationReason.UNRECOGNISED_ROOT
        self._state = StorageState(
            phase=StoragePhase.UNRECOGNISED, epoch=epoch, checked_at=t,
            path=None, settings_skipped=settings_skipped,
            invalidation_reason=reason,
        )
        return self._state

    def mark_failed(self, *, now: Optional[float] = None,
                    reason: Optional[StorageInvalidationReason] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=StoragePhase.FAILED, checked_at=t,
            invalidation_reason=reason,
        )
        return self._state

    def invalidate(self, reason: StorageInvalidationReason, *,
                   now: Optional[float] = None):
        """Explicit evidence-based invalidation.

        This is the only path that increments the epoch for a device restart or
        an external storage change.  Ordinary TCP reconnection must not call it.
        """
        t = self._clock() if now is None else now
        self._state = StorageState(
            phase=StoragePhase.INVALIDATED,
            epoch=self._state.epoch + 1,
            checked_at=t,
            path=None,
            settings_skipped=None,
            invalidation_reason=reason,
        )
        return self._state


class LibraryPhase(str, Enum):
    UNKNOWN = "unknown"
    LOADING = "loading"
    PARTIAL = "partial"
    COMPLETE = "complete"
    STALE = "stale"
    INVALIDATED = "invalidated"


class LibraryInvalidationReason(str, Enum):
    STORAGE_EPOCH_CHANGED = "storage_epoch_changed"
    DEVICE_RESTART = "device_restart"
    STORAGE_DISAPPEARED = "storage_disappeared"
    EXPLICIT_REFRESH = "explicit_refresh"
    MANUAL = "manual"


@dataclass(frozen=True)
class LibrarySnapshot:
    phase: LibraryPhase = LibraryPhase.UNKNOWN
    context: Optional[str] = None
    snapshot_id: Optional[int] = None
    reported_total: Optional[int] = None
    retrieved_count: int = 0
    complete: bool = False
    pages: int = 0
    fetched_at: Optional[float] = None
    generation_at_fetch: Optional[int] = None
    storage_epoch_at_fetch: Optional[int] = None
    last_connection_generation: Optional[int] = None
    last_connection_at: Optional[float] = None
    stale_since: Optional[float] = None
    invalidated_at: Optional[float] = None
    invalidation_reason: Optional[LibraryInvalidationReason] = None


class LibrarySynchronisationModel:
    """One catalogue snapshot with explicit freshness and invalidation.

    A normal TCP reconnect calls :meth:`note_connection`, which records the new
    generation without invalidating or even staling the snapshot.  A storage
    epoch change calls :meth:`note_storage_epoch`, which invalidates only when
    the epoch actually differs from the snapshot's epoch.

    Cached catalogue data is never write authority; the selection path
    will still require a fresh validated listing (or the explicitly opted-in
    fast path) before a write.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._state = LibrarySnapshot()
        self._next_snapshot_id = 1

    def snapshot(self) -> LibrarySnapshot:
        return self._state

    @property
    def may_authorize_write(self) -> bool:
        # Catalogue snapshots are for display and browsing only.
        return False

    def begin_loading(self, context: str, *, generation: int, storage_epoch: int,
                      now: Optional[float] = None):
        t = self._clock() if now is None else now
        snapshot_id = self._next_snapshot_id
        self._next_snapshot_id += 1
        self._state = LibrarySnapshot(
            phase=LibraryPhase.LOADING, context=context, snapshot_id=snapshot_id,
            fetched_at=t, generation_at_fetch=generation,
            storage_epoch_at_fetch=storage_epoch,
            last_connection_generation=generation, last_connection_at=t,
        )
        return self._state

    def mark_complete(self, *, context: str, reported_total: int, retrieved_count: int,
                      pages: int, generation: int, storage_epoch: int,
                      now: Optional[float] = None):
        t = self._clock() if now is None else now
        snapshot_id = self._state.snapshot_id or self._next_snapshot_id
        if self._state.snapshot_id is None:
            self._next_snapshot_id += 1
        self._state = LibrarySnapshot(
            phase=LibraryPhase.COMPLETE, context=context, snapshot_id=snapshot_id,
            reported_total=reported_total, retrieved_count=retrieved_count,
            complete=True, pages=pages, fetched_at=t,
            generation_at_fetch=generation, storage_epoch_at_fetch=storage_epoch,
            last_connection_generation=generation, last_connection_at=t,
        )
        return self._state

    def mark_partial(self, *, context: str, reason: str, reported_total: Optional[int],
                     retrieved_count: int, pages: int, generation: int,
                     storage_epoch: int, now: Optional[float] = None):
        t = self._clock() if now is None else now
        snapshot_id = self._state.snapshot_id or self._next_snapshot_id
        if self._state.snapshot_id is None:
            self._next_snapshot_id += 1
        self._state = LibrarySnapshot(
            phase=LibraryPhase.PARTIAL, context=context, snapshot_id=snapshot_id,
            reported_total=reported_total, retrieved_count=retrieved_count,
            complete=False, pages=pages, fetched_at=t,
            generation_at_fetch=generation, storage_epoch_at_fetch=storage_epoch,
            last_connection_generation=generation, last_connection_at=t,
        )
        return self._state

    def note_connection(self, generation: int, *, now: Optional[float] = None):
        """Record a reconnect without invalidating or staling the catalogue."""
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, last_connection_generation=generation,
            last_connection_at=t,
        )
        return self._state

    def mark_stale(self, reason: LibraryInvalidationReason, *,
                   now: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=LibraryPhase.STALE, stale_since=t,
            invalidation_reason=reason,
        )
        return self._state

    def invalidate(self, reason: LibraryInvalidationReason, *,
                   now: Optional[float] = None):
        t = self._clock() if now is None else now
        self._state = replace(
            self._state, phase=LibraryPhase.INVALIDATED, complete=False,
            invalidated_at=t, invalidation_reason=reason,
        )
        return self._state

    def note_storage_epoch(self, epoch: int, *,
                           reason: LibraryInvalidationReason,
                           now: Optional[float] = None):
        """Invalidate only when the supplied storage epoch differs."""
        current = self._state.storage_epoch_at_fetch
        if current is not None and current != epoch:
            return self.invalidate(reason, now=now)
        return self._state
