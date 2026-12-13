"""Optional, bounded, observer-scoped attached playback observation.

This layer is additive and is not used by the production CLI.  It reuses the
existing ``ConnectionSupervisor`` as the sole connection owner and the existing
``PlaybackObservationStore``/``NativePlaybackSequence`` for evidence.

It performs exactly one identity handshake and one initial read-only status
request, then passively processes unsolicited ``a202``/``a103`` notifications.
It never sends a playback command, never polls, never keepalives and never
reconnects.  Disconnecting the observer closes the socket while leaving device
playback untouched; observations become stale rather than implying stopped.
"""
from dataclasses import dataclass
import threading
import time
from typing import Callable, Optional, Tuple

from .connection import ConnectionSupervisor, classify_connection_error
from .observation import (
    NativePlaybackSequence,
    NativeSequenceSnapshot,
    PlaybackObservationStore,
    PlaybackSnapshot,
)


class AttachedObservationError(RuntimeError):
    """Invalid attached-observation lifecycle or configuration."""


@dataclass(frozen=True)
class AttachedObservationReport:
    identity: str
    generation: int
    started_at: float
    finished_at: Optional[float]
    duration_seconds: float
    connected: bool
    cancelled: bool
    unexpected_closure: bool
    error: Optional[str]
    close_reason: Optional[str]
    initial_status: Optional[dict]
    status_events: int
    progress_events: int
    track_transitions: int
    conflicts: int
    stale_progress_frames: int
    events: Tuple[dict, ...]
    observation: PlaybackSnapshot
    sequence: NativeSequenceSnapshot
    graceful_close: bool = False
    release_supported: Optional[bool] = None
    remote_eof: Optional[bool] = None
    release_timed_out: Optional[bool] = None
    release_seconds: Optional[float] = None
    release_error: Optional[str] = None


class AttachedObservationSession:
    """One exclusive, cancellable, read-only attached observation session."""

    def __init__(self, supervisor: ConnectionSupervisor, *,
                 observation: Optional[PlaybackObservationStore] = None,
                 sequence: Optional[NativePlaybackSequence] = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 read_slice: float = 0.25,
                 graceful_close: bool = False,
                 grace_timeout: float = 5.0):
        if not isinstance(supervisor, ConnectionSupervisor):
            raise ValueError('A ConnectionSupervisor is required')
        if not 0 < read_slice <= 5:
            raise ValueError('read_slice must be between 0 and 5 seconds')
        if type(graceful_close) is not bool:
            raise ValueError('graceful_close must be a boolean')
        if not 0 < grace_timeout <= 60:
            raise ValueError('grace_timeout must be between 0 and 60 seconds')
        self.supervisor = supervisor
        self.clock = clock
        self.wall_clock = wall_clock
        self._graceful_close = graceful_close
        self._grace_timeout = grace_timeout
        self.observation = observation or PlaybackObservationStore(clock=clock)
        self.sequence = sequence or NativePlaybackSequence(clock=clock)
        self._read_slice = read_slice
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._token = None
        self._session = None
        self._generation = None
        self._identity = None
        self._started_at = None
        self._finished_at = None
        self._started = False
        self._closed = False
        self._initial_status = None
        self._status_events = 0
        self._progress_events = 0
        self._conflicts = 0
        self._stale_progress_frames = 0
        self._events = []
        self._cancelled = False
        self._unexpected_closure = False
        self._error = None
        self._close_reason = None
        self._release_result = None

    # --- lifecycle -----------------------------------------------------

    def start(self):
        """Claim the supervisor, connect once, identify and read initial status."""
        with self._lock:
            if self._started or self._closed:
                raise AttachedObservationError('Observation session is not reusable')
            if self._cancel.is_set():
                raise AttachedObservationError('Observation was cancelled before start')
            token = self.supervisor.claim_attached()
            try:
                state = self.supervisor.connect(owner=token)
                session = self.supervisor.session
                self.observation.mark_connected(state.generation, now=self.clock())
                self.sequence.mark_connected(state.generation, now=self.clock())
                status = session.status()
                self._initial_status = status
                self.observation.observe_status(
                    status, now=self.clock(), generation=state.generation,
                )
                song = status.get('song') if isinstance(status, dict) else None
                if isinstance(song, dict):
                    self.sequence.observe(
                        song.get('id'), song.get('pos_id'),
                        now=self.clock(), generation=state.generation,
                    )
                self._token = token
                self._session = session
                self._generation = state.generation
                self._identity = state.identity
                self._started = True
                self._started_at = self.clock()
                return state
            except BaseException:
                try:
                    self.supervisor.release(owner=token)
                except Exception:
                    pass
                try:
                    self.supervisor.release_attached(token)
                except Exception:
                    pass
                self._closed = True
                raise

    def cancel(self):
        """Request cancellation; the passive loop checks this without requests."""
        self._cancel.set()

    def _disconnect_observations(self):
        # A delayed close must not invalidate a replacement reader's evidence.
        now = self.clock()
        if self.observation.generation == self._generation:
            self.observation.mark_disconnected(now=now)
        if self.sequence.snapshot().generation == self._generation:
            self.sequence.mark_disconnected(now=now)

    def close(self):
        """Release the socket and attached ownership; never send a command."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cancel.set()
            try:
                self._disconnect_observations()
            finally:
                self._finished_at = self.clock()
                token = self._token
                self._token = None
                self._session = None
                try:
                    if token is not None:
                        self.supervisor.release(
                            owner=token, graceful=self._graceful_close,
                            grace_timeout=self._grace_timeout,
                        )
                        self._release_result = self.supervisor.last_release
                except Exception as exc:
                    self._release_result = {
                        'graceful': self._graceful_close,
                        'supported': None,
                        'remote_eof': None,
                        'timed_out': None,
                        'waited_seconds': None,
                        'error': f'{type(exc).__name__}: {exc}',
                    }
                finally:
                    try:
                        if token is not None:
                            self.supervisor.release_attached(token)
                    finally:
                        state = self.supervisor.snapshot()
                        self._close_reason = (
                            state.close_reason.value
                            if state.close_reason is not None else None
                        )

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @property
    def initial_status(self) -> Optional[dict]:
        """The one initial status acquired during start()."""
        return self._initial_status

    @property
    def attached_token(self):
        """The supervisor attached-owner token while this session is open."""
        return self._token

    @property
    def local_session(self):
        """The borrowed `LocalSession` while this observation is open."""
        return self._session

    @property
    def generation(self) -> Optional[int]:
        """The connection generation this observation is bound to."""
        return self._generation

    @property
    def is_open(self) -> bool:
        """True until close(); a suspended reader leaves this open."""
        return self._started and not self._closed

    def report(self) -> AttachedObservationReport:
        """Return the current/final observation report."""
        return self._report()

    def observe(self, *, duration: float, cancel=None,
                on_event: Optional[Callable[[dict], None]] = None):
        """Observe after start() using an Event-compatible cancellation object.

        A callable cancellation predicate is deliberately rejected: the public
        contract is a threading.Event-like object (``is_set()``).  This keeps
        diagnostic callers from passing predicates into private loops.
        """
        if not self._started or self._closed:
            raise AttachedObservationError('Observation session is not active')
        if not isinstance(duration, (int, float)) or not 0 < duration <= 3600:
            raise ValueError('Observation duration must be between 0 and 3600 seconds')
        if cancel is not None and not hasattr(cancel, 'is_set'):
            raise ValueError('cancel must provide is_set()')
        self._observe_loop(duration, cancel, on_event)
        return self._report()

    # --- observation ---------------------------------------------------

    def run(self, *, duration: float, cancel=None,
            on_event: Optional[Callable[[dict], None]] = None) -> AttachedObservationReport:
        """Start, observe passively for a bounded duration, then close."""
        if not isinstance(duration, (int, float)) or not 0 < duration <= 3600:
            raise ValueError('Observation duration must be between 0 and 3600 seconds')
        if cancel is not None and not hasattr(cancel, 'is_set'):
            raise ValueError('cancel must provide is_set()')
        self.start()
        try:
            self.observe(duration=duration, cancel=cancel, on_event=on_event)
        finally:
            self.close()
        return self._report()

    def _handle_event(self, event, on_event=None):
        if not self.supervisor.is_current_generation(self._generation):
            return
        now = self.clock()
        command = event.get('command')
        if command == 'a202':
            self._status_events += 1
            status = event.get('status') or {}
            ok = self.observation.observe_status(
                status, now=now, generation=self._generation,
            )
            if not ok:
                self._conflicts += 1
            song = status.get('song') if isinstance(status, dict) else None
            if isinstance(song, dict):
                self.sequence.observe(
                    song.get('id'), song.get('pos_id'),
                    now=now, generation=self._generation,
                )
        elif command == 'a103':
            self._progress_events += 1
            ok = self.observation.observe_progress(
                event.get('progress_ms'), now=now,
                generation=self._generation,
            )
            if not ok:
                self._stale_progress_frames += 1
        try:
            self.supervisor.note_activity(now=now, generation=self._generation)
        except Exception:
            pass
        snapshot = self.observation.snapshot(now=now)
        status_kind = None
        if command == 'a202' and isinstance(status, dict):
            if isinstance(status.get('song'), dict):
                status_kind = 'full'
            elif 'state' in status:
                status_kind = 'state'
            else:
                status_kind = 'other'
        summary = {
            'command': command,
            'status_kind': status_kind,
            'at_seconds': (
                round(now - self._started_at, 6)
                if self._started_at is not None else None
            ),
            'track_id': snapshot.track_id,
            'pos_id': snapshot.pos_id,
            'title': snapshot.title,
            'work_mode': snapshot.work_mode,
            'state': snapshot.state,
            'progress_ms': snapshot.progress_ms,
            'track_freshness': snapshot.track_freshness.value,
            'state_freshness': snapshot.state_freshness.value,
            'progress_freshness': snapshot.progress_freshness.value,
            'progress_provisional': snapshot.progress_provisional,
            'track_provenance': snapshot.track_provenance.value,
            'state_provenance': snapshot.state_provenance.value,
            'progress_provenance': snapshot.progress_provenance.value,
            'conflict_reason': snapshot.conflict_reason,
        }
        self._events.append(summary)
        if on_event is not None:
            try:
                on_event(summary)
            except Exception:
                # Presentation callbacks must not alter observation safety.
                pass

    def route_frame(self, command, status=None, progress_ms=None):
        """Route one decoded notification while the passive reader is suspended."""
        event = {'command': command}
        if status is not None:
            event['status'] = status
        if progress_ms is not None:
            event['progress_ms'] = progress_ms
        self._handle_event(event, None)

    def _observe_loop(self, duration, cancel, on_event):
        deadline = self.clock() + duration

        def is_cancelled():
            return self._cancel.is_set() or (
                cancel is not None and cancel.is_set()
            )

        def handle(event):
            self._handle_event(event, on_event)

        try:
            result = self._session.observe_events(
                deadline=deadline, cancel=is_cancelled,
                on_event=handle, read_slice=self._read_slice,
            )
            self._cancelled = bool(result.get('cancelled')) or is_cancelled()
        except Exception as exc:
            # Unexpected closure/protocol failure ends this observation only.
            # No reconnect, retry or playback command is attempted.
            self._unexpected_closure = True
            self._error = f'{type(exc).__name__}: {exc}'
            self._cancelled = is_cancelled()
            # Report the loss. A dead or unreadable connection must not keep
            # looking connected with the last song still showing as current.
            if self.supervisor.is_current_generation(self._generation):
                self.supervisor.mark_lost(
                    classify_connection_error(exc), owner=self._token, generation=self._generation,
                )
                self._disconnect_observations()

    def _report(self) -> AttachedObservationReport:
        finished = self._finished_at
        if finished is None:
            finished = self.clock()
        started = self._started_at
        duration = (finished - started) if started is not None else 0.0
        observation = self.observation.snapshot()
        sequence = self.sequence.snapshot()
        release = self._release_result or {}
        return AttachedObservationReport(
            identity=self._identity or '',
            generation=self._generation or 0,
            started_at=started if started is not None else 0.0,
            finished_at=finished,
            duration_seconds=round(duration, 6),
            connected=observation.connected,
            cancelled=self._cancelled,
            unexpected_closure=self._unexpected_closure,
            error=self._error,
            close_reason=self._close_reason,
            initial_status=self._initial_status,
            status_events=self._status_events,
            progress_events=self._progress_events,
            track_transitions=sequence.transition_count,
            conflicts=self._conflicts,
            stale_progress_frames=self._stale_progress_frames,
            events=tuple(self._events),
            observation=observation,
            sequence=sequence,
            graceful_close=self._graceful_close,
            release_supported=release.get('supported'),
            remote_eof=release.get('remote_eof'),
            release_timed_out=release.get('timed_out'),
            release_seconds=release.get('waited_seconds'),
            release_error=release.get('error'),
        )

    def snapshot(self) -> PlaybackSnapshot:
        return self.observation.snapshot()

    def sequence_snapshot(self) -> NativeSequenceSnapshot:
        return self.sequence.snapshot()
