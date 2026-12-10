#!/usr/bin/env python3
"""Loopback backend for the Tonearm macOS application.

Starts the secured loopback HTTP API.  Cached-library browsing is always
read-only and offline.  A live SR11 service is created only when the client
explicitly connects; it is then stopped on disconnect or backend shutdown.
The first stdout line is a JSON handshake with the bound port and bearer token.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tonearm import __version__  # noqa: E402
from tonearm.cached_library import CachedLibrary  # noqa: E402
from tonearm.client import local_ipv4  # noqa: E402
from tonearm.device_folder import (  # noqa: E402
    DEFAULT_DEVICE_ID,
    DeviceFolder,
)
from tonearm.discovery import DeviceFinder  # noqa: E402
from tonearm.enrichment import (  # noqa: E402
    ArtworkEnrichmentService,
    EnrichmentJobManager,
)
from tonearm.http_api import HTTPAPIConfig, LocalHTTPAPI  # noqa: E402
from tonearm.library_scan import LibraryScanner  # noqa: E402
from tonearm.live_controller import LivePlaybackController  # noqa: E402
from tonearm.queue import PlaybackQueue, QueueStore  # noqa: E402
from tonearm.service import DeviceConfig, ServiceConfig  # noqa: E402
from tonearm.user_library import (  # noqa: E402
    PlayRecorder,
    UserLibrary,
    UserLibraryError,
    UserLibraryStore,
)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device-id", default=DEFAULT_DEVICE_ID,
        help="which SR11's folder to use; also names its profile and journal",
    )
    parser.add_argument(
        "--devices-root", default=os.environ.get("TONEARM_DEVICES_ROOT", ""),
        help=(
            "folder that holds one folder per SR11 (default: Application "
            "Support; TONEARM_DEVICES_ROOT is also accepted)"
        ),
    )
    parser.add_argument(
        "--host", default=os.environ.get("TONEARM_SR11_HOST", ""),
        help="explicit local IPv4 address of the SR11; required only to connect",
    )
    parser.add_argument(
        "--sr11-port", type=int, default=12100,
        help="SR11 TCP port (default 12100)",
    )
    parser.add_argument(
        "--observation-duration", type=float, default=3600.0,
        help="live observation duration in seconds (default 3600)",
    )
    parser.add_argument(
        "--musicbrainz-contact",
        default=os.environ.get("TONEARM_MUSICBRAINZ_CONTACT", ""),
        help=(
            "legitimate maintainer contact (URL or email) included in the "
            "MusicBrainz User-Agent; leave unset if none is available"
        ),
    )
    parser.add_argument(
        "--offline-only", action="store_true",
        help="disable live device contact for automated verification",
    )
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token", help="fixed bearer token (default: random)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    # Everything written from here on is readable only by this user.
    os.umask(0o077)
    folder = DeviceFolder.for_device(
        args.device_id, args.devices_root or None,
    ).ensure()
    artwork_db = folder.artwork_db
    artwork_dir = folder.artwork_dir
    scope = args.device_id
    library = CachedLibrary(
        folder.catalogue,
        profile_key=args.device_id,
        artwork_db_path=artwork_db,
        artwork_dir=artwork_dir,
    )
    offline_only = bool(
        args.offline_only
        or os.environ.get("TONEARM_OFFLINE_ONLY") == "1"
    )

    def config_factory() -> ServiceConfig:
        if offline_only:
            raise ValueError(
                "device contact is disabled for offline verification"
            )
        address = scanner.host
        if not address:
            raise ValueError("enter your SR11's address in Settings before connecting")
        host = local_ipv4(address)
        journal = folder.ensure_journal(scope=scope)
        return ServiceConfig(
            device=DeviceConfig(host, port=args.sr11_port, profile=scope),
            journal_path=journal,
            scope=scope,
            observation_duration=args.observation_duration,
            event_buffer=256,
        )

    def host_verifier(host: str) -> None:
        recorded = library.recorded_host()
        if not recorded:
            raise ValueError(
                "scan this SR11's library before connecting"
            )
        try:
            requested = local_ipv4(host)
            recorded_ip = local_ipv4(recorded)
        except ValueError as exc:
            raise ValueError(
                "the configured SR11 host is not a local IPv4 address"
            ) from exc
        if requested != recorded_ip:
            raise ValueError(
                "Your SR11 had a different address when its music was read; "
                "choose Library > Find My SR11 to use the new one"
            )

    controller = LivePlaybackController(
        config_factory, host_verifier=host_verifier,
    )
    # A successful scan also becomes the address to connect to.
    scanner = LibraryScanner(
        controller=controller, cached_library=library,
        catalogue_path=folder.catalogue, profile_key=args.device_id,
        host=args.host, port=args.sr11_port,
    )
    enrichment = None
    enrichment_jobs = None
    if not offline_only:
        enrichment = ArtworkEnrichmentService(
            cached_library=library,
            artwork_db_path=artwork_db,
            artwork_dir=artwork_dir,
            cache_path=artwork_db.with_name(
                artwork_db.stem + ".metadata-cache.sqlite"
            ),
            maintainer_contact=args.musicbrainz_contact or None,
            # Apple's iTunes catalogue backs up MusicBrainz in the owner's
            # own searches; its matches always need confirmation.
            apple_enabled=True,
        )
        enrichment_jobs = EnrichmentJobManager(enrichment)
    queue = PlaybackQueue(
        library=library,
        controller=controller,
        store=QueueStore(folder.queue_db).open(),
    )
    queue.start()
    user_library = None
    try:
        user_store = UserLibraryStore(folder.user_db).open()
    except UserLibraryError as exc:
        # Browsing and playback keep working without favourites and history.
        print(json.dumps({"warning": str(exc)}), file=sys.stderr, flush=True)
    else:
        recorder = PlayRecorder(
            controller=controller, library=library, store=user_store,
        )
        recorder.start()
        user_library = UserLibrary(
            library=library, store=user_store, recorder=recorder,
        )
    api = LocalHTTPAPI(
        service=controller,
        config=HTTPAPIConfig(
            host="127.0.0.1", port=args.port, token=args.token,
            max_request_bytes=10_485_760,
            shutdown_service=True,
        ),
        cached_library=library,
        enrichment=enrichment,
        enrichment_jobs=enrichment_jobs,
        queue=queue,
        user_library=user_library,
        scanner=None if offline_only else scanner,
        finder=None if offline_only else DeviceFinder(),
    )
    stop = threading.Event()

    def handle_signal(signum, frame):
        stop.set()

    def watch_stdin():
        try:
            sys.stdin.read()
        except Exception:
            pass
        stop.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    threading.Thread(target=watch_stdin, name="stdin-watch", daemon=True).start()
    try:
        api.start()
    except Exception as exc:
        print(
            json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
            file=sys.stderr, flush=True,
        )
        library.close()
        return 1
    print(json.dumps({
        "status": library.health()["status"],
        "host": "127.0.0.1",
        "port": api.port,
        "token": api.token,
        "pid": os.getpid(),
        "version": __version__,
        "live_ready": True,
        "host_configured": bool(args.host),
        "offline_only": offline_only,
    }), flush=True)
    exit_code = 0
    try:
        while not stop.wait(0.5):
            pass
    finally:
        if user_library is not None:
            user_library.close()
        scan_stopped = scanner.close()
        try:
            # Allow an in-flight queue selection to finish instead of
            # abandoning it. The app's own stop bound is slightly longer.
            api.stop(timeout=30.0)
        except Exception as exc:
            print(json.dumps({
                "error": f"queue shutdown incomplete: {exc}",
            }), file=sys.stderr, flush=True)
            # Do not close the library or queue store: an in-flight command may
            # still need them. The caller sees a non-zero exit and the error.
            exit_code = 2
        else:
            if scan_stopped:
                library.close()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
