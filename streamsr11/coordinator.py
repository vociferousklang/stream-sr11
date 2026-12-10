"""Offline service-level playback command coordinator.

The coordinator is additive and is not used by the production CLI.  It owns no
socket itself: every device connection comes from a ``ConnectionSupervisor``,
which remains the single connection owner.  It accepts typed playback intents,
serialises coordinator-managed playback operations, binds the actual
``LocalSession`` write boundary to the uncertainty ledger, and publishes
structured outcomes.

One coordinator-managed playback operation is allowed per device.  Competing
submissions are rejected before connection/transmission rather than queued.
"""
from dataclasses import dataclass, replace
from enum import Enum
import threading
import time
from typing import Callable, Dict, Optional, Tuple, Union
import uuid

from .connection import ConnectionCancelled
from .library import BrowseContext
from .observation import PlaybackObservationStore, PlaybackSnapshot
from .uncertainty import (
    CommandIntent,
    CommandKind,
    CommandUncertaintyLedger,
    IntentState,
    NullUncertaintyPersistence,
    ReconciliationDecision,
    TransmissionRecord,
    UncertaintyPersistence,
)


class PlaybackIntentKind(str, Enum):
    SELECT = "select"
    TOGGLE = "toggle"
    NEXT = "next"
    PREVIOUS = "previous"
    SEEK = "seek"


class CommandState(str, Enum):
    VALIDATION_PENDING = "validation_pending"
    REJECTED_BEFORE_TRANSMISSION = "rejected_before_transmission"
    CANCELLED_BEFORE_TRANSMISSION = "cancelled_before_transmission"
    TRANSMISSION_POSSIBLE = "transmission_possible"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CONFIRMED = "confirmed"
    UNCERTAIN = "uncertain"
    RECONCILED = "reconciled"


class DuplicateIntentError(RuntimeError):
    """A request identifier was already submitted; no second write is allowed."""


class CoordinatorBusy(RuntimeError):
    """Another coordinator-managed operation currently owns the device slot."""


class CoordinatorCancelled(RuntimeError):
    """The operation was cancelled before the playback write boundary."""


class CoordinatorPersistenceError(RuntimeError):
    """A durable record could not be committed before transmission."""


@dataclass(frozen=True)
class SelectTrackIntent:
    context: BrowseContext
    position: int
    expected_title: str
    context_name: Optional[str] = None
    expected_id: Optional[int] = None
    expected_total: Optional[int] = None
    fast: bool = False
    fallback_to_full: bool = False
    readiness_timeout: float = 20.0
    listing_deadline: float = 120.0
    page_delay: float = 0.05
    reject_current_track: bool = False
    allow_cold_start: bool = False
    # True only when the caller's published catalogue lists this exact album
    # name once. Skips the full live album listing, nothing else.
    context_name_verified: bool = False
    request_id: Optional[str] = None


@dataclass(frozen=True)
class ToggleIntent:
    request_id: Optional[str] = None
    require_playing: bool = False
    require_paused: bool = False


@dataclass(frozen=True)
class NextIntent:
    request_id: Optional[str] = None


@dataclass(frozen=True)
class PreviousIntent:
    request_id: Optional[str] = None


@dataclass(frozen=True)
class SeekIntent:
    position_ms: int
    request_id: Optional[str] = None
    require_pre_seek_progress: bool = False
    pre_seek_margin_ms: int = 10000
    expected_track_id: Optional[int] = None


PlaybackIntent = Union[
    SelectTrackIntent, ToggleIntent, NextIntent, PreviousIntent, SeekIntent,
]
_INTENT_TYPES = (SelectTrackIntent, ToggleIntent, NextIntent, PreviousIntent, SeekIntent)


@dataclass(frozen=True)
class CommandOutcome:
    intent_id: str
    request_id: Optional[str]
    kind: Optional[PlaybackIntentKind]
    state: CommandState
    transmission_possible: bool
    generation: Optional[int]
    started_at: float
    finished_at: Optional[float]
    reason: Optional[str] = None
    result: Optional[object] = None
    uncertainty: Optional[CommandIntent] = None
    observation: Optional[PlaybackSnapshot] = None
    device_confirmed: bool = False
    durable: Optional[bool] = None
    persistence_error: Optional[str] = None
    observation_error: Optional[str] = None


def _intent_kind(intent: PlaybackIntent) -> PlaybackIntentKind:
    if isinstance(intent, SelectTrackIntent):
        return PlaybackIntentKind.SELECT
    if isinstance(intent, ToggleIntent):
        return PlaybackIntentKind.TOGGLE
    if isinstance(intent, NextIntent):
        return PlaybackIntentKind.NEXT
    if isinstance(intent, PreviousIntent):
        return PlaybackIntentKind.PREVIOUS
    if isinstance(intent, SeekIntent):
        return PlaybackIntentKind.SEEK
    raise TypeError('Unsupported playback intent type')


def _intent_description(intent: PlaybackIntent) -> str:
    kind = _intent_kind(intent)
    if kind == PlaybackIntentKind.SELECT:
        context = intent.context.value if isinstance(intent.context, BrowseContext) else repr(intent.context)
        return f"select {context} position {intent.position}"
    if kind == PlaybackIntentKind.SEEK:
        return f"seek {intent.position_ms} ms"
    return kind.value


def _kind_from_description(description: str) -> Optional[PlaybackIntentKind]:
    if description.startswith('select '):
        return PlaybackIntentKind.SELECT
    if description.startswith('seek '):
        return PlaybackIntentKind.SEEK
    for kind in (PlaybackIntentKind.TOGGLE, PlaybackIntentKind.NEXT,
                 PlaybackIntentKind.PREVIOUS):
        if description == kind.value:
            return kind
    return None


def _state_from_intent(intent: CommandIntent) -> CommandState:
    return {
        IntentState.CREATED: CommandState.VALIDATION_PENDING,
        IntentState.REJECTED_BEFORE_SEND: CommandState.REJECTED_BEFORE_TRANSMISSION,
        IntentState.TRANSMISSION_POSSIBLE: CommandState.TRANSMISSION_POSSIBLE,
        IntentState.AWAITING_CONFIRMATION: CommandState.AWAITING_CONFIRMATION,
        IntentState.CONFIRMED: CommandState.CONFIRMED,
        IntentState.UNCERTAIN: CommandState.UNCERTAIN,
        IntentState.RECONCILED: CommandState.RECONCILED,
    }[intent.state]


def _outcome_from_intent(intent: CommandIntent) -> CommandOutcome:
    return CommandOutcome(
        intent_id=intent.intent_id,
        request_id=intent.request_id,
        kind=_kind_from_description(intent.description),
        state=_state_from_intent(intent),
        transmission_possible=intent.attempt_count == 1,
        generation=intent.generation,
        started_at=intent.created_wall if intent.created_wall is not None else 0.0,
        finished_at=intent.reconciled_wall or intent.sent_wall,
        reason=intent.failure_reason,
        device_confirmed=intent.state == IntentState.CONFIRMED,
        durable=intent.durable,
        uncertainty=intent,
    )


def _validate_intent(intent: PlaybackIntent):
    if not isinstance(intent, _INTENT_TYPES):
        raise TypeError('Unsupported playback intent type')
    request_id = getattr(intent, 'request_id', None)
    if request_id is not None and (not isinstance(request_id, str) or not request_id):
        raise ValueError('request_id must be a nonempty string when supplied')
    if isinstance(intent, SelectTrackIntent):
        if not isinstance(intent.context, BrowseContext):
            raise ValueError('Selection context must be a BrowseContext')
        if intent.context not in (
                BrowseContext.ALL_SONGS, BrowseContext.ARTIST_TRACKS,
                BrowseContext.ALBUM_TRACKS, BrowseContext.GENRE_TRACKS):
            raise ValueError('Unsupported selection context')
        if type(intent.position) is not int or not 0 <= intent.position <= 0xffff:
            raise ValueError('Selection position must be in the four-hex range')
        if not isinstance(intent.expected_title, str) or not intent.expected_title:
            raise ValueError('Expected title is required')
        if intent.expected_id is not None and (
                type(intent.expected_id) is not int or intent.expected_id < 0):
            raise ValueError('Expected ID must be a non-negative integer')
        if intent.expected_total is not None and (
                type(intent.expected_total) is not int or intent.expected_total < 0):
            raise ValueError('Expected total must be a non-negative integer')
        if type(intent.fast) is not bool or type(intent.fallback_to_full) is not bool:
            raise ValueError('fast and fallback_to_full must be booleans')
        if type(intent.reject_current_track) is not bool:
            raise ValueError('reject_current_track must be a boolean')
        if intent.fallback_to_full and not intent.fast:
            raise ValueError('fallback_to_full requires fast selection')
        if intent.fast and intent.expected_id is None:
            raise ValueError('Fast selection requires an expected ID')
        if intent.context == BrowseContext.ALL_SONGS:
            if intent.context_name is not None:
                raise ValueError('All Songs must not carry a context name')
        elif not isinstance(intent.context_name, str) or not intent.context_name:
            raise ValueError('Artist, album and genre selection require a context name')
        if type(intent.context_name_verified) is not bool:
            raise ValueError('context_name_verified must be a boolean')
        if intent.context_name_verified and (
                intent.context != BrowseContext.ALBUM_TRACKS or not intent.fast
                or intent.expected_total is None):
            raise ValueError(
                'context_name_verified requires fast album selection with an expected total'
            )
        if not 0 < intent.readiness_timeout <= 60:
            raise ValueError('Invalid readiness timeout')
        if not 0 < intent.listing_deadline <= 600:
            raise ValueError('Invalid listing deadline')
        if not 0 <= intent.page_delay <= 5:
            raise ValueError('Invalid page delay')
    elif isinstance(intent, SeekIntent):
        if type(intent.position_ms) is not int or not 0 <= intent.position_ms <= 0xffffffff:
            raise ValueError('Seek requires an unsigned 32-bit millisecond position')
        if type(intent.require_pre_seek_progress) is not bool:
            raise ValueError('require_pre_seek_progress must be a boolean')
        if (type(intent.pre_seek_margin_ms) is not int
                or intent.pre_seek_margin_ms < 0):
            raise ValueError('pre_seek_margin_ms must be a non-negative integer')
        if intent.expected_track_id is not None and (
                type(intent.expected_track_id) is not int
                or intent.expected_track_id < 0):
            raise ValueError('expected_track_id must be a non-negative integer')
    elif isinstance(intent, ToggleIntent):
        if type(intent.require_playing) is not bool:
            raise ValueError('require_playing must be a boolean')
        if type(intent.require_paused) is not bool:
            raise ValueError('require_paused must be a boolean')
        if intent.require_playing and intent.require_paused:
            raise ValueError('require_playing and require_paused are mutually exclusive')


class CommandCoordinator:
    """Serialises coordinator-managed playback writes over one supervisor."""

    def __init__(self, supervisor, *, ledger: Optional[CommandUncertaintyLedger] = None,
                 persistence: Optional[UncertaintyPersistence] = None,
                 observation: Optional[PlaybackObservationStore] = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 id_factory: Optional[Callable[[], str]] = None,
                 on_state: Optional[Callable[[CommandOutcome], None]] = None,
                 owns_store: bool = False):
        self._supervisor = supervisor
        self._clock = clock
        self._wall_clock = wall_clock
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._persistence = persistence or NullUncertaintyPersistence()
        self._owns_store = owns_store
        self._closed = False
        self._store_token = None
        self._observation = observation or PlaybackObservationStore(clock=clock)
        self._on_state = on_state
        self._operation_lock = threading.Lock()
        self._cancel = threading.Event()

        if self._persistence.requires_durable_outcome:
            if not getattr(self._persistence, 'is_open', False):
                raise ValueError('Durable persistence requires an open store')
            if getattr(self._persistence, 'scope', None) is None:
                raise ValueError('Durable persistence requires an explicit device profile scope')
            token = self._persistence.claim_coordinator()
            try:
                stored_ledger = self._persistence.load_ledger()
                if ledger is None:
                    ledger = stored_ledger
                else:
                    if ledger.export_state() != stored_ledger.export_state():
                        raise ValueError(
                            'Coordinator ledger does not match the authoritative journal'
                        )
                self._persistence.startup_barrier()
                self._store_token = token
            except BaseException:
                self._persistence.release_coordinator(token)
                raise
        self._ledger = ledger or CommandUncertaintyLedger(
            clock=clock, wall_clock=wall_clock, id_factory=self._id_factory,
        )
        self._request_intents: Dict[str, str] = {
            intent.request_id: intent.intent_id
            for intent in self._ledger.snapshot()
            if intent.request_id is not None
        }
        self._outcomes: Dict[str, CommandOutcome] = {}
        self._current: Optional[CommandOutcome] = None

    @classmethod
    def from_store(cls, supervisor, store, **kwargs):
        """Open/validate a durable store, restore its ledger and build a coordinator."""
        opened_here = not store.is_open
        if opened_here:
            store.open()
        try:
            return cls(supervisor, ledger=None, persistence=store,
                       owns_store=opened_here, **kwargs)
        except BaseException:
            if opened_here:
                store.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError('Coordinator is closed')

    def close(self):
        """Cancel and release the supervisor/store only after the active operation ends."""
        if self._closed:
            return
        self._cancel.set()
        try:
            self._supervisor.cancel()
        except Exception:
            pass
        with self._operation_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._supervisor.release()
            finally:
                token = self._store_token
                self._store_token = None
                try:
                    if token is not None:
                        self._persistence.release_coordinator(token)
                finally:
                    if self._owns_store:
                        self._persistence.close()

    @property
    def ledger(self) -> CommandUncertaintyLedger:
        return self._ledger

    @property
    def observation(self) -> PlaybackObservationStore:
        return self._observation

    @property
    def current_outcome(self) -> Optional[CommandOutcome]:
        return self._current

    @property
    def outcomes(self) -> Tuple[CommandOutcome, ...]:
        return tuple(self._outcomes.values())

    def outcome(self, intent_id: str) -> CommandOutcome:
        if intent_id in self._outcomes:
            return self._outcomes[intent_id]
        try:
            intent = self._ledger.get_intent(intent_id)
        except KeyError as exc:
            raise KeyError(f'Unknown command outcome: {intent_id}') from exc
        return _outcome_from_intent(intent)

    def cancel(self):
        """Cancel the current attempt and any future in-progress connection."""
        self._cancel.set()
        self._supervisor.cancel()

    def _publish(self, outcome: CommandOutcome):
        self._current = outcome
        self._outcomes[outcome.intent_id] = outcome
        if self._on_state is not None:
            try:
                self._on_state(outcome)
            except Exception:
                # A presentation callback must not alter command safety.
                pass

    def _transition(self, outcome: CommandOutcome, state: CommandState, **changes):
        updated = replace(outcome, state=state, **changes)
        self._publish(updated)
        return updated

    def _allocate_intent_id(self) -> str:
        for _ in range(8):
            candidate = self._id_factory()
            if (isinstance(candidate, str) and candidate
                    and candidate not in self._outcomes
                    and all(i.intent_id != candidate for i in self._ledger.snapshot())):
                return candidate
        raise RuntimeError('Could not allocate a unique intent ID')

    def submit(self, intent: PlaybackIntent) -> CommandOutcome:
        """Admit, reserve, execute and durably record exactly one playback intent.

        No write is queued.  Ownership is acquired before request-ID checks,
        intent allocation and the mandatory durable request reservation.
        """
        if not isinstance(intent, _INTENT_TYPES):
            raise TypeError('Unsupported playback intent type')
        self._ensure_open()
        if not self._operation_lock.acquire(blocking=False):
            raise CoordinatorBusy('another coordinator-managed operation is active')
        try:
            self._ensure_open()
            kind = _intent_kind(intent)
            request_id = getattr(intent, 'request_id', None)
            if request_id is not None:
                if not isinstance(request_id, str) or not request_id:
                    raise ValueError('request_id must be a nonempty string when supplied')
                if request_id in self._request_intents:
                    raise DuplicateIntentError(
                        f'Request {request_id!r} was already submitted as '
                        f'{self._request_intents[request_id]}'
                    )

            intent_id = self._allocate_intent_id()
            if request_id is not None:
                self._request_intents[request_id] = intent_id
            self._ledger.create_intent(
                CommandKind.PLAYBACK_WRITE, _intent_description(intent),
                intent_id=intent_id, request_id=request_id,
            )
            started = self._clock()
            outcome = CommandOutcome(
                intent_id=intent_id, request_id=request_id, kind=kind,
                state=CommandState.VALIDATION_PENDING, transmission_possible=False,
                generation=None, started_at=started, finished_at=None,
                uncertainty=self._ledger.get_intent(intent_id),
            )
            self._publish(outcome)

            # Durable request reservation must succeed before validation,
            # connection establishment or any possibility of transmission.
            reserved = self._record_outcome(outcome)
            if reserved.persistence_error:
                intent_state = self._ledger.mark_rejected_before_send(
                    intent_id,
                    f'request reservation failed: {reserved.persistence_error}',
                )
                rejected = self._transition(
                    outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                    finished_at=self._clock(),
                    reason=f'request reservation failed: {reserved.persistence_error}',
                    uncertainty=intent_state,
                    persistence_error=reserved.persistence_error,
                )
                return rejected
            outcome = reserved

            try:
                _validate_intent(intent)
            except Exception as exc:
                intent_state = self._ledger.mark_rejected_before_send(intent_id, str(exc))
                rejected = self._transition(
                    outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                    finished_at=self._clock(), reason=str(exc),
                    uncertainty=intent_state,
                )
                return self._record_outcome(rejected)

            return self._execute(outcome, intent)
        finally:
            self._operation_lock.release()

    def _execute(self, outcome: CommandOutcome, intent: PlaybackIntent) -> CommandOutcome:
        self._cancel.clear()
        self._supervisor.reset_cancellation()

        if self._ledger.has_blocking_uncertainty():
            reason = 'an earlier playback write remains uncertain; reconcile it first'
            intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
            rejected = self._transition(
                outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                finished_at=self._clock(), reason=reason,
                uncertainty=intent_state,
            )
            return self._record_outcome(rejected)

        try:
            connection = self._supervisor.connect()
        except ConnectionCancelled:
            reason = 'cancelled before connection'
            intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
            cancelled = self._transition(
                outcome, CommandState.CANCELLED_BEFORE_TRANSMISSION,
                finished_at=self._clock(), reason=reason,
                uncertainty=intent_state,
            )
            return self._record_outcome(cancelled)
        except Exception as exc:
            reason = f'connection failed before transmission: {exc}'
            intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
            rejected = self._transition(
                outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                finished_at=self._clock(), reason=reason,
                uncertainty=intent_state,
            )
            return self._record_outcome(rejected)

        generation = connection.generation
        self._ledger.note_connection_replaced(generation)
        self._observation.mark_connected(generation, now=self._clock())
        outcome = self._transition(outcome, CommandState.VALIDATION_PENDING,
                                   generation=generation)
        transmission = {'possible': False, 'persistence_error': None}

        def observer(phase, frame):
            if phase == 'before_send':
                if self._cancel.is_set():
                    raise CoordinatorCancelled('cancelled before write boundary')
                record = TransmissionRecord(
                    intent_id=outcome.intent_id,
                    kind=CommandKind.PLAYBACK_WRITE,
                    description=_intent_description(intent),
                    generation=generation,
                    recorded_wall=self._wall_clock(),
                    request_id=outcome.request_id,
                )
                try:
                    self._persistence.record_before_transmission(
                        record,
                        expected_revision=getattr(self._persistence, 'revision', None),
                    )
                except Exception as exc:
                    transmission['persistence_error'] = str(exc)
                    raise CoordinatorPersistenceError(
                        f'durable uncertainty record failed before transmission: {exc}'
                    ) from exc
                self._ledger.mark_attempted(outcome.intent_id, generation=generation)
                transmission['possible'] = True
                self._transition(
                    outcome, CommandState.TRANSMISSION_POSSIBLE,
                    transmission_possible=True,
                    uncertainty=self._ledger.snapshot()[-1],
                )
            elif phase == 'after_send':
                self._ledger.mark_sent(outcome.intent_id)
                self._transition(
                    outcome, CommandState.AWAITING_CONFIRMATION,
                    transmission_possible=True,
                    uncertainty=self._ledger.snapshot()[-1],
                )

        session = self._supervisor.session
        previous_observer = getattr(session, 'write_observer', None)
        session.write_observer = observer
        result = None
        try:
            result = self._invoke(session, intent)
            self._supervisor.note_activity(now=self._clock())
        except CoordinatorCancelled as exc:
            if transmission['possible']:
                intent_state = self._ledger.mark_uncertain(outcome.intent_id, str(exc))
                final = self._transition(
                    outcome, CommandState.UNCERTAIN,
                    finished_at=self._clock(), reason=str(exc),
                    transmission_possible=True, uncertainty=intent_state,
                    persistence_error=transmission['persistence_error'],
                )
            else:
                reason = str(exc)
                intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
                final = self._transition(
                    outcome, CommandState.CANCELLED_BEFORE_TRANSMISSION,
                    finished_at=self._clock(), reason=reason,
                    transmission_possible=False, uncertainty=intent_state,
                    persistence_error=transmission['persistence_error'],
                )
        except CoordinatorPersistenceError as exc:
            reason = str(exc)
            intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
            final = self._transition(
                outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                finished_at=self._clock(), reason=reason,
                transmission_possible=False, uncertainty=intent_state,
                persistence_error=transmission['persistence_error'],
            )
        except Exception as exc:
            if transmission['possible']:
                intent_state = self._ledger.mark_uncertain(outcome.intent_id, str(exc))
                final = self._transition(
                    outcome, CommandState.UNCERTAIN,
                    finished_at=self._clock(), reason=str(exc),
                    transmission_possible=True, uncertainty=intent_state,
                )
            else:
                if self._cancel.is_set():
                    reason = 'cancelled before transmission'
                    state = CommandState.CANCELLED_BEFORE_TRANSMISSION
                else:
                    reason = f'command failed before transmission: {exc}'
                    state = CommandState.REJECTED_BEFORE_TRANSMISSION
                intent_state = self._ledger.mark_rejected_before_send(outcome.intent_id, reason)
                final = self._transition(
                    outcome, state,
                    finished_at=self._clock(), reason=reason,
                    transmission_possible=False, uncertainty=intent_state,
                )
        else:
            try:
                intent_state = self._ledger.mark_confirmed(outcome.intent_id)
            except Exception as exc:
                if self._ledger.has_blocking_uncertainty():
                    intent_state = self._ledger.mark_uncertain(
                        outcome.intent_id,
                        f'confirmation bookkeeping failed: {exc}',
                    )
                    final = self._transition(
                        outcome, CommandState.UNCERTAIN,
                        finished_at=self._clock(), reason=str(exc),
                        transmission_possible=True, uncertainty=intent_state,
                    )
                else:
                    reason = f'confirmation bookkeeping failed: {exc}'
                    intent_state = self._ledger.mark_rejected_before_send(
                        outcome.intent_id, reason,
                    )
                    final = self._transition(
                        outcome, CommandState.REJECTED_BEFORE_TRANSMISSION,
                        finished_at=self._clock(), reason=reason,
                        transmission_possible=False, uncertainty=intent_state,
                    )
            else:
                observation_error = None
                try:
                    self._update_observation(result, generation)
                except Exception as exc:
                    observation_error = str(exc)
                final = self._transition(
                    outcome, CommandState.CONFIRMED,
                    finished_at=self._clock(), transmission_possible=True,
                    result=result, uncertainty=intent_state,
                    device_confirmed=True, observation_error=observation_error,
                )
        finally:
            session.write_observer = previous_observer
            try:
                self._supervisor.release()
            finally:
                if not getattr(self._supervisor, 'preserve_observation', False):
                    self._observation.mark_disconnected(now=self._clock())

        final = replace(final, observation=self._observation.snapshot())
        self._publish(final)
        final = self._record_outcome(final)
        return final

    def _invoke(self, session, intent: PlaybackIntent):
        if isinstance(intent, SelectTrackIntent):
            kwargs = dict(
                expected_id=intent.expected_id,
                expected_total=intent.expected_total,
                fast=intent.fast,
                fallback_to_full=intent.fallback_to_full,
                readiness_timeout=intent.readiness_timeout,
                listing_deadline=intent.listing_deadline,
                page_delay=intent.page_delay,
                reject_current_track=intent.reject_current_track,
                allow_cold_start=intent.allow_cold_start,
                cancel=lambda: self._cancel.is_set(),
            )
            if intent.context == BrowseContext.ALL_SONGS:
                return session.play_all(
                    intent.position, intent.expected_title, **kwargs,
                )
            if intent.context == BrowseContext.ARTIST_TRACKS:
                return session.play_artist(
                    intent.context_name, intent.position, intent.expected_title, **kwargs,
                )
            if intent.context == BrowseContext.ALBUM_TRACKS:
                return session.play_album(
                    intent.context_name, intent.position, intent.expected_title,
                    context_name_verified=intent.context_name_verified, **kwargs,
                )
            if intent.context == BrowseContext.GENRE_TRACKS:
                return session.play_genre(
                    intent.context_name, intent.position, intent.expected_title, **kwargs,
                )
            raise ValueError('Unsupported selection context')
        if isinstance(intent, ToggleIntent):
            if intent.require_playing:
                return session.toggle(require_playing=True)
            if intent.require_paused:
                return session.toggle(require_paused=True)
            return session.toggle()
        if isinstance(intent, NextIntent):
            return session.next_track()
        if isinstance(intent, PreviousIntent):
            return session.previous_track()
        if isinstance(intent, SeekIntent):
            kwargs = {}
            if intent.require_pre_seek_progress:
                kwargs.update(
                    require_pre_seek_progress=True,
                    pre_seek_margin_ms=intent.pre_seek_margin_ms,
                )
            if intent.expected_track_id is not None:
                kwargs['expected_track_id'] = intent.expected_track_id
            return session.seek(intent.position_ms, **kwargs)
        raise TypeError('Unsupported playback intent type')

    def _update_observation(self, result, generation: int):
        if not isinstance(result, dict):
            return
        now = self._clock()
        observed = result.get('observed')
        if isinstance(observed, dict) and isinstance(observed.get('status'), dict):
            self._observation.observe_status(
                observed['status'], now=now, generation=generation,
            )
            progress = observed.get('progress_ms')
            if type(progress) is int:
                self._observation.observe_progress(
                    progress, now=now, generation=generation,
                )
            return
        song = result.get('reported_song')
        if isinstance(song, dict):
            update = {'song': song}
            state = result.get('confirmation_state')
            if state is not None:
                update['state'] = state
            self._observation.observe_status(update, now=now, generation=generation)
        progress_values = result.get('progress_ms')
        if isinstance(progress_values, (list, tuple)) and progress_values:
            progress = progress_values[-1]
            if type(progress) is int:
                self._observation.observe_progress(
                    progress, now=now, generation=generation,
                )

    def _record_outcome(self, outcome: CommandOutcome) -> CommandOutcome:
        intent = self._ledger.get_intent(outcome.intent_id)
        try:
            self._persistence.record_outcome(
                intent, expected_revision=getattr(self._persistence, 'revision', None),
            )
        except Exception as exc:
            updated = replace(
                outcome, persistence_error=str(exc), durable=False,
                uncertainty=intent,
            )
            self._publish(updated)
            return updated

        if self._persistence.requires_durable_outcome:
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                try:
                    intent = self._ledger.mark_durable(outcome.intent_id)
                except Exception as exc:
                    updated = replace(
                        outcome, persistence_error=str(exc), durable=False,
                        uncertainty=intent,
                    )
                    self._publish(updated)
                    return updated
            durable = True
        else:
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                try:
                    intent = self._ledger.mark_not_required(outcome.intent_id)
                except Exception as exc:
                    updated = replace(
                        outcome, persistence_error=str(exc), durable=False,
                        uncertainty=intent,
                    )
                    self._publish(updated)
                    return updated
            durable = None
        updated = replace(outcome, durable=durable, uncertainty=intent)
        self._publish(updated)
        return updated

    def refresh_status(self):
        """Read-only status synchronisation; allowed while a write is uncertain."""
        self._ensure_open()
        if not self._operation_lock.acquire(blocking=False):
            raise CoordinatorBusy('coordinator-managed operation is active')
        try:
            self._ensure_open()
            self._cancel.clear()
            self._supervisor.reset_cancellation()
            connection = self._supervisor.connect()
            generation = connection.generation
            self._observation.mark_connected(generation, now=self._clock())
            status = self._supervisor.session.status()
            self._observation.observe_status(
                status, now=self._clock(), generation=generation,
            )
            self._supervisor.note_activity(now=self._clock())
            return status
        finally:
            try:
                self._supervisor.release()
            finally:
                self._observation.mark_disconnected(now=self._clock())
                self._operation_lock.release()

    def _rebuild_request_map(self):
        self._request_intents = {
            intent.request_id: intent.intent_id
            for intent in self._ledger.snapshot()
            if intent.request_id is not None
        }

    def reconcile(self, intent_id: str, decision: ReconciliationDecision, *,
                  note: str) -> CommandOutcome:
        """Reconcile by authoritative ledger identity, including after restart."""
        self._ensure_open()
        with self._operation_lock:
            self._ensure_open()
            before = self._ledger.get_intent(intent_id)
            outcome = self._outcomes.get(intent_id) or _outcome_from_intent(before)
            intent = self._ledger.reconcile(intent_id, decision, note=note)
            updated = self._transition(
                outcome, CommandState.RECONCILED,
                finished_at=self._clock(), reason=note, uncertainty=intent,
            )
            return self._record_outcome(updated)

    def recover_pending_commit(self):
        """Explicit local-only recovery of a staged outcome; no device contact."""
        self._ensure_open()
        if not self._persistence.requires_durable_outcome:
            raise RuntimeError('No durable journal is attached')
        with self._operation_lock:
            self._ensure_open()
            if not getattr(self._persistence, 'has_pending_commit', False):
                raise RuntimeError('No pending outcome commit')
            self._persistence.recover_pending_commit(
                expected_revision=getattr(self._persistence, 'revision', None),
            )
            self._ledger = self._persistence.load_ledger()
            self._rebuild_request_map()
            return self._ledger

    def recover_persistence(self, intent_id: str) -> CommandOutcome:
        """Retry local durability bookkeeping only; never sends a device command."""
        self._ensure_open()
        if not self._persistence.requires_durable_outcome:
            raise RuntimeError('No durable journal is attached')
        with self._operation_lock:
            self._ensure_open()
            if getattr(self._persistence, 'has_pending_commit', False):
                self._persistence.recover_pending_commit(
                    expected_revision=getattr(self._persistence, 'revision', None),
                )
                self._ledger = self._persistence.load_ledger()
                self._rebuild_request_map()
            intent = self._ledger.get_intent(intent_id)
            if intent.state not in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise ValueError('Only a confirmed or reconciled intent can recover persistence')
            outcome = self._outcomes.get(intent_id) or _outcome_from_intent(intent)
            if intent.durable is True:
                return replace(outcome, durable=True, uncertainty=intent)
            try:
                self._persistence.record_outcome(
                    intent, expected_revision=getattr(self._persistence, 'revision', None),
                )
                intent = self._ledger.mark_durable(intent_id)
            except Exception as exc:
                updated = replace(
                    outcome, durable=False, persistence_error=str(exc),
                    uncertainty=intent,
                )
                self._publish(updated)
                return updated
            updated = replace(
                outcome, durable=True, persistence_error=None, uncertainty=intent,
            )
            self._publish(updated)
            return updated
