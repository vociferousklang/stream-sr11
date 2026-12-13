#!/usr/bin/env python3
"""Loopback backend for the Stream SR11 macOS application.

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

from streamsr11 import PROJECT_URL, __version__  # noqa: E402
from streamsr11.cached_library import CachedLibrary  # noqa: E402
from streamsr11.client import local_ipv4  # noqa: E402
from streamsr11.device_folder import (  # noqa: E402
    DEFAULT_DEVICE_ID,
    DeviceFolder,
)
from streamsr11.discovery import DeviceFinder  # noqa: E402
from streamsr11.dlna import DlnaBrowser  # noqa: E402
from streamsr11.dlna_player import DlnaPlayer  # noqa: E402
from streamsr11.enrichment import (  # noqa: E402
    ArtworkEnrichmentService,
    EnrichmentJobManager,
)
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI  # noqa: E402
from streamsr11.library_scan import LibraryScanner  # noqa: E402
from streamsr11.live_controller import LivePlaybackController  # noqa: E402
from streamsr11.queue import PlaybackQueue, QueueStore  # noqa: E402
from streamsr11.service import DeviceConfig, ServiceConfig  # noqa: E402
from streamsr11.song_details import (  # noqa: E402
    SongDetailsError,
    SongDetailsRecorder,
    SongDetailsStore,
)
from streamsr11.playlists import (  # noqa: E402
    PlaylistError,
    PlaylistStore,
    Playlists,
)
from streamsr11.user_library import (  # noqa: E402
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
        "--devices-root", default=os.environ.get("STREAMSR11_DEVICES_ROOT", ""),
        help=(
            "folder that holds one folder per SR11 (default: Application "
            "Support; STREAMSR11_DEVICES_ROOT is also accepted)"
        ),
    )
    parser.add_argument(
        "--host", default=os.environ.get("STREAMSR11_HOST", ""),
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
        default=os.environ.get("STREAMSR11_MUSICBRAINZ_CONTACT", PROJECT_URL),
        help=(
            "maintainer contact (URL or email) included in the MusicBrainz "
            "User-Agent (default: the project's page)"
        ),
    )
    parser.add_argument("--rust-connection", action="store_true",
                        help="use Rust connection recovery and session checks when built")
    parser.add_argument("--rust-playback", action="store_true",
                        help="use Rust LOCAL playback observations and queue policy when built")
    parser.add_argument("--rust-decoder", action="store_true",
                        help="use Rust framing for identity and LOCAL sessions when built")
    parser.add_argument("--rust-search", action="store_true",
                        help="use the local Rust library ranker when built")
    parser.add_argument(
        "--offline-only", action="store_true",
        help="disable live device contact for automated verification",
    )
    parser.add_argument(
        "--dlna-shadow", action="store_true",
        help="compare DLNA timing with the local Rust helper (development only)",
    )
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token", help="fixed bearer token (default: random)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    from streamsr11 import rust_connection, rust_decoder, rust_playback
    rust_connection.configure(args.rust_connection)
    rust_decoder.configure(args.rust_decoder)
    rust_playback.configure(args.rust_playback)
    # Everything written from here on is readable only by this user.
    os.umask(0o077)
    folder = DeviceFolder.for_device(
        args.device_id, args.devices_root or None,
    ).ensure()
    artwork_db = folder.artwork_db
    artwork_dir = folder.artwork_dir
    scope = args.device_id
    song_details = None
    try:
        song_details = SongDetailsStore(folder.song_details_db).open()
    except SongDetailsError as exc:
        # Everything else keeps working without the saved details.
        print(json.dumps({"warning": str(exc)}), file=sys.stderr, flush=True)
    from streamsr11.rust_search import bundled
    library = CachedLibrary(
        folder.catalogue,
        profile_key=args.device_id,
        artwork_db_path=artwork_db,
        artwork_dir=artwork_dir,
        song_details=song_details,
        rust_search=args.rust_search or bundled(),
    )
    offline_only = bool(
        args.offline_only
        or os.environ.get("STREAMSR11_OFFLINE_ONLY") == "1"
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
        )
        enrichment_jobs = EnrichmentJobManager(enrichment)
    queue = PlaybackQueue(
        library=library,
        controller=controller,
        store=QueueStore(folder.queue_db).open(),
    )
    queue.start()
    details_recorder = None
    if song_details is not None:
        details_recorder = SongDetailsRecorder(
            controller=controller, library=library, store=song_details,
        )
        details_recorder.start()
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
    playlists = None
    try:
        playlists = Playlists(
            library=library, store=PlaylistStore(folder.playlists_db).open(),
        )
    except PlaylistError as exc:
        # Everything else keeps working without saved playlists.
        print(json.dumps({"warning": str(exc)}), file=sys.stderr, flush=True)
    dlna = None if offline_only else DlnaBrowser()
    shadow = None
    if args.dlna_shadow and dlna is not None:
        try:
            from streamsr11.dlna_shadow import DlnaShadow
            shadow = DlnaShadow()
        except Exception:
            print(json.dumps({"warning": "DLNA shadow unavailable"}), file=sys.stderr, flush=True)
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
        dlna=dlna,
        playlists=playlists,
        dlna_player=None if dlna is None else DlnaPlayer(dlna, shadow=shadow),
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
        if shadow is not None:
            shadow.close()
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
        if details_recorder is not None:
            details_recorder.close()
        if user_library is not None:
            user_library.close()
        if playlists is not None:
            playlists.close()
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
        if shadow is not None:
            print(json.dumps({"dlna_shadow": shadow.close()}), file=sys.stderr, flush=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
