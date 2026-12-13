"""Serialized-reader shared-session commands.

The attached observation owns the one TCP session.  A command temporarily
suspends its passive reader without closing the socket, borrows that same
session for exactly one coordinator-managed playback write, routes received
notifications through the observation store, and leaves resumption/closure
explicit.  It never opens a second connection or performs a second identity
exchange.
"""
from dataclasses import dataclass
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .attached import AttachedObservationSession
from . import rust_connection
from .connection import ConnectionSupervisor
from .coordinator import CommandCoordinator, CommandState
from .observation import PlaybackObservationStore
from .persistence import (
    WRITER_LOCK_POLL, WRITER_LOCK_TIMEOUT, DurableUncertaintyStore,
)


class SharedSessionError(RuntimeError):
    """The shared session could not be used safely."""


class SharedSessionBusy(SharedSessionError):
    """Another observation/command owns the serialized execution slot."""


class SharedSessionBlocked(SharedSessionError):
    """Unresolved durable uncertainty blocks a shared-session write."""


class SharedSessionCancelled(SharedSessionError):
    """The command was cancelled before transmission."""


@dataclass(frozen=True)
class SharedSessionSnapshot:
    generation: Optional[int]
    suspended: bool
    connected: bool
    attached: bool
    reader_active: bool
    closed: bool


class _BorrowedSessionLease:
    """Present the existing attached session as a connection to the coordinator.

    ``CommandCoordinator`` expects a supervisor-like object.  This lease returns
    the current session without connecting, idempotently releases without
    closing, and tells the coordinator to preserve observation connectivity.
    """

    preserve_observation = True

    def __init__(self, supervisor, session, state):
        self._supervisor = supervisor
        self._session = session
        self._state = state

    @property
    def session(self):
        return self._session

    def connect(self, *, owner=None):
        state = self._supervisor.snapshot()
        if not state.connected or not getattr(self._session, 'identified', False):
            raise ConnectionError('attached session is no longer usable')
        if not rust_connection.current(state, self._state.generation):
            raise ConnectionError('attached session generation changed')
        return state

    def release(self, *args, **kwargs):
        return self._supervisor.snapshot()

    def close(self, *args, **kwargs):
        return self.release()

    def cancel(self):
        # Command cancellation belongs to the coordinator, not the observation.
        return None

    def reset_cancellation(self):
        return None

    def note_activity(self, *, now=None):
        return self._supervisor.note_activity(now=now, generation=self._state.generation)

    def snapshot(self):
        return self._supervisor.snapshot()

    def is_current_generation(self, generation: int) -> bool:
        return self._supervisor.is_current_generation(generation)


class SharedSessionCommand:
    """Serialized observation-reader suspension plus one borrowed command."""

    def __init__(self, supervisor: ConnectionSupervisor, *, journal_path,
                 scope: str,
                 observation_store: Optional[PlaybackObservationStore] = None,
                 observation_session_factory: Optional[Callable] = None,
                 store_factory: Optional[Callable] = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 read_slice: float = 0.05,
                 suspend_timeout: float = 5.0,
                 graceful_close: bool = False,
                 grace_timeout: float = 5.0):
        if not isinstance(supervisor, ConnectionSupervisor):
            raise ValueError('A ConnectionSupervisor is required')
        if not isinstance(scope, str) or not scope:
            raise ValueError('An explicit journal scope is required')
        if not 0 < read_slice <= 5:
            raise ValueError('read_slice must be between 0 and 5 seconds')
        if not 0 < suspend_timeout <= 60:
            raise ValueError('suspend_timeout must be between 0 and 60 seconds')
        if type(graceful_close) is not bool:
            raise ValueError('graceful_close must be a boolean')
        if not 0 < grace_timeout <= 60:
            raise ValueError('grace_timeout must be between 0 and 60 seconds')
        self.supervisor = supervisor
        self.journal_path = Path(journal_path).expanduser()
        self.scope = scope
        self.clock = clock
        self.wall_clock = wall_clock
        self.read_slice = read_slice
        self.suspend_timeout = suspend_timeout
        self.observation_store = observation_store or PlaybackObservationStore(
            clock=clock,
        )
        self._observation_session_factory = observation_session_factory or (
            lambda: AttachedObservationSession(
                self.supervisor, observation=self.observation_store,
                clock=self.clock, wall_clock=self.wall_clock,
                read_slice=self.read_slice,
                graceful_close=graceful_close, grace_timeout=grace_timeout,
            )
        )
        self._store_factory = store_factory or (
            lambda: DurableUncertaintyStore(
                self.journal_path, scope=self.scope,
                clock=self.clock, wall_clock=self.wall_clock,
                lock_timeout=WRITER_LOCK_TIMEOUT,
                lock_poll=WRITER_LOCK_POLL,
            )
        )
        self._lock = threading.Lock()
        self._closed = False
        self._session = None
        self._reader_thread = None
        self._reader_cancel = None
        self._reader_error = None
        self._last_report = None
        self._suspended = False
        self._generation = None
        self._active_coordinator = None
        self._observation_renewals = 0

    # --- lifecycle -----------------------------------------------------

    def start_observation(self, *, duration: float = 3600.0, on_event=None):
        """Start one attached observation on the existing connection."""
        if not isinstance(duration, (int, float)) or not 0 < duration <= 3600:
            raise ValueError('Observation duration must be between 0 and 3600 seconds')
        if not self._lock.acquire(blocking=False):
            raise SharedSessionBusy('a shared-session operation is active')
        try:
            self._ensure_open()
            if self._reader_thread is not None or self._suspended:
                raise SharedSessionBusy('an observation is already active')
            session = self._observation_session_factory()
            session.start()
            cancel = threading.Event()

            def target():
                self._run_reader(session, duration, cancel, on_event)

            thread = threading.Thread(target=target, daemon=True)
            self._session = session
            self._reader_thread = thread
            self._reader_cancel = cancel
            self._reader_error = None
            self._last_report = None
            self._suspended = False
            self._generation = session.generation
            thread.start()
            return thread
        finally:
            self._lock.release()

    def suspend_observation(self, *, timeout: Optional[float] = None):
        """Join the passive reader while leaving the socket and lease open."""
        timeout = self.suspend_timeout if timeout is None else timeout
        if not 0 < timeout <= 60:
            raise ValueError('timeout must be between 0 and 60 seconds')
        if not self._lock.acquire(blocking=False):
            raise SharedSessionBusy('a shared-session operation is active')
        try:
            self._ensure_open()
            if self._suspended:
                return self._last_report
            thread = self._reader_thread
            cancel = self._reader_cancel
            if thread is None or cancel is None:
                raise SharedSessionError('no active observation reader')
            cancel.set()
            thread.join(timeout)
            if thread.is_alive():
                raise SharedSessionError('observation reader did not suspend in time')
            if self._reader_error is not None:
                raise SharedSessionError(f'observation reader failed: {self._reader_error}')
            report = self._last_report
            if report is None:
                raise SharedSessionError('observation reader produced no report')
            if report.unexpected_closure:
                raise SharedSessionError('observation closed unexpectedly before suspension')
            session = self._session
            if session is None or not session.is_open:
                raise SharedSessionError('attached session is no longer open')
            state = self.supervisor.snapshot()
            if not state.connected or not self.supervisor.is_attached:
                raise SharedSessionError('attached supervisor ownership was released')
            if not rust_connection.current(state, self._generation):
                raise SharedSessionError('connection generation changed during suspension')
            self._reader_thread = None
            self._reader_cancel = None
            self._suspended = True
            return report
        finally:
            self._lock.release()

    def resume_observation(self, *, duration: float = 3600.0, on_event=None):
        """Explicitly restart the passive reader on the same connection."""
        if not isinstance(duration, (int, float)) or not 0 < duration <= 3600:
            raise ValueError('Observation duration must be between 0 and 3600 seconds')
        if not self._lock.acquire(blocking=False):
            raise SharedSessionBusy('a shared-session operation is active')
        try:
            self._ensure_open()
            if not self._suspended:
                raise SharedSessionError('observation is not suspended')
            session = self._session
            if session is None or not session.is_open:
                raise SharedSessionError('attached session is no longer open')
            state = self.supervisor.snapshot()
            if not state.connected or not self.supervisor.is_attached:
                raise SharedSessionError('attached supervisor ownership was released')
            if not rust_connection.current(state, self._generation):
                raise SharedSessionError('connection generation changed before resume')
            cancel = threading.Event()

            def target():
                self._run_reader(session, duration, cancel, on_event)

            session._cancelled = False
            session._unexpected_closure = False
            session._error = None
            session.observation.mark_connected(self._generation, now=self.clock())
            thread = threading.Thread(target=target, daemon=True)
            self._reader_thread = thread
            self._reader_cancel = cancel
            self._reader_error = None
            self._suspended = False
            thread.start()
            return thread
        finally:
            self._lock.release()

    def _run_reader(self, session, duration, cancel, on_event):
        """Passively read in bounded windows until cancelled or closed.

        Each ``observe`` call is bounded by ``duration`` (at most 3,600 s).
        When a window simply runs out, the reader opens the next window on the
        same socket so a connected app keeps following the device; it never
        sends a frame, reconnects or retries.  It stops on cancellation,
        unexpected closure, a closed session, a lost connection or a changed
        generation, leaving the last report for ``suspend_observation``.
        """
        generation = self._generation
        try:
            while True:
                report = session.observe(
                    duration=duration, cancel=cancel, on_event=on_event,
                )
                self._last_report = report
                if (cancel.is_set() or report.cancelled
                        or report.unexpected_closure or not session.is_open):
                    return
                state = self.supervisor.snapshot()
                if (not state.connected or not self.supervisor.is_attached
                        or not rust_connection.current(state, generation)):
                    return
                self._observation_renewals += 1
        except BaseException as exc:
            self._reader_error = f'{type(exc).__name__}: {exc}'

    @property
    def observation_renewals(self) -> int:
        """Number of passive observation windows renewed without a command."""
        return self._observation_renewals

    def close(self, *, timeout: Optional[float] = None):
        """Stop the reader, close the one socket and release all resources."""
        timeout = self.suspend_timeout if timeout is None else timeout
        acquired = self._lock.acquire(timeout=timeout)
        if not acquired:
            raise SharedSessionBusy('could not acquire the shared-session slot')
        try:
            if self._closed:
                return
            cancel = self._reader_cancel
            thread = self._reader_thread
            if cancel is not None:
                cancel.set()
            if thread is not None:
                thread.join(timeout)
                if thread.is_alive():
                    raise SharedSessionError('observation reader did not stop in time')
            session = self._session
            try:
                if session is not None:
                    session.close()
            finally:
                self._session = None
                self._reader_thread = None
                self._reader_cancel = None
                self._suspended = False
                self._closed = True
        finally:
            self._lock.release()

    def cancel(self):
        """Cancel an active borrowed command, never the observation lease."""
        coordinator = self._active_coordinator
        if coordinator is not None:
            coordinator.cancel()

    # --- command -------------------------------------------------------

    def read_only(self, operation, *, cancel=None):
        """Run one read-only operation on the suspended, borrowed session.

        The caller is responsible for the suspend/restore policy. This method
        only serializes access to the existing session and preserves the frame
        routing hook; it never connects, writes or changes generation.
        """
        if cancel is not None and not hasattr(cancel, 'is_set'):
            raise ValueError('cancel must provide is_set()')
        if not self._lock.acquire(blocking=False):
            raise SharedSessionBusy('another shared-session operation is active')
        try:
            self._ensure_open()
            if not self._suspended:
                raise SharedSessionError('suspend the observation before reading')
            session = self._session
            if session is None or not session.is_open:
                raise SharedSessionError('attached session is no longer usable')
            state = self.supervisor.snapshot()
            if (not state.connected or not self.supervisor.is_attached
                    or not rust_connection.current(state, self._generation)):
                raise SharedSessionError('attached session is no longer current')
            if cancel is not None and cancel.is_set():
                raise SharedSessionCancelled('cancelled before shared-session read')
            borrowed_session = session.local_session
            previous_observer = borrowed_session.frame_observer
            borrowed_session.frame_observer = session.route_frame
            try:
                return operation(borrowed_session)
            finally:
                borrowed_session.frame_observer = previous_observer
        finally:
            self._lock.release()

    def command(self, intent, *, cancel=None):
        """Run exactly one coordinator command on the suspended same session."""
        if cancel is not None and not hasattr(cancel, 'is_set'):
            raise ValueError('cancel must provide is_set()')
        if not self._lock.acquire(blocking=False):
            raise SharedSessionBusy('another shared-session operation is active')
        try:
            self._ensure_open()
            if not self._suspended:
                raise SharedSessionError('suspend the observation before commanding')
            session = self._session
            if session is None or not session.is_open:
                raise SharedSessionError('attached session is no longer usable')
            state = self.supervisor.snapshot()
            if (not state.connected or not self.supervisor.is_attached
                    or not rust_connection.current(state, self._generation)):
                raise SharedSessionError('attached session is no longer current')
            if cancel is not None and cancel.is_set():
                raise SharedSessionCancelled('cancelled before shared-session command')

            borrowed_session, borrowed_state = self.supervisor.borrow_attached(
                session.attached_token,
            )
            if borrowed_session is not session.local_session:
                raise SharedSessionError('borrowed session changed')
            lease = _BorrowedSessionLease(
                self.supervisor, borrowed_session, borrowed_state,
            )
            previous_observer = borrowed_session.frame_observer
            borrowed_session.frame_observer = session.route_frame
            store = None
            coordinator = None
            watcher = None
            watcher_stop = threading.Event()
            try:
                store = self._store_factory()
                if not store.is_open:
                    store.open()
                ledger = store.load_ledger()
                if ledger.has_blocking_uncertainty():
                    raise SharedSessionBlocked(
                        'unresolved durable uncertainty blocks shared-session writes'
                    )
                coordinator = CommandCoordinator.from_store(
                    lease, store, observation=self.observation_store,
                    clock=self.clock, wall_clock=self.wall_clock,
                )
                self._active_coordinator = coordinator
                if cancel is not None:
                    def watch():
                        while not watcher_stop.wait(0.02):
                            if cancel.is_set():
                                coordinator.cancel()
                                return
                    watcher = threading.Thread(target=watch, daemon=True)
                    watcher.start()
                return coordinator.submit(intent)
            finally:
                watcher_stop.set()
                if watcher is not None:
                    watcher.join(1.0)
                self._active_coordinator = None
                borrowed_session.frame_observer = previous_observer
                try:
                    if coordinator is not None:
                        coordinator.close()
                finally:
                    if store is not None:
                        store.close()
        finally:
            self._lock.release()

    # --- inspection ----------------------------------------------------

    def snapshot(self) -> SharedSessionSnapshot:
        state = self.supervisor.snapshot()
        return SharedSessionSnapshot(
            generation=self._generation,
            suspended=self._suspended,
            connected=state.connected,
            attached=self.supervisor.is_attached,
            reader_active=bool(self._reader_thread is not None and self._reader_thread.is_alive()),
            closed=self._closed,
        )

    def _ensure_open(self):
        if self._closed:
            raise SharedSessionError('shared session is closed')
