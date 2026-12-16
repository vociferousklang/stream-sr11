"""Transport-independent Stream SR11 application service.

The service is an in-process facade over the validated connection, observation,
shared-session command, coordinator and durable-journal components.  It does not
open a network listener and does not expose raw protocol frames.  A future HTTP
adapter can map these typed operations without reimplementing device logic.
"""
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Tuple, Union
import uuid

from .client import local_ipv4
from .connection import ConnectionSupervisor, local_session_factory
from .coordinator import (
    CommandOutcome,
    CommandState,
    DuplicateIntentError,
    NextIntent,
    PreviousIntent,
    SeekIntent,
    SelectTrackIntent,
    ToggleIntent,
)
from .library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from .observation import PlaybackSnapshot
from .persistence import (
    WRITER_LOCK_POLL, WRITER_LOCK_TIMEOUT, DurableUncertaintyStore,
    StoreLockedError,
)
from .shared_session import (
    SharedSessionBlocked,
    SharedSessionBusy,
    SharedSessionCancelled,
    SharedSessionCommand,
    SharedSessionError,
    SharedSessionSnapshot,
)
from .uncertainty import CommandIntent, IntentState, ReconciliationDecision


class ServiceError(RuntimeError):
    """Base error for the public application-service interface."""


class ServiceBusy(ServiceError):
    """Another command or library operation owns the service slot."""


class ServiceNotRunning(ServiceError):
    """The service is not running."""


class ServiceOwnershipError(ServiceError):
    """Another service instance already owns this configured device."""


class ServiceUnavailable(ServiceError):
    """The device session is unavailable or no longer current."""


class ServiceCancelled(ServiceError):
    """The operation was cancelled before command ownership."""


class ServiceUncertaintyBlocked(ServiceError):
    """Durable uncertainty blocks a new playback write."""


class ServiceReconciliationRefused(ServiceError):
    """An operator reconciliation request does not match the durable journal."""


class ServiceJournalBusy(ServiceError):
    """Another cooperating reader or writer holds the durable journal lock."""


class DuplicateRequestError(ServiceError):
    """A request identifier was already used."""


class EventTimeout(TimeoutError):
    """No service event arrived within the requested timeout."""


class SubscriptionClosed(ServiceError):
    """The event subscription is closed."""


class ServiceState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


class EventKind(str, Enum):
    SERVICE = "service"
    CONNECTION = "connection"
    PLAYBACK = "playback"
    COMMAND = "command"
    LIBRARY = "library"
    UNCERTAINTY = "uncertainty"
    ERROR = "error"


class ValidationLevel(str, Enum):
    PHYSICAL = "physical"
    OFFLINE = "offline"
    UNVALIDATED = "unvalidated"


class ObservationPolicy(str, Enum):
    RESTORE_AFTER_SAFE_OUTCOME = "restore_after_safe_outcome"
    NEVER = "never"


class LibraryKind(str, Enum):
    ALL_SONGS = "all_songs"
    ARTISTS = "artists"
    ALBUMS = "albums"
    GENRES = "genres"
    ARTIST_TRACKS = "artist_tracks"
    ALBUM_TRACKS = "album_tracks"
    GENRE_TRACKS = "genre_tracks"


LibraryRow = Union[Track, Artist, Album, Genre]


@dataclass(frozen=True)
class DeviceConfig:
    host: str
    port: int = 12100
    profile: str = "sr11"

    def __post_init__(self):
        object.__setattr__(self, "host", local_ipv4(self.host))
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if not isinstance(self.profile, str) or not self.profile:
            raise ValueError("profile must be a nonempty string")


@dataclass(frozen=True)
class ServiceConfig:
    device: DeviceConfig
    journal_path: Path
    scope: str
    observation_duration: float = 3600.0
    observation_policy: ObservationPolicy = ObservationPolicy.RESTORE_AFTER_SAFE_OUTCOME
    event_buffer: int = 256
    library_deadline_seconds: float = 120.0
    library_page_delay: float = 0.05
    suspend_timeout: float = 2.0
    read_slice: float = 0.05

    def __post_init__(self):
        if not isinstance(self.device, DeviceConfig):
            raise ValueError("A DeviceConfig is required")
        object.__setattr__(self, "journal_path", Path(self.journal_path).expanduser())
        if not isinstance(self.scope, str) or not self.scope:
            raise ValueError("scope must be a nonempty string")
        if not isinstance(self.observation_policy, ObservationPolicy):
            raise ValueError("observation_policy must be an ObservationPolicy")
        if not 0 < self.observation_duration <= 3600:
            raise ValueError("observation_duration must be between 0 and 3600 seconds")
        if type(self.event_buffer) is not int or not 1 <= self.event_buffer <= 10000:
            raise ValueError("event_buffer must be between 1 and 10000")
        if not 0 < self.library_deadline_seconds <= 600:
            raise ValueError("library_deadline_seconds must be between 0 and 600")
        if not 0 <= self.library_page_delay <= 5:
            raise ValueError("library_page_delay must be between 0 and 5 seconds")
        if not 0 < self.suspend_timeout <= 60:
            raise ValueError("suspend_timeout must be between 0 and 60 seconds")
        if not 0 < self.read_slice <= 5:
            raise ValueError("read_slice must be between 0 and 5 seconds")


@dataclass(frozen=True)
class NowPlaying:
    track_id: Optional[int]
    pos_id: Optional[int]
    title: Optional[str]
    artist: Optional[str]
    album: Optional[str]
    state: Optional[int]
    progress_ms: Optional[int]
    work_mode: Optional[str]
    track_observed_at: Optional[float]
    state_observed_at: Optional[float]
    progress_observed_at: Optional[float]
    track_freshness: str
    state_freshness: str
    progress_freshness: str
    progress_provisional: bool
    track_provenance: str
    state_provenance: str
    progress_provenance: str
    connected: bool
    generation: int
    disconnected_at: Optional[float]
    conflict_reason: Optional[str]
    estimated_progress_ms: Optional[int]
    stale_frame_count: int
    duration_ms: Optional[int] = None
    # Technical details the SR11 reports for this song (song_details.FIELDS).
    details: Optional[dict] = None


@dataclass(frozen=True)
class CommandSummary:
    intent_id: str
    request_id: Optional[str]
    state: str
    description: str
    attempt_count: int
    durable: Optional[bool]
    generation: Optional[int]
    failure_reason: Optional[str]


@dataclass(frozen=True)
class CommandResult:
    request_id: str
    intent_id: str
    operation: str
    state: CommandState
    generation: Optional[int]
    transmission_possible: bool
    device_confirmed: bool
    durable: Optional[bool]
    effect: Optional[str]
    reason: Optional[str]
    started_at: float
    finished_at: Optional[float]
    observation_restored: bool
    restore_error: Optional[str]
    now_playing: NowPlaying


@dataclass(frozen=True)
class DurableCommandOutcome:
    """Read-only command outcome reconstructed from the authoritative journal."""

    request_id: str
    intent_id: str
    description: str
    state: CommandState
    generation: Optional[int]
    transmission_possible: bool
    device_confirmed: bool
    durable: Optional[bool]
    reason: Optional[str]
    created_at: Optional[float]
    finished_at: Optional[float]
    journal_revision: Optional[int]
    pending_commit: bool


@dataclass(frozen=True)
class UncertaintyReport:
    available: bool
    revision: Optional[int]
    pending_commit: bool
    blocking: Tuple[CommandSummary, ...]
    error: Optional[str] = None
    # The resolved intent whose durable commit was interrupted, if any.
    pending: Optional[CommandSummary] = None


@dataclass(frozen=True)
class ReconciliationResult:
    """Outcome of one explicit, local-only operator reconciliation."""

    intent_id: str
    request_id: Optional[str]
    description: str
    decision: ReconciliationDecision
    note: str
    journal_revision: int
    blocking_uncertainty: bool
    observation_restored: bool
    reconnect_required: bool
    restore_error: Optional[str] = None


@dataclass(frozen=True)
class PendingCommitRecovery:
    """Outcome of completing one interrupted durable outcome commit."""

    intent_id: str
    request_id: Optional[str]
    description: str
    state: str
    journal_revision: int
    blocking_uncertainty: bool
    observation_restored: bool
    reconnect_required: bool
    restore_error: Optional[str] = None


@dataclass(frozen=True)
class ServiceStatus:
    state: ServiceState
    device: DeviceConfig
    connected: bool
    generation: Optional[int]
    observation_active: bool
    observation_suspended: bool
    busy: bool
    blocking_uncertainty: bool
    pending_commit: bool
    journal_revision: Optional[int]
    last_error: Optional[str]
    journal_available: bool = True


@dataclass(frozen=True)
class Capability:
    name: str
    level: ValidationLevel
    note: str = ""


@dataclass(frozen=True)
class Capabilities:
    shared_session: bool
    one_shot_fallback: bool
    operations: Tuple[Capability, ...]
    library: Capability
    events: bool


@dataclass(frozen=True)
class SelectionRequest:
    context: BrowseContext
    position: int
    expected_title: str
    context_name: Optional[str] = None
    expected_id: Optional[int] = None
    expected_total: Optional[int] = None
    fast: bool = False
    fallback_to_full: bool = False
    reject_current_track: bool = False
    readiness_timeout: float = 20.0
    listing_deadline: float = 120.0
    page_delay: float = 0.05
    allow_cold_start: bool = False
    # True only when the caller's published catalogue lists this exact album
    # name once. Skips the full live album listing, nothing else.
    context_name_verified: bool = False
    request_id: Optional[str] = None


@dataclass(frozen=True)
class LibraryRequest:
    kind: LibraryKind
    name: Optional[str] = None
    deadline_seconds: float = 120.0
    page_delay: float = 0.05
    max_pages: int = 10000


@dataclass(frozen=True)
class LibraryResult:
    kind: LibraryKind
    rows: Tuple[LibraryRow, ...]
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    complete: bool
    reason: Optional[str]
    cancelled: bool
    diagnostics: Optional[PaginationDiagnostics]
    observation_restored: bool
    restore_error: Optional[str]


@dataclass(frozen=True)
class ServiceEvent:
    sequence: int
    kind: EventKind
    at: float
    wall_at: float
    data: Mapping[str, Any]


class EventSubscription:
    """Bounded, thread-safe subscription with explicit cancellation."""

    def __init__(self, service, max_buffer: int):
        self._service = service
        self._events = deque(maxlen=max_buffer)
        self._condition = threading.Condition()
        self._closed = False
        self._dropped = 0

    @property
    def dropped(self) -> int:
        with self._condition:
            return self._dropped

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    def _offer(self, event: ServiceEvent):
        with self._condition:
            if self._closed:
                return
            if len(self._events) == self._events.maxlen:
                self._events.popleft()
                self._dropped += 1
            self._events.append(event)
            self._condition.notify()

    def next(self, timeout: Optional[float] = None) -> ServiceEvent:
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative")
        with self._condition:
            if not self._events:
                if self._closed:
                    raise SubscriptionClosed("subscription is closed")
                if not self._condition.wait(timeout):
                    raise EventTimeout("no service event arrived")
                if not self._events and self._closed:
                    raise SubscriptionClosed("subscription is closed")
            return self._events.popleft()

    def close(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        self._service._unsubscribe(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _now_playing(snapshot: PlaybackSnapshot) -> NowPlaying:
    return NowPlaying(
        track_id=snapshot.track_id,
        pos_id=snapshot.pos_id,
        title=snapshot.title,
        artist=snapshot.artist,
        album=snapshot.album,
        state=snapshot.state,
        progress_ms=snapshot.progress_ms,
        work_mode=snapshot.work_mode,
        track_observed_at=snapshot.track_observed_at,
        state_observed_at=snapshot.state_observed_at,
        progress_observed_at=snapshot.progress_observed_at,
        track_freshness=snapshot.track_freshness.value,
        state_freshness=snapshot.state_freshness.value,
        progress_freshness=snapshot.progress_freshness.value,
        progress_provisional=snapshot.progress_provisional,
        track_provenance=snapshot.track_provenance.value,
        state_provenance=snapshot.state_provenance.value,
        progress_provenance=snapshot.progress_provenance.value,
        connected=snapshot.connected,
        generation=snapshot.generation,
        disconnected_at=snapshot.disconnected_at,
        conflict_reason=snapshot.conflict_reason,
        estimated_progress_ms=snapshot.estimated_progress_ms,
        stale_frame_count=snapshot.stale_frame_count,
        duration_ms=snapshot.duration_ms,
        details=snapshot.details,
    )


def _command_state_from_intent(intent: CommandIntent) -> CommandState:
    return {
        IntentState.CREATED: CommandState.VALIDATION_PENDING,
        IntentState.REJECTED_BEFORE_SEND: CommandState.REJECTED_BEFORE_TRANSMISSION,
        IntentState.TRANSMISSION_POSSIBLE: CommandState.TRANSMISSION_POSSIBLE,
        IntentState.AWAITING_CONFIRMATION: CommandState.AWAITING_CONFIRMATION,
        IntentState.CONFIRMED: CommandState.CONFIRMED,
        IntentState.UNCERTAIN: CommandState.UNCERTAIN,
        IntentState.RECONCILED: CommandState.RECONCILED,
    }[intent.state]


def _command_summary(intent: CommandIntent) -> CommandSummary:
    return CommandSummary(
        intent_id=intent.intent_id,
        request_id=intent.request_id,
        state=intent.state.value,
        description=intent.description,
        attempt_count=intent.attempt_count,
        durable=intent.durable,
        generation=intent.generation,
        failure_reason=intent.failure_reason,
    )


class StreamSR11Service:
    """One in-process service owner for one configured SR11."""

    _owners = set()
    _owners_lock = threading.Lock()

    def __init__(self, config: ServiceConfig, *, shared_session=None,
                 supervisor=None, session_factory=None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time):
        if not isinstance(config, ServiceConfig):
            raise ValueError("A ServiceConfig is required")
        self.config = config
        self.clock = clock
        self.wall_clock = wall_clock
        if shared_session is None:
            if supervisor is None:
                factory = session_factory or local_session_factory(
                    config.device.host, timeout=5.0, port=config.device.port,
                )
                supervisor = ConnectionSupervisor(
                    factory, endpoint=config.device.host,
                    clock=clock, max_attempts=1, initial_backoff=0,
                )
            shared_session = SharedSessionCommand(
                supervisor, journal_path=config.journal_path, scope=config.scope,
                clock=clock, wall_clock=wall_clock,
                read_slice=config.read_slice, suspend_timeout=config.suspend_timeout,
            )
        self._shared = shared_session
        self._observation_store = shared_session.observation_store
        self._state = ServiceState.STOPPED
        self._last_error = None
        self._last_command = None
        self._journal_read = None
        self._operation_lock = threading.Lock()
        self._events_lock = threading.Lock()
        self._subscriptions = set()
        self._event_sequence = 0
        # True once a write on this instance's one connection ended without a
        # definitive outcome; that connection never accepts another write.
        self._connection_write_uncertain = False
        self._owner_key = (
            config.device.host, config.device.port, config.scope,
        )

    # --- lifecycle -----------------------------------------------------

    def start(self):
        with self._owners_lock:
            if self._owner_key in self._owners:
                raise ServiceOwnershipError(
                    "another service instance owns this configured device"
                )
            self._owners.add(self._owner_key)
        self._state = ServiceState.STARTING
        try:
            self._shared.start_observation(
                duration=self.config.observation_duration,
                on_event=self._on_observation_event,
            )
            self._state = ServiceState.RUNNING
            self._publish(EventKind.SERVICE, {"state": self._state.value})
            self._publish(EventKind.CONNECTION, {
                "connected": self._shared.snapshot().connected,
                "generation": self._shared.snapshot().generation,
            })
        except BaseException as exc:
            self._state = ServiceState.ERROR
            self._last_error = f"{type(exc).__name__}: {exc}"
            with self._owners_lock:
                self._owners.discard(self._owner_key)
            self._publish(EventKind.ERROR, {"error": self._last_error})
            raise

    def shutdown(self, *, timeout: float = 10.0):
        if self._state == ServiceState.STOPPED:
            return
        acquired = self._operation_lock.acquire(timeout=timeout)
        if not acquired:
            raise ServiceBusy("could not acquire service slot for shutdown")
        try:
            self._state = ServiceState.STOPPING
            self._publish(EventKind.SERVICE, {"state": self._state.value})
            try:
                self._shared.close(timeout=timeout)
            except BaseException as exc:
                self._state = ServiceState.ERROR
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._publish(EventKind.ERROR, {"error": self._last_error})
                raise
            else:
                self._state = ServiceState.STOPPED
                self._publish(EventKind.SERVICE, {"state": self._state.value})
        finally:
            with self._owners_lock:
                self._owners.discard(self._owner_key)
            self._close_subscriptions()
            self._operation_lock.release()

    def close(self, *, timeout: float = 10.0):
        return self.shutdown(timeout=timeout)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.shutdown()
        return False

    def _require_running(self):
        if self._state != ServiceState.RUNNING:
            raise ServiceNotRunning(f"service is {self._state.value}")

    # --- status / observation -----------------------------------------

    def status(self) -> ServiceStatus:
        snapshot = self._shared.snapshot()
        revision, pending, blocking, _, _ = self._journal()
        return ServiceStatus(
            state=self._state,
            device=self.config.device,
            connected=snapshot.connected,
            generation=snapshot.generation,
            observation_active=snapshot.connected and (
                snapshot.reader_active or snapshot.suspended
            ),
            observation_suspended=snapshot.suspended,
            busy=self._operation_lock.locked(),
            blocking_uncertainty=blocking,
            pending_commit=pending,
            journal_revision=revision,
            last_error=self._last_error,
            journal_available=revision is not None,
        )

    def now_playing(self) -> NowPlaying:
        return _now_playing(self._observation_store.snapshot())

    def uncertainty(self) -> UncertaintyReport:
        revision, pending, blocking, summaries, pending_intent = self._journal()
        if revision is None:
            return UncertaintyReport(
                available=False, revision=None, pending_commit=False,
                blocking=(), error=self._last_error or "journal unavailable",
            )
        return UncertaintyReport(
            available=True, revision=revision, pending_commit=pending,
            blocking=summaries if blocking else (),
            pending=pending_intent,
        )

    @property
    def last_command(self) -> Optional[CommandResult]:
        return self._last_command

    def command_outcome(self, request_id: str) -> Optional[DurableCommandOutcome]:
        """Return the durable outcome for a request ID without retransmitting.

        The lookup is read-only and reads the same authoritative journal used by
        command execution.  It never opens a device session or sends a frame.
        """
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("request_id must be a nonempty string")
        try:
            store = DurableUncertaintyStore(
                self.config.journal_path, scope=self.config.scope,
                clock=self.clock, wall_clock=self.wall_clock,
            )
            store.open()
            try:
                ledger = store.load_ledger()
                revision = store.revision
                pending = store.has_pending_commit
                intent = next(
                    (row for row in ledger.snapshot()
                     if row.request_id == request_id),
                    None,
                )
                if intent is None:
                    return None
                return DurableCommandOutcome(
                    request_id=request_id,
                    intent_id=intent.intent_id,
                    description=intent.description,
                    state=_command_state_from_intent(intent),
                    generation=intent.generation,
                    transmission_possible=intent.attempt_count == 1,
                    device_confirmed=intent.state == IntentState.CONFIRMED,
                    durable=intent.durable,
                    reason=intent.failure_reason,
                    created_at=intent.created_wall,
                    finished_at=intent.reconciled_wall or intent.sent_wall,
                    journal_revision=revision,
                    pending_commit=pending,
                )
            finally:
                store.close()
        except StoreLockedError as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            raise ServiceJournalBusy(
                "the durable journal is busy; retry after the current "
                "reader or writer releases it"
            ) from exc
        except BaseException as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            raise ServiceUnavailable("durable journal is unavailable") from exc

    def capabilities(self) -> Capabilities:
        return Capabilities(
            shared_session=True,
            one_shot_fallback=True,
            operations=(
                Capability("observe", ValidationLevel.PHYSICAL,
                           "attached observation and restoration validated"),
                Capability("pause", ValidationLevel.PHYSICAL,
                           "shared-session pause validated"),
                Capability("play", ValidationLevel.PHYSICAL,
                           "shared-session resume validated"),
                Capability("next", ValidationLevel.OFFLINE,
                           "shared-session next is offline-tested only"),
                Capability("previous", ValidationLevel.OFFLINE,
                           "shared-session previous is offline-tested only"),
                Capability("seek", ValidationLevel.PHYSICAL,
                           "shared-session seek validated during playback"),
                Capability("select", ValidationLevel.OFFLINE,
                           "shared-session selection is offline-tested only"),
            ),
            library=Capability(
                "library", ValidationLevel.OFFLINE,
                "read-only library borrow is offline-tested; one-shot is live-validated",
            ),
            events=True,
        )

    # --- explicit uncertainty recovery ---------------------------------

    RECONCILIATION_NOTE_MAX = 500
    _RECONCILABLE_STATES = frozenset({
        IntentState.TRANSMISSION_POSSIBLE,
        IntentState.AWAITING_CONFIRMATION,
        IntentState.UNCERTAIN,
    })

    def reconcile_uncertainty(self, intent_id: str, decision, *,
                              note: str) -> ReconciliationResult:
        """Record an operator decision for one blocking write, then resync.

        This is the explicit recovery path after an uncertain playback outcome.
        The caller (the owner) must have inspected the device first; the
        decision and a mandatory note are committed to the durable journal with
        the same staged-commit protocol as device outcomes.  It never opens a
        device session, never sends or replays a playback command, and never
        guesses which intent to clear: the named intent must be a currently
        blocking playback write.  A pending commit marker is refused.

        Resync is read-only: if no blocking uncertainty remains and the
        attached observation was left suspended by the uncertain command, the
        passive observation reader is resumed on the same connection.

        The session-level write guard is deliberately preserved: a connection
        that carried an uncertain write never accepts another write.  When
        this service's current connection carried such a write the result
        reports ``reconnect_required``; the owner must disconnect and connect
        (a new session) before the next playback write.
        """
        if not isinstance(intent_id, str) or not intent_id:
            raise ValueError("intent_id must be a nonempty string")
        try:
            decision = ReconciliationDecision(decision)
        except ValueError as exc:
            choices = ", ".join(d.value for d in ReconciliationDecision)
            raise ValueError(f"decision must be one of: {choices}") from exc
        if not isinstance(note, str) or not note.strip():
            raise ValueError("a reconciliation note is required")
        note = note.strip()
        if len(note) > self.RECONCILIATION_NOTE_MAX:
            raise ValueError(
                f"note must be at most {self.RECONCILIATION_NOTE_MAX} characters"
            )
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        try:
            store = DurableUncertaintyStore(
                self.config.journal_path, scope=self.config.scope,
                clock=self.clock, wall_clock=self.wall_clock,
                lock_timeout=WRITER_LOCK_TIMEOUT, lock_poll=WRITER_LOCK_POLL,
            )
            try:
                store.open()
            except StoreLockedError as exc:
                raise self._translate(exc) from exc
            except BaseException as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise ServiceUnavailable("durable journal is unavailable") from exc
            try:
                if store.has_pending_commit:
                    raise ServiceReconciliationRefused(
                        "the journal has a pending outcome commit; it cannot "
                        "be attributed to an operator decision"
                    )
                ledger = store.load_ledger()
                try:
                    intent = ledger.get_intent(intent_id)
                except KeyError as exc:
                    raise ServiceReconciliationRefused(
                        "no journal intent has this intent_id"
                    ) from exc
                if (intent.kind.value != "playback_write"
                        or intent.state not in self._RECONCILABLE_STATES):
                    raise ServiceReconciliationRefused(
                        f"intent is {intent.state.value}, not a blocking "
                        "playback write"
                    )
                reconciled = ledger.reconcile(intent_id, decision, note=note)
                try:
                    store.record_outcome(
                        reconciled, expected_revision=store.revision,
                    )
                except BaseException as exc:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    raise ServiceUnavailable(
                        "the reconciliation could not be committed; the "
                        "write remains blocking"
                    ) from exc
                ledger.mark_durable(intent_id)
                revision = store.revision
                still_blocking = ledger.has_blocking_uncertainty()
            finally:
                store.close()

            restored, restore_error, reconnect_required = self._resync(
                still_blocking,
            )
            self._publish(EventKind.UNCERTAINTY, {
                "intent_id": intent_id,
                "request_id": intent.request_id,
                "state": IntentState.RECONCILED.value,
                "decision": decision.value,
                "blocking_uncertainty": still_blocking,
                "observation_restored": restored,
                "reconnect_required": reconnect_required,
            })
            return ReconciliationResult(
                intent_id=intent_id,
                request_id=intent.request_id,
                description=intent.description,
                decision=decision,
                note=note,
                journal_revision=revision,
                blocking_uncertainty=still_blocking,
                observation_restored=restored,
                reconnect_required=reconnect_required,
                restore_error=restore_error,
            )
        finally:
            self._operation_lock.release()

    def recover_pending_commit(self, intent_id: str) -> PendingCommitRecovery:
        """Finish one interrupted durable commit of an already-resolved outcome.

        A pending commit marker means a confirmed or reconciled outcome was
        being made durable when the process stopped.  The outcome itself is
        already decided; this re-runs the staged commit for that same state
        (``DurableUncertaintyStore.recover_pending_commit``).  It never opens
        a device session, never changes the decided state and never sends or
        replays a command.  ``intent_id`` must name the pending intent shown
        by ``uncertainty().pending`` so a stale request cannot apply.
        """
        if not isinstance(intent_id, str) or not intent_id:
            raise ValueError("intent_id must be a nonempty string")
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        try:
            store = DurableUncertaintyStore(
                self.config.journal_path, scope=self.config.scope,
                clock=self.clock, wall_clock=self.wall_clock,
                lock_timeout=WRITER_LOCK_TIMEOUT, lock_poll=WRITER_LOCK_POLL,
            )
            try:
                store.open()
            except StoreLockedError as exc:
                raise self._translate(exc) from exc
            except BaseException as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise ServiceUnavailable("durable journal is unavailable") from exc
            try:
                if not store.has_pending_commit:
                    raise ServiceReconciliationRefused(
                        "the journal has no pending outcome commit"
                    )
                ledger = store.load_ledger()
                pending = [
                    i for i in ledger.snapshot()
                    if i.state in (IntentState.CONFIRMED,
                                   IntentState.RECONCILED)
                    and i.durable is False
                ]
                if [i.intent_id for i in pending] != [intent_id]:
                    raise ServiceReconciliationRefused(
                        "intent_id does not match the pending outcome commit"
                    )
                try:
                    intent = store.recover_pending_commit(
                        expected_revision=store.revision,
                    )
                except BaseException as exc:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    raise ServiceUnavailable(
                        "the pending commit could not be completed; it "
                        "remains blocking"
                    ) from exc
                ledger = store.load_ledger()
                revision = store.revision
                still_blocking = (
                    ledger.has_blocking_uncertainty()
                    or store.has_pending_commit
                )
            finally:
                store.close()

            restored, restore_error, reconnect_required = self._resync(
                still_blocking,
            )
            self._publish(EventKind.UNCERTAINTY, {
                "intent_id": intent.intent_id,
                "request_id": intent.request_id,
                "state": intent.state.value,
                "pending_commit_recovered": True,
                "blocking_uncertainty": still_blocking,
                "observation_restored": restored,
                "reconnect_required": reconnect_required,
            })
            return PendingCommitRecovery(
                intent_id=intent.intent_id,
                request_id=intent.request_id,
                description=intent.description,
                state=intent.state.value,
                journal_revision=revision,
                blocking_uncertainty=still_blocking,
                observation_restored=restored,
                reconnect_required=reconnect_required,
                restore_error=restore_error,
            )
        finally:
            self._operation_lock.release()

    def _resync(self, still_blocking: bool):
        """Read-only resync after a journal-only recovery step."""
        restored, restore_error = False, None
        snapshot = self._shared.snapshot()
        reconnect_required = bool(
            snapshot.connected and self._connection_write_uncertain
        )
        if (not still_blocking and self._state == ServiceState.RUNNING
                and snapshot.connected and snapshot.suspended):
            restored, restore_error = self._restore_safely()
        return restored, restore_error, reconnect_required

    # --- events --------------------------------------------------------

    def subscribe(self, *, max_buffer: Optional[int] = None) -> EventSubscription:
        size = self.config.event_buffer if max_buffer is None else max_buffer
        if type(size) is not int or not 1 <= size <= 10000:
            raise ValueError("max_buffer must be between 1 and 10000")
        subscription = EventSubscription(self, size)
        with self._events_lock:
            self._subscriptions.add(subscription)
        return subscription

    def _unsubscribe(self, subscription: EventSubscription):
        with self._events_lock:
            self._subscriptions.discard(subscription)

    def _close_subscriptions(self):
        with self._events_lock:
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            subscription.close()

    def _publish(self, kind: EventKind, data: Mapping[str, Any]):
        with self._events_lock:
            self._event_sequence += 1
            event = ServiceEvent(
                sequence=self._event_sequence,
                kind=kind,
                at=self.clock(),
                wall_at=self.wall_clock(),
                data=dict(data),
            )
            subscriptions = list(self._subscriptions)
        for subscription in subscriptions:
            subscription._offer(event)

    def _on_observation_event(self, event: Mapping[str, Any]):
        self._publish(EventKind.PLAYBACK, dict(event))

    # --- commands ------------------------------------------------------

    def play(self, *, request_id: Optional[str] = None) -> CommandResult:
        return self._run_command(
            ToggleIntent(request_id=request_id, require_paused=True), "play",
        )

    def pause(self, *, request_id: Optional[str] = None) -> CommandResult:
        return self._run_command(
            ToggleIntent(request_id=request_id, require_playing=True), "pause",
        )

    def next_track(self, *, request_id: Optional[str] = None) -> CommandResult:
        return self._run_command(NextIntent(request_id=request_id), "next")

    def previous_track(self, *, request_id: Optional[str] = None) -> CommandResult:
        return self._run_command(
            PreviousIntent(request_id=request_id), "previous",
        )

    def seek(self, position_ms: int, *, request_id: Optional[str] = None,
             require_pre_seek_progress: bool = False,
             pre_seek_margin_ms: int = 10000,
             expected_track_id: Optional[int] = None) -> CommandResult:
        return self._run_command(
            SeekIntent(
                position_ms=position_ms,
                request_id=request_id,
                require_pre_seek_progress=require_pre_seek_progress,
                pre_seek_margin_ms=pre_seek_margin_ms,
                expected_track_id=expected_track_id,
            ),
            "seek",
        )

    def select_track(self, request: SelectionRequest) -> CommandResult:
        if not isinstance(request, SelectionRequest):
            raise ValueError("A SelectionRequest is required")
        return self._run_command(
            SelectTrackIntent(
                context=request.context,
                position=request.position,
                expected_title=request.expected_title,
                context_name=request.context_name,
                expected_id=request.expected_id,
                expected_total=request.expected_total,
                fast=request.fast,
                fallback_to_full=request.fallback_to_full,
                reject_current_track=request.reject_current_track,
                readiness_timeout=request.readiness_timeout,
                listing_deadline=request.listing_deadline,
                page_delay=request.page_delay,
                allow_cold_start=request.allow_cold_start,
                context_name_verified=request.context_name_verified,
                request_id=request.request_id,
            ),
            "select",
        )

    def warm_storage(self, *, readiness_timeout: float = 8.0,
                     poll_interval: float = 0.5) -> dict:
        """Establish LOCAL USB storage readiness on the attached session.

        Read-only: it issues only the established root/settings/list requests,
        never a playback command. The passive observation reader is suspended
        and restored within the existing session lifecycle, so no competing
        SR11 session is created. Intended to run after an explicit Connect so
        the first selection does not pay the USB initialisation delay.
        """
        if not 0 < readiness_timeout <= 60 or not 0 < poll_interval <= 5:
            raise ValueError("Invalid readiness timeout or poll interval")
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        try:
            self._require_running()
            snapshot = self._shared.snapshot()
            if not snapshot.connected:
                raise ServiceUnavailable("device session is not connected")
            if not snapshot.suspended:
                self._shared.suspend_observation()
            restored = False
            restore_error = None
            try:
                readiness = self._shared.read_only(
                    lambda session: session.ensure_ready(
                        readiness_timeout=readiness_timeout,
                        poll_interval=poll_interval,
                    )
                )
            finally:
                restored, restore_error = self._restore_safely()
            result = dict(readiness)
            result["observation_restored"] = restored
            result["restore_error"] = restore_error
            self._publish(EventKind.CONNECTION, {
                "connected": True,
                "generation": self._shared.snapshot().generation,
                "storage_ready": bool(result.get("ready")),
            })
            return result
        except BaseException as exc:
            if isinstance(exc, (SharedSessionError, ConnectionError, TimeoutError)):
                self._last_error = f"{type(exc).__name__}: {exc}"
            raise self._translate(exc) from exc
        finally:
            self._operation_lock.release()

    def refresh_now_playing(self) -> NowPlaying:
        """Ask the SR11 what it is playing now and return the result.

        Read-only: one ``0202`` status request on the attached session, never
        a playback command. The SR11 reports a track only when it changes, so
        the observed identity goes stale during a song although it is right.
        """
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        try:
            self._require_running()
            snapshot = self._shared.snapshot()
            if not snapshot.connected:
                raise ServiceUnavailable("device session is not connected")
            if not snapshot.suspended:
                self._shared.suspend_observation()
            try:
                self._shared.read_only(lambda session: session.status())
            finally:
                self._restore_safely()
            return self.now_playing()
        except BaseException as exc:
            if isinstance(exc, (SharedSessionError, ConnectionError, TimeoutError)):
                self._last_error = f"{type(exc).__name__}: {exc}"
            raise self._translate(exc) from exc
        finally:
            self._operation_lock.release()

    def _run_command(self, intent, operation: str) -> CommandResult:
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        submitted = False
        try:
            self._require_running()
            if not self._shared.snapshot().connected:
                raise ServiceUnavailable("device session is not connected")
            intent = self._with_request_id(intent)
            if not self._shared.snapshot().suspended:
                self._shared.suspend_observation()
            submitted = True
            outcome = self._shared.command(intent)
            if outcome.state not in (
                CommandState.CONFIRMED,
                CommandState.REJECTED_BEFORE_TRANSMISSION,
                CommandState.CANCELLED_BEFORE_TRANSMISSION,
            ):
                self._connection_write_uncertain = True
            result = self._command_result(outcome, operation)
            restored = False
            restore_error = None
            if outcome.state != CommandState.UNCERTAIN and self._should_restore(outcome):
                restored, restore_error = self._restore_safely()
            elif outcome.state == CommandState.UNCERTAIN:
                self._publish(EventKind.UNCERTAINTY, {
                    "intent_id": outcome.intent_id,
                    "request_id": outcome.request_id,
                    "state": outcome.state.value,
                })
            result = replace(
                result,
                observation_restored=restored,
                restore_error=restore_error,
                now_playing=self.now_playing(),
            )
            self._last_command = result
            self._publish(EventKind.COMMAND, {
                "request_id": result.request_id,
                "intent_id": result.intent_id,
                "operation": result.operation,
                "state": result.state.value,
                "durable": result.durable,
                "device_confirmed": result.device_confirmed,
                "effect": result.effect,
                "observation_restored": result.observation_restored,
            })
            return result
        except BaseException as exc:
            if submitted and not isinstance(exc, (
                    DuplicateIntentError, SharedSessionBlocked,
                    SharedSessionCancelled, SharedSessionBusy,
                    StoreLockedError)):
                self._connection_write_uncertain = True
            # The journal is opened before anything can be sent, so a lock
            # failure is a clean refusal: keep following the device.
            if isinstance(exc, (DuplicateIntentError, SharedSessionBlocked,
                                SharedSessionCancelled, StoreLockedError)):
                self._restore_safely()
            elif isinstance(exc, (SharedSessionError, ConnectionError, TimeoutError)):
                self._last_error = f"{type(exc).__name__}: {exc}"
            raise self._translate(exc) from exc
        finally:
            self._operation_lock.release()

    def _with_request_id(self, intent):
        request_id = getattr(intent, "request_id", None)
        if request_id is None:
            request_id = uuid.uuid4().hex
        elif not isinstance(request_id, str) or not request_id:
            raise ValueError("request_id must be a nonempty string")
        return replace(intent, request_id=request_id)

    def _should_restore(self, outcome: CommandOutcome) -> bool:
        if self.config.observation_policy == ObservationPolicy.NEVER:
            return False
        if outcome.state == CommandState.CONFIRMED:
            return outcome.durable is True
        return outcome.state in (
            CommandState.REJECTED_BEFORE_TRANSMISSION,
            CommandState.CANCELLED_BEFORE_TRANSMISSION,
        )

    def _restore_safely(self):
        if self.config.observation_policy == ObservationPolicy.NEVER:
            return False, None
        snapshot = self._shared.snapshot()
        if not snapshot.connected or not snapshot.attached:
            return False, "attached session is no longer available"
        try:
            self._shared.resume_observation(
                duration=self.config.observation_duration,
                on_event=self._on_observation_event,
            )
            return True, None
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"
            self._last_error = error
            return False, error

    def _command_result(self, outcome: CommandOutcome, operation: str) -> CommandResult:
        result = outcome.result if isinstance(outcome.result, dict) else {}
        return CommandResult(
            request_id=outcome.request_id or "",
            intent_id=outcome.intent_id,
            operation=operation,
            state=outcome.state,
            generation=outcome.generation,
            transmission_possible=outcome.transmission_possible,
            device_confirmed=outcome.device_confirmed,
            durable=outcome.durable,
            effect=result.get("effect"),
            reason=outcome.reason,
            started_at=outcome.started_at,
            finished_at=outcome.finished_at,
            observation_restored=False,
            restore_error=None,
            now_playing=self.now_playing(),
        )

    # --- library -------------------------------------------------------

    def library(self, request: LibraryRequest, *,
                cancel=None) -> LibraryResult:
        if not isinstance(request, LibraryRequest):
            raise ValueError("A LibraryRequest is required")
        if cancel is not None and not hasattr(cancel, "is_set"):
            raise ValueError("cancel must provide is_set()")
        if cancel is not None and cancel.is_set():
            return self._empty_library(request, cancelled=True)
        if not self._operation_lock.acquire(blocking=False):
            raise ServiceBusy("another service operation is active")
        try:
            self._require_running()
            snapshot = self._shared.snapshot()
            if not snapshot.connected:
                raise ServiceUnavailable("device session is not connected")
            already_suspended = snapshot.suspended
            if not already_suspended:
                self._shared.suspend_observation()
            try:
                paged = self._shared.read_only(
                    lambda session: self._invoke_library(
                        session, request, cancel,
                    ),
                    cancel=cancel,
                )
            except BaseException as exc:
                if not already_suspended:
                    self._restore_safely()
                raise self._translate(exc) from exc
            restored, restore_error = (
                (False, None) if already_suspended
                else self._restore_safely()
            )
            result = self._library_result(
                request, paged, restored, restore_error,
            )
            self._publish(EventKind.LIBRARY, {
                "kind": request.kind.value,
                "complete": result.complete,
                "cancelled": result.cancelled,
                "retrieved_count": result.retrieved_count,
                "reported_total": result.reported_total,
                "reason": result.reason,
            })
            return result
        finally:
            self._operation_lock.release()

    def library_all_songs(self, *, cancel=None) -> LibraryResult:
        return self.library(LibraryRequest(LibraryKind.ALL_SONGS), cancel=cancel)

    def library_artists(self, *, cancel=None) -> LibraryResult:
        return self.library(LibraryRequest(LibraryKind.ARTISTS), cancel=cancel)

    def library_albums(self, *, cancel=None) -> LibraryResult:
        return self.library(LibraryRequest(LibraryKind.ALBUMS), cancel=cancel)

    def library_genres(self, *, cancel=None) -> LibraryResult:
        return self.library(LibraryRequest(LibraryKind.GENRES), cancel=cancel)

    def library_artist_tracks(self, artist: str, *, cancel=None) -> LibraryResult:
        return self.library(
            LibraryRequest(LibraryKind.ARTIST_TRACKS, name=artist), cancel=cancel,
        )

    def library_album_tracks(self, album: str, *, cancel=None) -> LibraryResult:
        return self.library(
            LibraryRequest(LibraryKind.ALBUM_TRACKS, name=album), cancel=cancel,
        )

    def library_genre_tracks(self, genre: str, *, cancel=None) -> LibraryResult:
        return self.library(
            LibraryRequest(LibraryKind.GENRE_TRACKS, name=genre), cancel=cancel,
        )

    def _invoke_library(self, session, request: LibraryRequest, cancel):
        cancel_fn = (lambda: cancel.is_set()) if cancel is not None else None
        kwargs = dict(
            deadline_seconds=request.deadline_seconds,
            page_delay=request.page_delay,
            max_pages=request.max_pages,
            cancel=cancel_fn,
            progress=lambda retrieved, total, pages: self._publish(
                EventKind.LIBRARY, {
                    "kind": request.kind.value,
                    "retrieved_count": retrieved,
                    "reported_total": total,
                    "pages": pages,
                },
            ),
        )
        if request.kind == LibraryKind.ALL_SONGS:
            return session.all_songs(**kwargs)
        if request.kind == LibraryKind.ARTISTS:
            return session.artist_list(**kwargs)
        if request.kind == LibraryKind.ALBUMS:
            return session.albums(**kwargs)
        if request.kind == LibraryKind.GENRES:
            return session.genres(**kwargs)
        if request.kind == LibraryKind.ARTIST_TRACKS:
            return session.artist_tracks(self._require_name(request), **kwargs)
        if request.kind == LibraryKind.ALBUM_TRACKS:
            return session.album_tracks(self._require_name(request), **kwargs)
        if request.kind == LibraryKind.GENRE_TRACKS:
            return session.genre_tracks(self._require_name(request), **kwargs)
        raise ValueError("Unsupported library kind")

    @staticmethod
    def _require_name(request: LibraryRequest) -> str:
        if not isinstance(request.name, str) or not request.name:
            raise ValueError(f"{request.kind.value} requires a name")
        return request.name

    @staticmethod
    def _library_result(request, paged: PaginationResult, restored,
                        restore_error) -> LibraryResult:
        return LibraryResult(
            kind=request.kind,
            rows=paged.rows,
            reported_total=paged.reported_total,
            retrieved_count=paged.retrieved_count,
            pages=paged.pages,
            complete=paged.complete,
            reason=paged.reason,
            cancelled=paged.reason == "cancelled",
            diagnostics=paged.diagnostics,
            observation_restored=restored,
            restore_error=restore_error,
        )

    @staticmethod
    def _empty_library(request, *, cancelled: bool) -> LibraryResult:
        return LibraryResult(
            kind=request.kind,
            rows=(),
            reported_total=None,
            retrieved_count=0,
            pages=0,
            complete=False,
            reason="cancelled" if cancelled else "empty",
            cancelled=cancelled,
            diagnostics=None,
            observation_restored=False,
            restore_error=None,
        )

    # --- journal -------------------------------------------------------

    def _journal_signature(self):
        """Changes whenever the journal file or its folder's access does.

        Every journal write replaces the file, so an unchanged signature means
        unchanged contents.
        """
        path = self.config.journal_path
        try:
            info = os.lstat(path)
            folder = os.stat(path.parent)
        except OSError:
            return None
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns, folder.st_mode)

    def _journal(self):
        # Asked several times a second: the file is only read and checked
        # again after it has changed.
        signature = self._journal_signature()
        known = self._journal_read
        if known is not None and signature is not None and known[0] == signature:
            return known[1]
        self._journal_read = None
        try:
            store = DurableUncertaintyStore(
                self.config.journal_path, scope=self.config.scope,
                clock=self.clock, wall_clock=self.wall_clock,
            )
            store.open()
            try:
                ledger = store.load_ledger()
                intents = ledger.snapshot()
                summaries = tuple(
                    _command_summary(i) for i in intents
                    if i.kind.value == "playback_write"
                    and i.state in (
                        IntentState.CREATED, IntentState.TRANSMISSION_POSSIBLE,
                        IntentState.AWAITING_CONFIRMATION, IntentState.UNCERTAIN,
                    )
                )
                pending_intent = None
                if store.has_pending_commit:
                    pending_intent = next((
                        _command_summary(i) for i in intents
                        if i.state in (IntentState.CONFIRMED,
                                       IntentState.RECONCILED)
                        and i.durable is False
                    ), None)
                result = (
                    store.revision,
                    store.has_pending_commit,
                    ledger.has_blocking_uncertainty(),
                    summaries,
                    pending_intent,
                )
                # Still holding the lock, so no command can write in between.
                if signature is not None \
                        and self._journal_signature() == signature:
                    self._journal_read = (signature, result)
                return result
            finally:
                store.close()
        except BaseException as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return None, False, False, (), None

    def _translate(self, exc: BaseException) -> ServiceError:
        if isinstance(exc, ServiceError):
            return exc
        if isinstance(exc, DuplicateIntentError):
            return DuplicateRequestError(str(exc))
        if isinstance(exc, SharedSessionBlocked):
            return ServiceUncertaintyBlocked(str(exc))
        if isinstance(exc, SharedSessionCancelled):
            return ServiceCancelled(str(exc))
        if isinstance(exc, SharedSessionBusy):
            return ServiceBusy(str(exc))
        if isinstance(exc, StoreLockedError):
            return ServiceJournalBusy(
                "the durable journal is busy; retry after the current "
                "reader or writer releases it"
            )
        if isinstance(exc, (SharedSessionError, ConnectionError, TimeoutError)):
            return ServiceUnavailable(str(exc))
        return ServiceError(f"{type(exc).__name__}: {exc}")
