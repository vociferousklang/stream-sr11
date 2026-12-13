"""Lazy live SR11 service controller for the macOS backend.

The offline catalogue API is always available.  The live service is created only
when the user explicitly connects; constructing this controller never opens a
device socket or reads the durable journal.  Shutdown is explicit and safe.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from . import rust_connection
from .connection import local_session_factory
from .service import (
    Capabilities,
    Capability,
    DeviceConfig,
    NowPlaying,
    ServiceBusy,
    ServiceConfig,
    ServiceNotRunning,
    ServiceState,
    ServiceStatus,
    UncertaintyReport,
    ValidationLevel,
    StreamSR11Service,
)


_DISCONNECTED_CAPABILITIES = Capabilities(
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


# The SR11 refused a connection opened 67 ms after another one closed and
# accepted one after 2 s (PROTOCOL.md), so give it that long.
RECONNECT_SETTLE_SECONDS = 2.0


def _disconnected_now_playing() -> NowPlaying:
    now = time.time()
    return NowPlaying(
        track_id=None, pos_id=None, title=None, artist=None, album=None,
        state=None, progress_ms=None, work_mode=None,
        track_observed_at=None, state_observed_at=None,
        progress_observed_at=None,
        track_freshness="unavailable", state_freshness="unavailable",
        progress_freshness="unavailable", progress_provisional=False,
        track_provenance="unavailable", state_provenance="unavailable",
        progress_provenance="unavailable", connected=False, generation=0,
        disconnected_at=now, conflict_reason=None,
        estimated_progress_ms=None, stale_frame_count=0,
    )


class LivePlaybackController:
    """Create/start/stop one StreamSR11Service on explicit user request."""

    def __init__(self, config_factory: Callable[[], ServiceConfig], *,
                 host_verifier: Optional[Callable[[str], None]] = None,
                 session_factory: Optional[Callable] = None):
        if not callable(config_factory):
            raise ValueError("a ServiceConfig factory is required")
        self._config_factory = config_factory
        self._host_verifier = host_verifier
        self._session_factory = session_factory
        self._lock = threading.RLock()
        self._service: Optional[StreamSR11Service] = None
        self._last_config: Optional[ServiceConfig] = None
        self._last_error: Optional[str] = None
        self._starting = False
        self._shutting_down = False
        self._reserved = False
        self._closed_at: Optional[float] = None

    # --- one connection at a time ---------------------------------------

    def reserve_device(self):
        """Keep playback from connecting while a library scan is connected."""
        with self._lock:
            if self._reserved:
                raise ServiceBusy("the SR11 is busy with a library scan")
            if self._starting or self._shutting_down:
                raise ServiceBusy("wait until the SR11 has finished connecting")
            lost = self._service
            if lost is not None and getattr(lost.status(), "connected", True):
                raise ServiceBusy(
                    "disconnect from the SR11 first; it takes one connection "
                    "at a time"
                )
            self._reserved = True
            closed_at = self._closed_at
        try:
            if lost is not None:
                lost.shutdown()
                with self._lock:
                    if self._service is lost:
                        self._service = None
                closed_at = time.monotonic()
            self._settle(closed_at)
        except BaseException:
            with self._lock:
                self._reserved = False
            raise

    def release_device(self):
        """The scan's connection is closed; playback may connect again."""
        with self._lock:
            self._reserved = False
            self._closed_at = time.monotonic()

    @staticmethod
    def _settle(closed_at: Optional[float]):
        if closed_at is not None:
            left = rust_connection.settle(closed_at, time.monotonic(), RECONNECT_SETTLE_SECONDS)
            if left > 0:
                time.sleep(left)

    # --- lifecycle -----------------------------------------------------

    def start(self) -> ServiceStatus:
        with self._lock:
            if self._shutting_down:
                raise ServiceBusy("service shutdown is in progress")
            if self._starting:
                raise ServiceBusy("service start is in progress")
            if self._reserved:
                raise ServiceBusy("wait until the library scan has finished")
            closed_at = self._closed_at
            lost = None
            if self._service is not None:
                status = self._service.status()
                if getattr(status, "connected", True):
                    return status
                lost = self._service
            self._starting = True
        try:
            if lost is not None:
                # Connect pressed after the SR11 went away: close the dead
                # session first, so there is never a second connection.
                lost.shutdown()
                with self._lock:
                    if self._service is lost:
                        self._service = None
                closed_at = time.monotonic()
            self._settle(closed_at)
            try:
                config = self._config_factory()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                raise
            if not isinstance(config, ServiceConfig):
                with self._lock:
                    self._last_error = "invalid ServiceConfig"
                raise ValueError("a ServiceConfig is required")
            if self._host_verifier is not None:
                try:
                    self._host_verifier(config.device.host)
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"{type(exc).__name__}: {exc}"
                    raise
            with self._lock:
                self._last_config = config
            factory = self._session_factory
            if factory is None:
                factory = local_session_factory(
                    config.device.host, timeout=5.0,
                    port=config.device.port,
                )
            service = StreamSR11Service(config, session_factory=factory)
            try:
                service.start()
            except BaseException as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                try:
                    service.shutdown()
                except Exception:
                    pass
                raise
        except BaseException:
            with self._lock:
                self._starting = False
            raise
        with self._lock:
            self._service = service
            self._starting = False
            self._last_error = None
        return service.status()

    def shutdown(self, *, timeout: float = 10.0) -> ServiceStatus:
        with self._lock:
            if self._starting:
                raise ServiceBusy("service start is in progress")
            if self._shutting_down:
                raise ServiceBusy("service shutdown is in progress")
            service = self._service
            if service is None:
                return self.status()
            self._shutting_down = True
        try:
            service.shutdown(timeout=timeout)
        except Exception as exc:
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._shutting_down = False
            raise
        with self._lock:
            if self._service is service:
                self._service = None
            self._shutting_down = False
            self._last_error = None
            self._closed_at = time.monotonic()
        return self.status()

    # --- proxies -------------------------------------------------------

    def _live(self) -> StreamSR11Service:
        with self._lock:
            if self._starting:
                raise ServiceBusy("service start is in progress")
            if self._shutting_down:
                raise ServiceBusy("service shutdown is in progress")
            service = self._service
        if service is None:
            raise ServiceNotRunning("the live SR11 service is not connected")
        return service

    def status(self) -> ServiceStatus:
        with self._lock:
            service = self._service
            config = self._last_config
            error = self._last_error
        if service is not None:
            return service.status()
        if config is not None:
            device = config.device
        else:
            device = DeviceConfig("127.0.0.1", 12100, "unconfigured")
        return ServiceStatus(
            state=ServiceState.STOPPED, device=device, connected=False,
            generation=None, observation_active=False,
            observation_suspended=False, busy=False,
            blocking_uncertainty=False, pending_commit=False,
            journal_revision=None, last_error=error,
            journal_available=False,
        )

    def now_playing(self) -> NowPlaying:
        with self._lock:
            service = self._service
        if service is None:
            return _disconnected_now_playing()
        return service.now_playing()

    def capabilities(self) -> Capabilities:
        with self._lock:
            service = self._service
        if service is None:
            return _DISCONNECTED_CAPABILITIES
        return service.capabilities()

    def uncertainty(self) -> UncertaintyReport:
        with self._lock:
            service = self._service
        if service is None:
            return UncertaintyReport(
                available=False, revision=None, pending_commit=False,
                blocking=(), error=None,
            )
        return service.uncertainty()

    @property
    def last_command(self):
        with self._lock:
            service = self._service
        if service is None:
            return None
        return service.last_command

    def command_outcome(self, request_id: str):
        with self._lock:
            service = self._service
        if service is None:
            return None
        return service.command_outcome(request_id)

    def subscribe(self, *, max_buffer: Optional[int] = None):
        return self._live().subscribe(max_buffer=max_buffer)

    def refresh_now_playing(self) -> NowPlaying:
        """Read-only status request; never a playback command."""
        return self._live().refresh_now_playing()

    def play(self, *, request_id: Optional[str] = None):
        return self._live().play(request_id=request_id)

    def pause(self, *, request_id: Optional[str] = None):
        return self._live().pause(request_id=request_id)

    def next_track(self, *, request_id: Optional[str] = None):
        return self._live().next_track(request_id=request_id)

    def previous_track(self, *, request_id: Optional[str] = None):
        return self._live().previous_track(request_id=request_id)

    def seek(self, position_ms: int, *, request_id: Optional[str] = None,
             require_pre_seek_progress: bool = False,
             pre_seek_margin_ms: int = 10000,
             expected_track_id: Optional[int] = None):
        return self._live().seek(
            position_ms, request_id=request_id,
            require_pre_seek_progress=require_pre_seek_progress,
            pre_seek_margin_ms=pre_seek_margin_ms,
            expected_track_id=expected_track_id,
        )

    def select_track(self, request):
        return self._live().select_track(request)

    def warm_storage(self, *, readiness_timeout: float = 8.0,
                     poll_interval: float = 0.5):
        return self._live().warm_storage(
            readiness_timeout=readiness_timeout,
            poll_interval=poll_interval,
        )

    def reconcile_uncertainty(self, intent_id: str, decision, *, note: str):
        """Explicit operator reconciliation; local journal only, no write."""
        return self._live().reconcile_uncertainty(
            intent_id, decision, note=note,
        )

    def recover_pending_commit(self, intent_id: str):
        """Finish an interrupted local journal commit; no device write."""
        return self._live().recover_pending_commit(intent_id)

    def library(self, request, *, cancel=None):
        return self._live().library(request, cancel=cancel)
