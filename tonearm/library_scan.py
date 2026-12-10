"""Scan one SR11's music into the local library, for the app's Scan button.

One scan runs at a time, in the background, on its own connection.  Only
library listing requests are sent, plus the already proven storage start-up
check when the SR11 says it has no music.  Nothing is written until the whole
library has been read, so a scan that fails or is cancelled leaves the library
on this Mac exactly as it was.
"""
import math
import threading
import time
from typing import Callable, Optional

from .client import TCP_PORT, local_ipv4
from .connection import (
    ConnectionSupervisor,
    classify_connection_error,
    local_session_factory,
)
from .library_engine import MusicLibrary
from .library_refresh import FullCatalogueRefresh, RefreshState
from .library_store import DeviceProfile, StorageGeneration
from .lifecycle import CloseReason


# The browse code accepts at most 600 s for one listing; a very large library
# needs all of it.  The person can always press Cancel.
LISTING_DEADLINE_SECONDS = 600.0

_PHASES = {
    "all_songs": "songs",
    "albums": "albums",
    "artists": "artists",
    "genres": "genres",
    "album_tracks": "albums",
    "artist_tracks": "artists",
    "genre_tracks": "genres",
}


class ScanError(RuntimeError):
    """A scan that stopped, with a message written for the person using it."""

    def __init__(self, code: str, message: str, detail: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.detail = detail


class ScanBusy(RuntimeError):
    """A scan is already running."""


class ReadOnlyBrowseView:
    """Expose only the seven public read-only browse methods.

    Delegating through a narrow view keeps playback, readiness, settings and
    storage methods out of reach of the collector and records which context is
    currently being read.
    """

    def __init__(self, session):
        self.__session = session
        self.current_context = "starting"

    def _call(self, label, method, *args, **kwargs):
        self.current_context = label
        return method(*args, **kwargs)

    def all_songs(self, **kwargs):
        return self._call("all_songs", self.__session.all_songs, **kwargs)

    def albums(self, **kwargs):
        return self._call("albums", self.__session.albums, **kwargs)

    def artist_list(self, **kwargs):
        return self._call("artists", self.__session.artist_list, **kwargs)

    def genres(self, **kwargs):
        return self._call("genres", self.__session.genres, **kwargs)

    def album_tracks(self, name, **kwargs):
        return self._call(
            f"album_tracks:{name}", self.__session.album_tracks, name, **kwargs,
        )

    def artist_tracks(self, name, **kwargs):
        return self._call(
            f"artist_tracks:{name}", self.__session.artist_tracks, name, **kwargs,
        )

    def genre_tracks(self, name, **kwargs):
        return self._call(
            f"genre_tracks:{name}", self.__session.genre_tracks, name, **kwargs,
        )


class _Progress:
    """Turn page reports into one steadily growing fraction.

    Work is counted in requests, because each takes about the same time.  A
    page holds six rows, and every album, artist and genre needs at least one.
    """

    def __init__(self, view, clock):
        self._view = view
        self._clock = clock
        self._started = clock()
        self._lock = threading.Lock()
        self._requests = 0
        self._songs = 0
        self._entries = {}
        self._fraction = 0.0
        self._phase = "songs"

    def __call__(self, done, total, pages):
        context = self._view.current_context
        with self._lock:
            self._requests += 1
            self._phase = _PHASES.get(context.split(":", 1)[0], self._phase)
            if context == "all_songs":
                self._songs = total
            elif context in ("albums", "artists", "genres"):
                self._entries[context] = total
            pages_of_songs = math.ceil(self._songs / 6)
            entries = sum(self._entries.values())
            # All songs once, then once more by album, by artist and by genre.
            expected = 4 * pages_of_songs + entries / 6 + entries / 2
            if expected > 0:
                self._fraction = max(
                    self._fraction, min(0.99, self._requests / expected),
                )

    def snapshot(self) -> dict:
        with self._lock:
            elapsed = self._clock() - self._started
            remaining = None
            if self._fraction >= 0.05 and elapsed >= 3:
                remaining = round(elapsed * (1 / self._fraction - 1))
            return {
                "phase": self._phase,
                "fraction": round(self._fraction, 4),
                "seconds_remaining": remaining,
                "songs": self._songs or None,
            }


def _connection_message(exc: BaseException) -> ScanError:
    detail = f"{type(exc).__name__}: {exc}"
    if classify_connection_error(exc) is CloseReason.PROTOCOL_ERROR:
        return ScanError(
            "not_an_sr11",
            "Something answered at that address, but not like an SR11. "
            "Check the address.", detail,
        )
    return ScanError(
        "unreachable",
        "Tonearm could not reach your SR11. Check that it is switched on and "
        "the address is right, and close FiiO Control and any other app that "
        "is using it.", detail,
    )


class LibraryScanner:
    """Run at most one library scan, and report it to the app."""

    def __init__(self, *, controller, cached_library, catalogue_path,
                 profile_key: str, host: str = "", port: int = TCP_PORT,
                 session_factory: Optional[Callable] = None,
                 page_delay: float = 0.05, timeout: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        self._controller = controller
        self._cached_library = cached_library
        self._catalogue_path = catalogue_path
        self._profile_key = profile_key
        self._host = host
        self._port = port
        self._session_factory = session_factory
        self._page_delay = page_delay
        self._timeout = timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._progress: Optional[_Progress] = None
        self._status = {"state": "idle"}

    @property
    def host(self) -> str:
        """The SR11's address: the configured one, or the last one scanned."""
        with self._lock:
            return self._host

    # --- control -------------------------------------------------------

    def start(self, host: Optional[str] = None) -> dict:
        address = host if host else self.host
        if not address:
            raise ValueError("enter your SR11's address first")
        try:
            address = local_ipv4(address)
        except ValueError as exc:
            raise ValueError(
                "that is not an address on your home network; it should look "
                "like 192.168.1.50"
            ) from exc
        with self._lock:
            if self._closed:
                raise ScanBusy("Tonearm is closing")
            if self._thread is not None and self._thread.is_alive():
                raise ScanBusy("a scan is already running")
            # Refuses while playback is connected: the SR11 takes one
            # connection at a time.  Held until the scan has disconnected.
            self._controller.reserve_device()
            self._cancel = threading.Event()
            self._progress = None
            self._status = {"state": "running", "host": address}
            self._thread = threading.Thread(
                target=self._run, args=(address, self._cancel),
                name="library-scan", daemon=True,
            )
            self._thread.start()
        return self.status()

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()

    def status(self) -> dict:
        with self._lock:
            status = dict(self._status)
            progress = self._progress
            cancelling = self._cancel.is_set()
        if status["state"] == "running":
            status.update(
                progress.snapshot() if progress is not None else
                {"phase": "connecting", "fraction": 0.0,
                 "seconds_remaining": None, "songs": None}
            )
            if status.pop("saving", False):
                status.update(phase="saving", seconds_remaining=None)
            status["cancelling"] = cancelling
        return status

    def close(self, timeout: float = 12.0) -> bool:
        """Cancel and wait; True once no scan is using the library."""
        with self._lock:
            self._closed = True
            thread = self._thread
        self._cancel.set()
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    # --- the scan ------------------------------------------------------

    def _run(self, host, cancel):
        try:
            try:
                snapshot, duplicates = self._collect(host, cancel)
            finally:
                self._controller.release_device()
            if cancel.is_set():
                raise ScanError("cancelled", "Scan cancelled.")
            with self._lock:
                self._status["saving"] = True
            outcome = self._publish(snapshot, duplicates, host)
        except ScanError as exc:
            outcome = {
                "state": "cancelled" if exc.code == "cancelled" else "failed",
                "code": exc.code, "message": str(exc), "detail": exc.detail,
            }
        except Exception as exc:
            outcome = {
                "state": "failed", "code": "unexpected",
                "message": "The scan stopped because of a problem in Tonearm. "
                           "Your existing library was not changed.",
                "detail": f"{type(exc).__name__}: {exc}",
            }
        with self._lock:
            if outcome["state"] == "finished":
                self._host = host
            self._status = outcome

    def _collect(self, host, cancel):
        supervisor = ConnectionSupervisor(
            self._session_factory or local_session_factory(
                host, timeout=self._timeout, port=self._port,
            ),
            endpoint=host, max_attempts=1, initial_backoff=0,
        )
        try:
            supervisor.connect()
        except Exception as exc:
            raise _connection_message(exc) from exc
        try:
            session = supervisor.session
            collection = self._read(session, host, cancel)
            if collection.complete and not collection.snapshot.all_songs.rows:
                # Right after power-on the SR11 may not have opened its drive.
                # This is the same start-up check playback already uses.
                try:
                    session.ensure_ready()
                except Exception as exc:
                    raise self._no_music(f"{type(exc).__name__}: {exc}") from exc
                collection = self._read(session, host, cancel)
                if (collection.complete
                        and not collection.snapshot.all_songs.rows):
                    raise self._no_music()
            self._require_complete(collection, cancel)
            self._require_steady(session, collection.snapshot)
            return collection.snapshot, collection.duplicate_names
        finally:
            supervisor.release(
                CloseReason.CLIENT_REQUEST, graceful=True,
                grace_timeout=self._timeout,
            )

    def _read(self, session, host, cancel):
        view = ReadOnlyBrowseView(session)
        progress = _Progress(view, self._clock)
        with self._lock:
            self._progress = progress
        return FullCatalogueRefresh(
            None,
            device=DeviceProfile(
                profile_key=self._profile_key, host=host, port=self._port,
                profile="sr11",
            ),
            storage=StorageGeneration(ordinal=1),
            source="app_library_scan",
        ).collect(
            view, cancel=cancel.is_set, page_delay=self._page_delay,
            progress=progress, deadline_seconds=LISTING_DEADLINE_SECONDS,
        )

    @staticmethod
    def _no_music(detail=None) -> ScanError:
        return ScanError(
            "no_music",
            "Your SR11 says it has no music. Check that its drive is plugged "
            "in and that it has finished reading it, then scan again. Your "
            "existing library was not changed.", detail,
        )

    @staticmethod
    def _require_complete(collection, cancel):
        if collection.complete:
            return
        if collection.state is RefreshState.CANCELLED or cancel.is_set():
            raise ScanError("cancelled", "Scan cancelled.")
        detail = "; ".join(
            part for part in (
                collection.failed_context, collection.reason, collection.error,
            ) if part
        )
        raise ScanError(
            "interrupted",
            "The scan stopped before it had read everything. The SR11 may "
            "have lost its connection or still be reading its drive. Wait a "
            "moment and scan again. Your existing library was not changed.",
            detail,
        )

    @staticmethod
    def _require_steady(session, snapshot):
        """Refuse a library that grew or shrank while it was being read."""
        try:
            total = session.all_songs_page(0).reported_total
        except Exception as exc:
            raise ScanError(
                "interrupted",
                "The connection to your SR11 was lost at the end of the scan. "
                "Scan again. Your existing library was not changed.",
                f"{type(exc).__name__}: {exc}",
            ) from exc
        if total != len(snapshot.all_songs.rows):
            raise ScanError(
                "changing",
                "Your SR11 is still updating its music list. Wait until it has "
                "finished, then scan again. Your existing library was not "
                "changed.",
                f"{len(snapshot.all_songs.rows)} songs became {total}",
            )

    def _publish(self, snapshot, duplicates, host) -> dict:
        library = MusicLibrary(self._catalogue_path)
        try:
            result = library.import_catalogue(snapshot)
        finally:
            library.close()
        if not result.success:
            raise ScanError(
                "not_saved",
                "The music list was read but could not be saved. Your existing "
                "library was not changed.",
                result.error or result.reason,
            )
        self._cached_library.reload()
        return {
            "state": "finished",
            "host": host,
            "unchanged": result.unchanged,
            "counts": {
                "tracks": len(snapshot.all_songs.rows),
                "albums": len(snapshot.albums.rows),
                "artists": len(snapshot.artists.rows),
                "genres": len(snapshot.genres.rows),
            },
            "repeated_names": [
                {"kind": kind, "name": name} for kind, name in duplicates
            ],
        }


__all__ = ["LibraryScanner", "ReadOnlyBrowseView", "ScanBusy", "ScanError"]
