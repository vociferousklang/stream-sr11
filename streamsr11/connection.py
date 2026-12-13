"""Connection ownership above the live-validated LocalSession engine.

The supervisor supports the default one-shot operation and an exclusive
attached-observation lease. Attached observation is additive and is not used by
the production CLI.

The supervisor owns at most one session. It classifies connection failures,
performs bounded retries for transient transport failures and never retries a
playback write (it has no playback-write path at all). While an attached
observer owns the supervisor, competing connect/release calls fail closed.
"""
from dataclasses import replace
import socket
import threading
import time
from typing import Callable, Optional

from . import rust_connection
from .client import TCP_PORT
from .lifecycle import CloseReason, ConnectionPhase, ConnectionState
from .local import LocalSession
from .protocol import OBSERVED_SR11_IDENTITY, ProtocolError


class ConnectionCancelled(RuntimeError):
    """The connection attempt or backoff was cancelled by the caller."""


class ConnectionBusyError(RuntimeError):
    """The supervisor is exclusively owned by another attached observer/session."""


_RETRYABLE = frozenset({
    CloseReason.REFUSED,
    CloseReason.CONNECT_TIMEOUT,
    CloseReason.REQUEST_TIMEOUT,
    CloseReason.EOF,
    CloseReason.PEER_FIN,
    CloseReason.PEER_RST,
    CloseReason.TRANSPORT_ERROR,
})


def classify_connection_error(exc: BaseException) -> CloseReason:
    """Classify an exception without assuming more than the transport shows."""
    if isinstance(exc, ConnectionCancelled):
        return CloseReason.CANCELLED
    if isinstance(exc, ConnectionRefusedError):
        return CloseReason.REFUSED
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return CloseReason.CONNECT_TIMEOUT
    if isinstance(exc, ConnectionResetError):
        return CloseReason.PEER_RST
    if isinstance(exc, (ConnectionAbortedError, BrokenPipeError)):
        return CloseReason.TRANSPORT_ERROR
    if isinstance(exc, ProtocolError):
        return CloseReason.PROTOCOL_ERROR
    if isinstance(exc, ConnectionError):
        return CloseReason.EOF
    if isinstance(exc, OSError):
        return CloseReason.TRANSPORT_ERROR
    return CloseReason.UNKNOWN


def local_session_factory(host: str, *, timeout: float = 5.0, port: int = TCP_PORT):
    """Return a no-argument context-manager factory for ``LocalSession``."""
    def factory():
        return LocalSession(host, timeout=timeout, port=port)
    return factory


class ConnectionSupervisor:
    """Single-owner, single-flight, cancellable one-shot connection supervisor.

    Parameters are injectable so the supervisor can be tested without the SR11:

    * ``session_factory`` returns a fresh context manager (normally a
      ``LocalSession``) whose ``__enter__`` connects, identifies and returns the
      session.
    * ``clock`` supplies monotonic time for state timestamps and backoff.
    * ``waiter`` receives a backoff duration.  The default waits on the
      cancellation event, so an in-progress backoff can be interrupted.
    """

    def __init__(self, session_factory: Callable, *, endpoint: Optional[str] = None,
                 clock: Callable[[], float] = time.monotonic,
                 waiter: Optional[Callable[[float], object]] = None,
                 max_attempts: int = 3, initial_backoff: float = 2.0,
                 max_backoff: float = 30.0, backoff_multiplier: float = 2.0):
        if not callable(session_factory):
            raise ValueError('A session factory is required')
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError('max_attempts must be a positive integer')
        if initial_backoff < 0 or max_backoff < 0 or initial_backoff > max_backoff:
            raise ValueError('Invalid backoff bounds')
        if backoff_multiplier < 1:
            raise ValueError('backoff_multiplier must be at least 1')
        self._factory = session_factory
        self._clock = clock
        self._endpoint = endpoint
        self._max_attempts = max_attempts
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._backoff_multiplier = backoff_multiplier
        self._cancel = threading.Event()
        # Cancellation must not wait on a blocked connect or backoff.
        self._publication = threading.Lock()
        self._lock = threading.RLock()
        self._waiter = waiter or self._cancel.wait
        self._session = None
        self._context = None
        self._last_release = None
        self._attached_owner = None
        self._state = ConnectionState(
            phase=ConnectionPhase.DISCONNECTED, endpoint=endpoint,
        )

    def snapshot(self) -> ConnectionState:
        with self._lock:
            return self._state

    @property
    def state(self) -> ConnectionState:
        return self.snapshot()

    @property
    def session(self):
        with self._lock:
            if self._session is None:
                raise RuntimeError('No active connection')
            return self._session

    def is_current_generation(self, generation: int) -> bool:
        return rust_connection.current(self.snapshot(), generation)

    def _check_owner(self, owner):
        if self._attached_owner is not None:
            if owner is not self._attached_owner:
                raise ConnectionBusyError(
                    'supervisor is exclusively owned by an attached observer'
                )
        elif owner is not None:
            raise ConnectionBusyError('no matching attached observer owner')

    def claim_attached(self):
        """Claim exclusive attached-observation ownership before connecting."""
        with self._lock:
            if self._attached_owner is not None:
                raise ConnectionBusyError('supervisor already has an attached owner')
            if self._session is not None or self._context is not None:
                raise ConnectionBusyError('supervisor already has an active session')
            token = object()
            self._attached_owner = token
            return token

    def release_attached(self, token):
        """Release the attached owner only after its session is released."""
        with self._lock:
            if token is not self._attached_owner:
                raise ConnectionBusyError('attached owner token mismatch')
            if self._session is not None or self._context is not None:
                raise ConnectionBusyError('release the attached session first')
            self._attached_owner = None

    def borrow_attached(self, token):
        """Lend the existing attached session without changing ownership."""
        with self._lock:
            if token is not self._attached_owner:
                raise ConnectionBusyError('attached owner token mismatch')
            if self._session is None or self._context is None:
                raise ConnectionBusyError('attached session is not active')
            if not self._state.connected:
                raise ConnectionBusyError('attached session is not connected')
            return self._session, self._state

    @property
    def is_attached(self) -> bool:
        with self._lock:
            return self._attached_owner is not None

    def cancel(self):
        """Cancel an in-progress attempt/backoff and all future attempts."""
        with self._publication:
            self._cancel.set()

    def reset_cancellation(self):
        with self._lock:
            self._cancel.clear()

    def note_activity(self, *, now: Optional[float] = None, generation=None):
        with self._lock:
            t = self._clock() if now is None else now
            if self._state.connected and (generation is None or
                                          rust_connection.current(self._state, generation)):
                self._state = replace(self._state, last_activity_at=t)
            return self._state

    def mark_lost(self, reason: CloseReason, *, owner=None, generation=None) -> ConnectionState:
        """Record that the transport ended without being asked to.

        The dead session stays owned until ``release`` closes its socket, so
        nothing reconnects by itself; only the reported state changes.
        """
        if not isinstance(reason, CloseReason):
            raise ValueError('A CloseReason is required')
        with self._lock:
            self._check_owner(owner)
            if generation is not None and not rust_connection.current(self._state, generation):
                return self._state
            if self._state.connected:
                self._state = replace(
                    self._state, phase=ConnectionPhase.DISCONNECTED,
                    closed_at=self._clock(), close_reason=reason,
                )
            return self._state

    def _wait(self, seconds: float):
        if seconds <= 0:
            return
        if self._cancel.is_set():
            raise ConnectionCancelled('Connection attempt cancelled')
        cancelled = self._waiter(seconds)
        if cancelled or self._cancel.is_set():
            raise ConnectionCancelled('Connection attempt cancelled')

    @staticmethod
    def _close_context(context, exc: Optional[BaseException] = None):
        try:
            context.__exit__(
                type(exc) if exc is not None else None,
                exc,
                exc.__traceback__ if exc is not None else None,
            )
        except Exception:
            # Clean release must not mask the original connection failure.
            pass

    def _backoff_seconds(self, attempt: int) -> float:
        if not self._initial_backoff:
            return 0.0
        try:
            delay = self._initial_backoff * (self._backoff_multiplier ** (attempt - 1))
        except OverflowError:
            return self._max_backoff
        return min(delay, self._max_backoff)

    def _recovery(self, reason, attempt):
        cancelled = self._cancel.is_set()
        if cancelled or reason == CloseReason.CANCELLED:
            expected = rust_connection.CANCELLED
        elif attempt >= self._max_attempts or reason not in _RETRYABLE:
            expected = rust_connection.FAILED
        else:
            expected = self._backoff_seconds(attempt)
        return rust_connection.recovery(
            reason, attempt, self._max_attempts, cancelled, self._initial_backoff,
            self._max_backoff, self._backoff_multiplier, expected)

    def connect(self, *, owner=None) -> ConnectionState:
        """Establish one identified session or raise after bounded attempts.

        If a session is already active, return its snapshot without creating a
        second connection.  This is the single-flight/single-owner guarantee.
        """
        with self._lock:
            self._check_owner(owner)
            if self._session is not None:
                return self._state
            if self._cancel.is_set():
                raise ConnectionCancelled('Connection attempt cancelled')

            for attempt in range(1, self._max_attempts + 1):
                if self._cancel.is_set():
                    raise ConnectionCancelled('Connection attempt cancelled')
                self._state = replace(
                    self._state, phase=ConnectionPhase.CONNECTING,
                    attempt=attempt, close_reason=None, next_retry_at=None,
                    backoff_seconds=None, closed_at=None,
                )
                context = None
                entered = False
                try:
                    context = self._factory()
                    session = context.__enter__()
                    entered = True
                    identified = getattr(session, 'identified', True)
                    identity = getattr(session, 'identity', None)
                    if not identified:
                        raise ProtocolError('Session did not complete identification')
                    if not isinstance(identity, str) or not identity:
                        raise ProtocolError('Session did not report an identity')
                    expected_identity = OBSERVED_SR11_IDENTITY.encode().decode('ascii')
                    if identity != expected_identity:
                        raise ProtocolError('Unexpected identity; refusing further commands')
                    t = self._clock()
                    with self._publication:
                        if self._cancel.is_set():
                            raise ConnectionCancelled('Connection attempt cancelled')
                        self._context = context
                        self._session = session
                        self._state = ConnectionState(
                            phase=ConnectionPhase.IDENTIFIED,
                            generation=self._state.generation + 1,
                            attempt=attempt,
                            endpoint=self._endpoint,
                            identity=identity,
                            opened_at=t,
                            last_activity_at=t,
                        )
                        return self._state
                except Exception as exc:
                    if context is not None and entered:
                        self._close_context(context, exc)
                    reason = classify_connection_error(exc)
                    now = self._clock()
                    delay = self._recovery(reason, attempt)
                    if delay == rust_connection.CANCELLED:
                        self._state = replace(
                            self._state, phase=ConnectionPhase.DISCONNECTED,
                            attempt=attempt, closed_at=now,
                            close_reason=CloseReason.CANCELLED,
                            next_retry_at=None, backoff_seconds=None,
                        )
                        raise ConnectionCancelled('Connection attempt cancelled') from exc
                    if delay == rust_connection.FAILED:
                        self._state = replace(
                            self._state, phase=ConnectionPhase.FAILED,
                            attempt=attempt, closed_at=now, close_reason=reason,
                            next_retry_at=None, backoff_seconds=None,
                        )
                        raise
                    self._state = replace(
                        self._state, phase=ConnectionPhase.BACKOFF,
                        attempt=attempt, closed_at=now, close_reason=reason,
                        next_retry_at=now + delay, backoff_seconds=delay,
                    )
                    try:
                        self._wait(delay)
                    except ConnectionCancelled:
                        self._state = replace(
                            self._state, phase=ConnectionPhase.DISCONNECTED,
                            closed_at=self._clock(),
                            close_reason=CloseReason.CANCELLED,
                            next_retry_at=None, backoff_seconds=None,
                        )
                        raise

            # The loop always returns or raises; this is defensive.
            self._state = replace(
                self._state, phase=ConnectionPhase.FAILED,
                closed_at=self._clock(), close_reason=CloseReason.UNKNOWN,
            )
            raise ConnectionError('Connection attempts exhausted')

    def release(self, reason: CloseReason = CloseReason.CLIENT_REQUEST, *,
                owner=None, graceful: bool = False,
                grace_timeout: Optional[float] = None) -> ConnectionState:
        """Close the owned session cleanly and release the connection slot.

        By default the socket is closed exactly as before. With
        ``graceful=True`` the session's bounded ``close_gracefully`` path is
        used when available, and :attr:`last_release` reports whether remote EOF
        was actually observed. This is opt-in; command sessions keep the
        existing immediate close.
        """
        if not isinstance(reason, CloseReason):
            raise ValueError('A CloseReason is required')
        if type(graceful) is not bool:
            raise ValueError('graceful must be a boolean')
        if grace_timeout is not None and not 0 < grace_timeout <= 60:
            raise ValueError('grace_timeout must be between 0 and 60 seconds')
        with self._lock:
            self._check_owner(owner)
            context = self._context
            session = self._session
            self._context = None
            self._session = None
            release_result = {
                'graceful': graceful,
                'supported': None,
                'remote_eof': None,
                'timed_out': None,
                'waited_seconds': None,
                'error': None,
            }
            if context is not None:
                if graceful:
                    closer = getattr(session, 'close_gracefully', None)
                    if callable(closer):
                        release_result['supported'] = True
                        try:
                            observed = closer(
                                grace_timeout if grace_timeout is not None else 5.0
                            )
                        except Exception as exc:
                            release_result['error'] = (
                                f'{type(exc).__name__}: {exc}'
                            )
                        else:
                            if isinstance(observed, dict):
                                for key in (
                                    'remote_eof', 'timed_out', 'waited_seconds',
                                    'bytes_read', 'frames_observed',
                                ):
                                    if key in observed:
                                        release_result[key] = observed[key]
                                if observed.get('error'):
                                    release_result['error'] = observed['error']
                    else:
                        release_result['supported'] = False
                        release_result['error'] = (
                            'session does not support graceful close'
                        )
                self._close_context(context)
            self._last_release = release_result
            t = self._clock()
            self._state = replace(
                self._state, phase=ConnectionPhase.DISCONNECTED,
                closed_at=t, close_reason=reason,
                next_retry_at=None, backoff_seconds=None,
            )
            return self._state

    @property
    def last_release(self):
        """Describe the most recent release; ``None`` before the first release."""
        with self._lock:
            return dict(self._last_release) if self._last_release is not None else None

    def close(self, *, owner=None) -> ConnectionState:
        return self.release(CloseReason.CLIENT_REQUEST, owner=owner)

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release(CloseReason.CLIENT_REQUEST)
