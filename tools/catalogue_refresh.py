#!/usr/bin/env python3
"""Supervised, one-shot read-only SR11 catalogue refresh.

The tool uses the existing verified read-only browse methods on ``LocalSession``
and the existing ``FullCatalogueRefresh`` collector/importer.  It sends only the
identity request and the library listing requests:

    0599, 0401, 0402, 0403, 0404, 0412, 0413, 0414

There is no playback-write, storage-initialisation, settings, coordinator or
durable-journal code path in this tool.  One connection attempt is made and the
session is released gracefully.

``--dry-run`` validates the arguments and reports the fixed read-only command
set without opening a socket or creating the database.  A real run writes one
separate local SQLite catalogue database inside the explicit output directory,
then reopens it and verifies the published generation before reporting success.

All automated validation for this tool uses loopback sockets and fakes.  No
physical SR11 contact occurs in the offline test suite.
"""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import signal
import sys
import threading
import time
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tonearm.client import local_ipv4
from tonearm.connection import ConnectionSupervisor, local_session_factory
from tonearm.device_folder import DEFAULT_DEVICE_ID, DeviceFolder
from tonearm.lifecycle import CloseReason
from tonearm.library_engine import MusicLibrary
from tonearm.library_refresh import FullCatalogueRefresh
from tonearm.library_store import DeviceProfile, StorageGeneration


IDENTITY_COMMAND = "0599"
BROWSE_CLIENT_COMMANDS = ("0401", "0402", "0403", "0404", "0412", "0413", "0414")
READ_ONLY_CLIENT_COMMANDS = frozenset((IDENTITY_COMMAND,) + BROWSE_CLIENT_COMMANDS)


@dataclass(frozen=True)
class RefreshConfig:
    """Validated, caller-supplied identity and bounded run parameters."""

    host: str
    port: int
    device: DeviceProfile
    storage: StorageGeneration
    output_dir: Path
    database_path: Path
    timeout: float
    listing_deadline: float
    overall_timeout: float
    page_delay: float


def _database_name(profile_key: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", profile_key).strip("-._")
    return f"catalogue-{slug or 'device'}.sqlite"


def _inside_repository(path: Path) -> bool:
    return path == ROOT or ROOT in path.parents


def _validate_bounded(value, label, *, lower=0.0, upper, inclusive_lower=False):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    if inclusive_lower:
        valid = lower <= value <= upper
        bound = f"between {lower} and {upper}"
    else:
        valid = lower < value <= upper
        bound = f"greater than {lower} and at most {upper}"
    if not valid:
        raise ValueError(f"{label} must be {bound}")
    return float(value)


def build_config(args) -> RefreshConfig:
    """Validate every argument without connecting or creating paths."""
    host = local_ipv4(args.host)
    profile_key = args.profile_key
    if not isinstance(profile_key, str) or not profile_key or "\x00" in profile_key:
        raise ValueError("--profile-key must be a nonempty string")
    ordinal = args.storage_ordinal
    if type(ordinal) is not int or ordinal < 0:
        raise ValueError("--storage-ordinal must be a non-negative integer")
    if type(args.port) is not int or not 0 < args.port <= 65535:
        raise ValueError("--port must be between 1 and 65535")
    timeout = _validate_bounded(args.timeout, "--timeout", upper=60.0)
    listing_deadline = _validate_bounded(
        args.listing_deadline, "--listing-deadline", upper=600.0,
    )
    overall_timeout = _validate_bounded(
        args.overall_timeout, "--overall-timeout", upper=7200.0,
    )
    page_delay = _validate_bounded(
        args.page_delay, "--page-delay", upper=5.0, inclusive_lower=True,
    )

    if args.output_dir:
        output_dir = Path(args.output_dir).expanduser().resolve()
        database_name = _database_name(profile_key)
    else:
        folder = DeviceFolder.for_device(profile_key)
        output_dir = folder.root.resolve()
        database_name = folder.catalogue.name
    if _inside_repository(output_dir):
        raise ValueError(
            "Refusing to write a private catalogue database inside the repository"
        )
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError("--output-dir must name a directory, not a file")
    database_path = output_dir / database_name
    if database_path.is_symlink() or _inside_repository(database_path.resolve()):
        raise ValueError(
            "Refusing a symlinked or repository-located catalogue database path"
        )

    device = DeviceProfile(
        profile_key=profile_key,
        host=host,
        port=args.port,
        profile="sr11-readonly-catalogue-refresh",
    )
    storage = StorageGeneration(
        ordinal=ordinal,
        label=args.storage_label,
        evidence=args.storage_evidence,
        observed_at=args.storage_observed_at,
    )
    return RefreshConfig(
        host=host,
        port=args.port,
        device=device,
        storage=storage,
        output_dir=output_dir,
        database_path=database_path,
        timeout=timeout,
        listing_deadline=listing_deadline,
        overall_timeout=overall_timeout,
        page_delay=page_delay,
    )


class ReadOnlyBrowseView:
    """Expose only the seven public read-only browse methods.

    ``FullCatalogueRefresh`` needs exactly these methods.  Delegating through a
    narrow view keeps playback, readiness, settings and storage methods out of
    reach of the collector and records which context is currently being read.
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


def _snapshot_counts(snapshot) -> Optional[dict]:
    if snapshot is None:
        return None
    return {
        "tracks": len(snapshot.all_songs.rows),
        "albums": len(snapshot.albums.rows) if snapshot.albums else 0,
        "artists": len(snapshot.artists.rows) if snapshot.artists else 0,
        "genres": len(snapshot.genres.rows) if snapshot.genres else 0,
        "album_contexts": len(snapshot.album_tracks),
        "artist_contexts": len(snapshot.artist_tracks),
        "genre_contexts": len(snapshot.genre_tracks),
    }


def _verify_reopened(config: RefreshConfig, generation_id: Optional[int],
                     snapshot) -> dict:
    """Reopen the database and verify the current published generation."""
    if generation_id is None or snapshot is None:
        return {
            "ok": False,
            "error": "no published generation to verify",
            "checks": {},
        }
    expected = _snapshot_counts(snapshot)
    reopened = MusicLibrary(config.database_path)
    try:
        stats = reopened.query_for(config.device.profile_key).stats()
        checks = {
            "generation_id": stats.generation_id == generation_id,
            "status_complete": stats.status == "complete",
            "complete": bool(stats.complete),
            "is_current": bool(stats.is_current),
            "device_profile": stats.device_profile_key == config.device.profile_key,
            "storage_ordinal": (
                stats.storage_ordinal == config.storage.ordinal
            ),
            "track_count": stats.track_count == expected["tracks"],
            "album_count": stats.album_count == expected["albums"],
            "artist_count": stats.artist_count == expected["artists"],
            "genre_count": stats.genre_count == expected["genres"],
        }
        return {
            "ok": all(checks.values()),
            "checks": checks,
            "generation": {
                "id": stats.generation_id,
                "ordinal": stats.generation_ordinal,
                "status": stats.status,
                "is_current": stats.is_current,
                "storage_ordinal": stats.storage_ordinal,
                "track_count": stats.track_count,
                "album_count": stats.album_count,
                "artist_count": stats.artist_count,
                "genre_count": stats.genre_count,
                "contexts": list(stats.contexts),
                "published_at": stats.published_at,
            },
        }
    finally:
        reopened.close()


class CatalogueRefreshRunner:
    """One supervised read-only refresh with an injected session factory."""

    def __init__(self, config: RefreshConfig, *, session_factory=None,
                 cancel_event=None, output: Optional[Callable[[str], None]] = None,
                 clock: Callable[[], float] = time.monotonic):
        if not isinstance(config, RefreshConfig):
            raise ValueError("A RefreshConfig is required")
        self.config = config
        self.session_factory = session_factory
        self.cancel_event = cancel_event or threading.Event()
        self.output = output or (lambda line: print(line, file=sys.stderr, flush=True))
        self.clock = clock

    def _cancel_check(self, deadline, state):
        if self.cancel_event.is_set():
            state["cancellation_requested"] = True
            return True
        if self.clock() >= deadline:
            state["timed_out"] = True
            return True
        return False

    def _progress(self, view, state):
        last = {"context": None, "pages": 0, "emitted_at": None}

        def report(done, total, pages):
            context = view.current_context
            now = self.clock()
            changed = context != last["context"]
            due = (
                changed
                or done == total
                or pages - last["pages"] >= 10
                or last["emitted_at"] is None
                or now - last["emitted_at"] >= 5.0
            )
            last["context"] = context
            last["pages"] = pages
            if due:
                last["emitted_at"] = now
                self.output(
                    f"progress: {context} — {done}/{total} row(s), "
                    f"{pages} page(s)"
                )
            state["last_context"] = context

        return report

    def run(self) -> dict:
        config = self.config
        started = self.clock()
        deadline = started + config.overall_timeout
        state = {
            "cancellation_requested": False,
            "timed_out": False,
            "last_context": None,
        }
        database_existed = config.database_path.exists()
        summary = {
            "tool": "readonly-catalogue-refresh",
            "dry_run": False,
            "host": config.host,
            "port": config.port,
            "device_profile_key": config.device.profile_key,
            "storage_generation": {
                "ordinal": config.storage.ordinal,
                "label": config.storage.label,
            },
            "database_path": str(config.database_path),
            "database_existed": database_existed,
            "allowed_client_commands": sorted(READ_ONLY_CLIENT_COMMANDS),
            "browse_client_commands": list(BROWSE_CLIENT_COMMANDS),
            "no_playback_writes": True,
            "no_coordinator": True,
            "no_durable_journal": True,
            "max_connection_attempts": 1,
            "state": None,
            "outcome": None,
            "success": False,
            "incomplete": None,
            "published": False,
            "unchanged": False,
            "verified": None,
            "failed_context": None,
            "reason": None,
            "error": None,
            "duplicate_names": [],
            "counts": None,
            "contexts_completed": 0,
            "generation_id": None,
            "previous_generation_id": None,
            "identity": None,
            "connection_generation": None,
            "frames_sent": 0,
            "verification": None,
            "release": None,
            "cancellation_requested": False,
            "timed_out": False,
            "duration_seconds": None,
        }
        supervisor = ConnectionSupervisor(
            self.session_factory or local_session_factory(
                config.host, timeout=config.timeout, port=config.port,
            ),
            endpoint=config.host,
            max_attempts=1,          # no automatic reconnect
            initial_backoff=0,
        )
        library = None
        session = None
        try:
            connection = supervisor.connect()
            session = supervisor.session
            summary["identity"] = connection.identity
            summary["connection_generation"] = connection.generation

            config.output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            library = MusicLibrary(config.database_path)
            refresher = FullCatalogueRefresh(
                library,
                device=config.device,
                storage=config.storage,
                source="readonly_catalogue_refresh_cli",
            )
            view = ReadOnlyBrowseView(session)
            self.output(
                "connected: identity "
                f"{connection.identity}, one read-only catalogue session"
            )
            result = refresher.refresh(
                view,
                cancel=lambda: self._cancel_check(deadline, state),
                page_delay=config.page_delay,
                progress=self._progress(view, state),
                deadline_seconds=config.listing_deadline,
            )

            summary.update({
                "state": result.state.value,
                "outcome": result.state.value,
                "incomplete": not result.complete,
                "published": result.published,
                "unchanged": result.unchanged,
                "failed_context": result.failed_context,
                "reason": result.reason,
                "error": result.error,
                "duplicate_names": [list(pair) for pair in result.duplicate_names],
                "counts": _snapshot_counts(result.snapshot),
                "contexts_completed": len(result.contexts),
                "generation_id": result.generation_id,
                "previous_generation_id": result.previous_generation_id,
                "frames_sent": session.frames_sent,
            })

            if result.complete:
                # Close the publishing connection first so verification is a
                # genuine reopen of the durable file, not a second reader on a
                # still-open writer.
                library.close()
                library = None
                try:
                    verification = _verify_reopened(
                        config, result.generation_id, result.snapshot,
                    )
                except Exception as exc:  # reopen/verification always fails closed
                    verification = {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                        "checks": {},
                    }
                summary["verification"] = verification
                summary["verified"] = verification["ok"]
                summary["success"] = bool(result.success and verification["ok"])
                if not verification["ok"]:
                    summary["outcome"] = "verification_failed"
                    summary["reason"] = (
                        "reopened database did not verify the published generation"
                    )
            else:
                summary["success"] = False
                if state["timed_out"] and not state["cancellation_requested"]:
                    summary["outcome"] = "timed_out"
                elif state["cancellation_requested"]:
                    summary["outcome"] = "cancelled"
                # Otherwise keep the explicit RefreshState value (partial,
                # cancelled, failed, ambiguous_display_names or
                # unsupported_encoding); incomplete is reported separately.
        except Exception as exc:
            summary["state"] = "failed"
            summary["outcome"] = "failed"
            summary["success"] = False
            summary["incomplete"] = True
            summary["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if session is not None:
                summary["frames_sent"] = session.frames_sent
                supervisor.release(
                    CloseReason.CLIENT_REQUEST,
                    graceful=True,
                    grace_timeout=min(5.0, config.timeout),
                )
                summary["release"] = supervisor.last_release
            if library is not None:
                library.close()
            summary["cancellation_requested"] = bool(state["cancellation_requested"])
            summary["timed_out"] = bool(state["timed_out"])
            summary["duration_seconds"] = round(self.clock() - started, 3)
        return summary


def _dry_run_payload(config: RefreshConfig) -> dict:
    return {
        "tool": "readonly-catalogue-refresh",
        "dry_run": True,
        "host": config.host,
        "port": config.port,
        "device": {
            "profile_key": config.device.profile_key,
            "host": config.device.host,
            "port": config.device.port,
        },
        "storage_generation": {
            "ordinal": config.storage.ordinal,
            "label": config.storage.label,
            "evidence": config.storage.evidence,
            "observed_at": config.storage.observed_at,
        },
        "output_directory": str(config.output_dir),
        "database_path": str(config.database_path),
        "timeouts": {
            "socket_seconds": config.timeout,
            "listing_deadline_seconds": config.listing_deadline,
            "overall_seconds": config.overall_timeout,
            "page_delay_seconds": config.page_delay,
        },
        "allowed_client_commands": sorted(READ_ONLY_CLIENT_COMMANDS),
        "browse_client_commands": list(BROWSE_CLIENT_COMMANDS),
        "max_connection_attempts": 1,
        "no_playback_writes": True,
        "no_storage_initialisation": True,
        "no_settings_request": True,
        "no_coordinator": True,
        "no_durable_journal": True,
        "note": (
            "Dry run only: arguments validated; no socket opened, no database "
            "or output directory created."
        ),
    }


def _install_cancel_handler(cancel_event, second_interrupt_state):
    previous = signal.getsignal(signal.SIGINT)

    def handler(signum, frame):
        second_interrupt_state["count"] += 1
        if second_interrupt_state["count"] == 1:
            cancel_event.set()
            print(
                "Cancellation requested; finishing the current bounded request "
                "and preserving the previous generation.",
                file=sys.stderr,
            )
            return
        signal.signal(signal.SIGINT, previous)
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handler)
    return previous


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="private IPv4 address of your own SR11")
    parser.add_argument(
        "--profile-key", default=DEFAULT_DEVICE_ID,
        help="stable local device profile key stored in the library database",
    )
    parser.add_argument(
        "--storage-ordinal", default=1, type=int,
        help="caller-supplied non-negative storage/catalogue generation ordinal",
    )
    parser.add_argument(
        "--output-dir",
        help=(
            "private directory outside the repository for the SQLite database "
            "(default: the app's own folder for this SR11)"
        ),
    )
    parser.add_argument("--storage-label", help="optional storage generation label")
    parser.add_argument("--storage-evidence", help="optional storage evidence note")
    parser.add_argument(
        "--storage-observed-at", help="optional ISO timestamp for the storage evidence",
    )
    parser.add_argument("--port", type=int, default=12100)
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="per-request socket timeout in seconds (0..60)")
    parser.add_argument(
        "--listing-deadline", type=float, default=180.0,
        help="bounded deadline for each catalogue context in seconds (0..600)",
    )
    parser.add_argument(
        "--overall-timeout", type=float, default=1800.0,
        help="bounded overall run deadline in seconds (0..7200)",
    )
    parser.add_argument("--page-delay", type=float, default=0.05,
                        help="conservative delay between library pages (0..5)")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="validate arguments and show the read-only command set without connecting",
    )
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        config = build_config(args)
    except (OSError, ValueError) as exc:
        print(f"catalogue refresh configuration failed: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps(_dry_run_payload(config), indent=2, ensure_ascii=False))
        return 0

    cancel_event = threading.Event()
    interrupts = {"count": 0}
    previous = None
    try:
        previous = _install_cancel_handler(cancel_event, interrupts)
    except ValueError:
        # Signal handlers are only installable from the main thread; the
        # runner still has bounded timeouts and a caller-provided event.
        previous = None
    try:
        summary = CatalogueRefreshRunner(
            config, cancel_event=cancel_event,
        ).run()
    except KeyboardInterrupt:
        print(
            "Catalogue refresh interrupted; the connection was released. "
            "No new generation is reported as published.",
            file=sys.stderr,
        )
        return 130
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if summary["success"]:
        return 0
    if interrupts["count"] and summary["outcome"] == "cancelled":
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
