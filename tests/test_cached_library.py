"""Offline tests for the cached-library backend and macOS local API."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from streamsr11.artwork import ArtworkStore
from streamsr11.cached_library import (
    CachedLibrary,
    CachedLibraryNotFound,
)
from streamsr11.live_controller import LivePlaybackController
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_import import CatalogueSnapshot
from streamsr11.library_query import LibraryQuery
from streamsr11.library_store import (
    DeviceProfile,
    LibraryStore,
    StorageGeneration,
)
from streamsr11.service import (
    DeviceConfig,
    NowPlaying,
    ServiceBusy,
    ServiceConfig,
    ServiceNotRunning,
    ServiceState,
    ServiceStatus,
)
from unittest import mock

from tests.test_artwork import image_bytes


def _result(context, rows):
    return PaginationResult(
        context=context,
        rows=tuple(rows),
        reported_total=len(rows),
        retrieved_count=len(rows),
        pages=1,
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def _snapshot(albums):
    """Build a synthetic catalogue.

    ``albums`` is a list of ``(album_name, [(title, artist, metadata), ...])``.
    """
    all_songs = []
    album_tracks = {}
    album_rows = []
    artist_names = set()
    genre_names = set()
    next_id = 1
    for album_name, tracks in albums:
        track_rows = []
        for title, artist, metadata in tracks:
            track = Track(next_id, title, artist, metadata=metadata)
            all_songs.append(track)
            track_rows.append(
                Track(next_id, title, artist, album=album_name, metadata=metadata)
            )
            artist_names.add(artist)
            if metadata.get("genre"):
                genre_names.add(metadata["genre"])
            next_id += 1
        album_rows.append(Album(album_name, len(tracks)))
        album_tracks[album_name] = _result(
            BrowseContext.ALBUM_TRACKS, track_rows,
        )
    return CatalogueSnapshot(
        device=DeviceProfile(
            "mac-profile", display_name="Mac Fixture",
            host="127.0.0.1", port=12100,
        ),
        storage=StorageGeneration(1, "udisk1"),
        all_songs=_result(BrowseContext.ALL_SONGS, all_songs),
        albums=_result(BrowseContext.ALBUM, album_rows),
        artists=_result(
            BrowseContext.ARTIST,
            [Artist(name, 1) for name in sorted(artist_names)],
        ),
        genres=_result(
            BrowseContext.GENRE,
            [Genre(name, 1) for name in sorted(genre_names)],
        ),
        album_tracks=album_tracks,
    )


def fixture_albums():
    return [
        ("Zeta Album", [
            ("Zeta Track", "Zeta Artist", {
                "genre": "Rock", "duration_ms": 200000,
                "track_number": 1, "file_format": "FLAC",
                "sample_rate_hz": 44100, "bit_depth": 16,
            }),
        ]),
        ("Alpha Album", [
            ("Alpha Track", "Alpha Artist", {
                "genre": "Jazz", "duration_ms": 225000,
                "track_number": 2, "disc_number": 1, "file_format": "FLAC",
                "sample_rate_hz": 96000, "bit_depth": 24,
            }),
        ]),
        ("Café del Mar", [
            ("Jóga", "Fjörd", {
                "genre": "Electronic", "duration_ms": 300000,
                "track_number": 1, "file_format": "FLAC",
                "sample_rate_hz": 44100, "bit_depth": 16,
            }),
        ]),
        ("Shared Album", [
            ("Shared One", "Artist A", {"genre": "Rock"}),
        ]),
        ("Shared Album", [
            ("Shared Two", "Artist B", {"genre": "Rock"}),
        ]),
    ]


class CachedLibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        self.library = MusicLibrary(self.catalogue)
        self.library.import_catalogue(_snapshot(fixture_albums()))
        self.library.close()
        self._import_alpha_artwork()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.art_db, artwork_dir=self.art_dir,
        )
        self.addCleanup(self.cached.close)

    def _import_alpha_artwork(self):
        store = LibraryStore.open_read_only(self.catalogue)
        try:
            query = LibraryQuery(store, device_profile_key="mac-profile")
            album = query.find_albums("Alpha Album")[0]
            identity = query.album_identity(album.id)
        finally:
            store.close()
        image = self.directory / "alpha.png"
        image.write_bytes(image_bytes("PNG", (40, 30)))
        artwork = ArtworkStore(self.art_db, self.art_dir).open()
        try:
            artwork.import_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact=album.name,
                album_identity=identity.key,
                image_path=image,
            )
        finally:
            artwork.close()

    def test_health_and_stats(self):
        health = self.cached.health()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["counts"]["tracks"], 5)
        self.assertEqual(health["counts"]["albums"], 5)
        self.assertTrue(health["artwork"]["available"])
        stats = self.cached.stats()
        self.assertEqual(stats["generation"], 1)
        self.assertEqual(stats["track_count"], 5)
        self.assertEqual(stats["artwork"]["total_albums"], 5)
        self.assertEqual(stats["artwork"]["with_artwork"], 1)
        self.assertEqual(stats["artwork"]["ambiguous_albums"], 2)

    def test_albums_sorted_alphabetically(self):
        page = self.cached.albums(limit=10)
        names = [item["name"] for item in page["items"]]
        self.assertEqual(
            names,
            ["Alpha Album", "Café del Mar", "Shared Album", "Shared Album", "Zeta Album"],
        )
        self.assertEqual(page["total"], 5)
        alpha = page["items"][0]
        self.assertTrue(alpha["artwork"]["available"])
        zeta = page["items"][-1]
        self.assertFalse(zeta["artwork"]["available"])
        self.assertIsNone(zeta["artwork"]["thumbnail_url"])

    def test_album_detail_and_format(self):
        page = self.cached.albums(limit=10)
        alpha = next(item for item in page["items"] if item["name"] == "Alpha Album")
        detail = self.cached.album(alpha["id"])
        self.assertEqual(detail["album"]["name"], "Alpha Album")
        self.assertEqual(len(detail["tracks"]), 1)
        track = detail["tracks"][0]
        self.assertEqual(track["title"], "Alpha Track")
        self.assertEqual(track["duration_ms"], 225000)
        self.assertEqual(track["sample_rate_hz"], 96000)
        self.assertEqual(track["bit_depth"], 24)
        self.assertEqual(track["file_format"], "FLAC")
        self.assertEqual(detail["total_duration_ms"], 225000)

    def test_artists_and_artist_detail(self):
        page = self.cached.artists(limit=10)
        names = [item["name"] for item in page["items"]]
        self.assertIn("Fjörd", names)
        fjord = next(item for item in page["items"] if item["name"] == "Fjörd")
        self.assertEqual(fjord["album_count"], 1)
        detail = self.cached.artist(fjord["id"])
        self.assertEqual(detail["artist"]["name"], "Fjörd")
        self.assertEqual(detail["albums"][0]["name"], "Café del Mar")
        self.assertEqual(detail["tracks"][0]["title"], "Jóga")

    def test_genres_and_genre_detail(self):
        page = self.cached.genres(limit=10)
        names = [item["name"] for item in page["items"]]
        self.assertEqual(names, ["Electronic", "Jazz", "Rock"])
        rock = next(item for item in page["items"] if item["name"] == "Rock")
        detail = self.cached.genre(rock["id"])
        self.assertEqual(detail["genre"]["name"], "Rock")
        self.assertGreaterEqual(len(detail["albums"]), 1)
        self.assertGreaterEqual(len(detail["tracks"]), 1)

    def test_tracks_pagination_and_search(self):
        first = self.cached.tracks(limit=2, offset=0)
        second = self.cached.tracks(limit=2, offset=2)
        self.assertEqual(first["total"], 5)
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(len(second["items"]), 2)
        self.assertNotEqual(
            [item["id"] for item in first["items"]],
            [item["id"] for item in second["items"]],
        )
        search = self.cached.tracks(search="jóga", limit=10)
        self.assertEqual(len(search["items"]), 1)
        self.assertEqual(search["items"][0]["title"], "Jóga")
        upper = self.cached.search("JÓGA", limit=10)
        self.assertEqual(len(upper["tracks"]), 1)

    def test_selection_preview_and_track_by_device(self):
        tracks = self.cached.tracks(limit=10)["items"]
        alpha = next(item for item in tracks if item["title"] == "Alpha Track")
        self.assertEqual(alpha["album_id"], self.cached.albums(limit=10)["items"][0]["id"])
        preview = self.cached.selection_preview(alpha["device_track_id"])
        self.assertEqual(preview["generation_id"], 1)
        self.assertEqual(preview["title"], "Alpha Track")
        self.assertEqual(preview["device_track_id"], alpha["device_track_id"])
        self.assertTrue(preview["verified"])
        self.assertGreaterEqual(preview["all_songs_position"], 0)
        by_device = self.cached.track_by_device_id(alpha["device_track_id"])
        self.assertEqual(by_device["title"], "Alpha Track")
        self.assertEqual(by_device["album_id"], alpha["album_id"])

    def test_artwork_thumbnail_and_missing_placeholder(self):
        page = self.cached.albums(limit=10)
        alpha = next(item for item in page["items"] if item["name"] == "Alpha Album")
        data, media_type, sha256 = self.cached.artwork_thumbnail(alpha["id"])
        self.assertEqual(media_type, "image/png")
        self.assertGreater(len(data), 0)
        self.assertTrue(sha256)
        zeta = next(item for item in page["items"] if item["name"] == "Zeta Album")
        with self.assertRaises(CachedLibraryNotFound):
            self.cached.artwork_thumbnail(zeta["id"])

    def test_no_filesystem_paths_in_json(self):
        payloads = [
            self.cached.health(), self.cached.stats(),
            self.cached.albums(limit=10),
            self.cached.album(self.cached.albums(limit=1)["items"][0]["id"]),
            self.cached.artists(limit=10), self.cached.genres(limit=10),
            self.cached.tracks(limit=10), self.cached.search("a", limit=10),
        ]
        encoded = json.dumps(payloads)
        for forbidden in (
            str(self.catalogue), str(self.art_db), str(self.art_dir),
            "file_path", "stored_path", "raw_json",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_missing_catalogue_reports_unavailable(self):
        cached = CachedLibrary(
            self.directory / "missing.sqlite", profile_key="mac-profile",
        )
        self.addCleanup(cached.close)
        health = cached.health()
        self.assertEqual(health["status"], "unavailable")
        self.assertIn("not found", health["error"])
        with self.assertRaises(Exception):
            cached.albums()

    def test_old_artwork_schema_is_reported_but_browsing_works(self):
        import sqlite3
        self.cached.close()
        connection = sqlite3.connect(str(self.art_db))
        try:
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()
        cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.art_db, artwork_dir=self.art_dir,
        )
        self.addCleanup(cached.close)
        health = cached.health()
        self.assertEqual(health["status"], "ok")
        self.assertFalse(health["artwork"]["available"])
        self.assertIn("requires migration", health["artwork"]["error"])
        self.assertEqual(len(cached.albums(limit=10)["items"]), 5)


class GenerationConsistencyTests(unittest.TestCase):
    def test_generation_refresh_invalidates_cached_entities(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            catalogue = directory / "catalogue.sqlite"
            first = [(
                "Gen One", [
                    (f"Track {index}", "Artist One", {"genre": "Rock"})
                    for index in range(1, 6)
                ],
            )]
            library = MusicLibrary(catalogue)
            library.import_catalogue(_snapshot(first))
            library.close()
            cached = CachedLibrary(catalogue, profile_key="mac-profile")
            try:
                self.assertEqual(cached.stats()["generation"], 1)
                self.assertEqual(
                    [item["name"] for item in cached.albums(limit=10)["items"]],
                    ["Gen One"],
                )
                self.assertEqual(cached.tracks(limit=10)["total"], 5)
                first_generation = cached.current_generation_id()

                second = [(
                    "Gen Two", [
                        ("Replacement", "Artist Two", {"genre": "Jazz"}),
                    ],
                )]
                library = MusicLibrary(catalogue)
                library.import_catalogue(_snapshot(second))
                library.close()

                stats = cached.stats()
                self.assertEqual(stats["generation"], 2)
                self.assertEqual(stats["track_count"], 1)
                self.assertNotEqual(cached.current_generation_id(), first_generation)
                albums = cached.albums(limit=10)["items"]
                self.assertEqual([item["name"] for item in albums], ["Gen Two"])
                tracks = cached.tracks(limit=10)
                self.assertEqual(tracks["total"], 1)
                self.assertEqual(tracks["items"][0]["title"], "Replacement")
                preview = cached.selection_preview(1)
                self.assertEqual(preview["generation_id"], 2)
                self.assertEqual(preview["title"], "Replacement")
                with self.assertRaises(Exception):
                    cached.selection_preview(5)
            finally:
                cached.close()


def _now_playing(track_id=1, work_mode="LOCAL", track_freshness="fresh"):
    return NowPlaying(
        track_id=track_id, pos_id=1, title="Current", artist="Artist",
        album="Album", state=1, progress_ms=1000, work_mode=work_mode,
        track_observed_at=1.0, state_observed_at=1.0,
        progress_observed_at=1.0, track_freshness=track_freshness,
        state_freshness="fresh", progress_freshness="fresh",
        progress_provisional=False, track_provenance="observed",
        state_provenance="observed", progress_provenance="observed",
        connected=True, generation=1, disconnected_at=None,
        conflict_reason=None, estimated_progress_ms=None,
        stale_frame_count=0,
    )


class FakeService:
    def __init__(self, *, current_track_id=1, work_mode="LOCAL",
                 track_freshness="fresh"):
        self.select_calls = 0
        self.play_calls = 0
        self.current_track_id = current_track_id
        self.work_mode = work_mode
        self.track_freshness = track_freshness
        self.select_requests = []

    def start(self):
        return None

    def shutdown(self, *, timeout=10.0):
        return None

    def status(self):
        return None

    def warm_storage(self, *, readiness_timeout=8.0, poll_interval=0.5):
        self.warm_calls = getattr(self, "warm_calls", 0) + 1
        self.last_readiness_timeout = readiness_timeout
        return {
            "ready": True,
            "readiness_path": "warm-root-visible",
            "total_seconds": 0.1,
            "observation_restored": True,
        }

    def now_playing(self):
        return _now_playing(
            self.current_track_id, self.work_mode, self.track_freshness,
        )

    def capabilities(self):
        return None

    def uncertainty(self):
        return None

    def command_outcome(self, request_id):
        return None

    def subscribe(self, *, max_buffer=None):
        raise RuntimeError("not used")

    def play(self, *, request_id=None):
        self.play_calls += 1
        return {}

    def pause(self, *, request_id=None):
        return {}

    def next_track(self, *, request_id=None):
        return {}

    def previous_track(self, *, request_id=None):
        return {}

    def seek(self, position_ms, *, request_id=None,
             require_pre_seek_progress=False, pre_seek_margin_ms=10000, expected_track_id=None):
        return {}

    def select_track(self, request):
        self.select_calls += 1
        self.select_requests.append(request)
        return {}

    def library(self, request, *, cancel=None):
        return {}


class SelectionAPITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        self.library = MusicLibrary(self.catalogue)
        self.library.import_catalogue(_snapshot(fixture_albums()))
        self.library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
        )
        self.service = FakeService()
        self.api = LocalHTTPAPI(
            service=self.service,
            config=HTTPAPIConfig(
                host="127.0.0.1", port=0, token="test-token",
                shutdown_service=False,
            ),
            cached_library=self.cached,
        )
        self.api.start()
        self.addCleanup(self._stop)
        self.port = self.api.port

    def _stop(self):
        self.api.stop(timeout=2)
        self.cached.close()

    def request(self, path, body):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            payload = json.dumps(body).encode("utf-8")
            connection.request(
                "POST", path, body=payload,
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def _selection(self, generation):
        tracks = self.cached.tracks(limit=10)["items"]
        track = next(item for item in tracks if item["title"] == "Alpha Track")
        preview = self.cached.selection_preview(track["device_track_id"])
        return {
            "context": "all_songs",
            "position": preview["all_songs_position"],
            "expected_title": preview["title"],
            "expected_id": preview["device_track_id"],
            "expected_total": preview["all_songs_total"],
            "expected_generation_id": generation,
            "fast": True,
            "fallback_to_full": False,
            "reject_current_track": True,
            "request_id": f"req-{generation}",
        }

    def test_stale_generation_rejected_before_service_call(self):
        status, body = self.request(
            "/v1/commands/select", self._selection(1),
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.service.select_calls, 1)
        status, body = self.request(
            "/v1/commands/select", self._selection(999),
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "stale_catalogue")
        self.assertEqual(self.service.select_calls, 1)

    def test_app_select_valid_and_reused_device_id_rejected(self):
        # Current generation 1 row.
        tracks = self.cached.tracks(limit=10)["items"]
        current = tracks[0]
        body = {
            "expected_generation_id": current["generation_id"],
            "expected_profile_key": current["device_profile_key"],
            "expected_device_track_id": current["device_track_id"],
            "expected_title": current["title"],
            "expected_total": self.cached.stats()["track_count"],
            "request_id": "req-current",
        }
        status, response = self.request("/v1/app/select", body)
        self.assertEqual(status, 200)
        self.assertEqual(self.service.select_calls, 1)

        # Publish generation 2 that reuses device ID 1 for a different track.
        old = next(
            item for item in tracks if item["device_track_id"] == 1
        )
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot([(
            "Replacement Album", [
                ("Replacement", "New Artist", {"genre": "Rock"}),
            ],
        )]))
        library.close()
        self.cached.stats()
        stale_body = {
            "expected_generation_id": old["generation_id"],
            "expected_profile_key": old["device_profile_key"],
            "expected_device_track_id": old["device_track_id"],
            "expected_title": old["title"],
            "expected_total": 5,
            "request_id": "req-stale-generation",
        }
        status, response = self.request("/v1/app/select", stale_body)
        self.assertEqual(status, 409)
        self.assertIn(
            json.loads(response)["error"],
            ("stale_catalogue", "stale_selection"),
        )
        self.assertEqual(self.service.select_calls, 1)

        # Same current generation, but the displayed title does not match the
        # reused device ID: identity mismatch is rejected before the service.
        current = self.cached.tracks(limit=10)["items"][0]
        mismatch_body = {
            "expected_generation_id": current["generation_id"],
            "expected_profile_key": current["device_profile_key"],
            "expected_device_track_id": current["device_track_id"],
            "expected_title": "Wrong Title",
            "expected_total": 1,
            "request_id": "req-stale-identity",
        }
        status, response = self.request("/v1/app/select", mismatch_body)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(response)["error"], "stale_selection")
        self.assertEqual(self.service.select_calls, 1)

    def test_service_ready_route_reports_storage_readiness(self):
        status, raw = self.request(
            "/v1/service/ready", {"readiness_timeout": 5},
        )
        body = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertTrue(body["ready"])
        self.assertEqual(self.service.warm_calls, 1)
        self.assertEqual(self.service.last_readiness_timeout, 5.0)

    def test_service_ready_route_rejects_invalid_timeout(self):
        status, raw = self.request(
            "/v1/service/ready", {"readiness_timeout": 0},
        )
        body = json.loads(raw)
        self.assertEqual(status, 422)
        self.assertEqual(body["error"], "invalid_body")

    def test_native_route_uses_fast_when_local_current_track_exists(self):
        tracks = self.cached.tracks(limit=10)["items"]
        current = tracks[0]
        body = {
            "expected_generation_id": current["generation_id"],
            "expected_profile_key": current["device_profile_key"],
            "expected_device_track_id": current["device_track_id"],
            "expected_title": current["title"],
            "expected_total": self.cached.stats()["track_count"],
            "request_id": "req-fast",
        }
        status, _ = self.request("/v1/app/select", body)
        self.assertEqual(status, 200)
        request = self.service.select_requests[-1]
        self.assertTrue(request.fast)
        self.assertFalse(request.allow_cold_start)
        self.assertTrue(request.reject_current_track)
        self.assertEqual(request.listing_deadline, 120.0)

    def test_native_route_stale_local_identity_uses_targeted_selection(self):
        for freshness in ("stale", "unknown", "estimated", "conflicting"):
            with self.subTest(freshness=freshness):
                self.service.current_track_id = 1
                self.service.work_mode = "LOCAL"
                self.service.track_freshness = freshness
                tracks = self.cached.tracks(limit=10)["items"]
                current = tracks[0]
                body = {
                    "expected_generation_id": current["generation_id"],
                    "expected_profile_key": current["device_profile_key"],
                    "expected_device_track_id": current["device_track_id"],
                    "expected_title": current["title"],
                    "expected_total": self.cached.stats()["track_count"],
                    "request_id": f"req-{freshness}",
                }
                status, _ = self.request("/v1/app/select", body)
                self.assertEqual(status, 200)
                request = self.service.select_requests[-1]
                self.assertTrue(request.fast)
                self.assertTrue(request.allow_cold_start)
                self.assertFalse(request.reject_current_track)
                self.assertFalse(request.fallback_to_full)
                self.assertEqual(request.listing_deadline, 30.0)

    def test_native_route_cold_start_uses_targeted_selection(self):
        self.service.current_track_id = None
        self.service.work_mode = None
        tracks = self.cached.tracks(limit=10)["items"]
        current = tracks[0]
        body = {
            "expected_generation_id": current["generation_id"],
            "expected_profile_key": current["device_profile_key"],
            "expected_device_track_id": current["device_track_id"],
            "expected_title": current["title"],
            "expected_total": self.cached.stats()["track_count"],
            "request_id": "req-cold",
        }
        status, _ = self.request("/v1/app/select", body)
        self.assertEqual(status, 200)
        request = self.service.select_requests[-1]
        self.assertTrue(request.fast)
        self.assertTrue(request.allow_cold_start)
        self.assertFalse(request.reject_current_track)
        self.assertFalse(request.fallback_to_full)
        self.assertEqual(request.listing_deadline, 30.0)

    def test_native_route_non_local_mode_uses_targeted_selection(self):
        self.service.current_track_id = 1
        self.service.work_mode = "AIRPLAY"
        tracks = self.cached.tracks(limit=10)["items"]
        current = tracks[0]
        body = {
            "expected_generation_id": current["generation_id"],
            "expected_profile_key": current["device_profile_key"],
            "expected_device_track_id": current["device_track_id"],
            "expected_title": current["title"],
            "expected_total": self.cached.stats()["track_count"],
            "request_id": "req-nonlocal",
        }
        status, _ = self.request("/v1/app/select", body)
        self.assertEqual(status, 200)
        request = self.service.select_requests[-1]
        self.assertTrue(request.fast)
        self.assertTrue(request.allow_cold_start)
        self.assertFalse(request.reject_current_track)

    def test_missing_generation_is_optional_for_legacy_clients(self):
        body = self._selection(1)
        body.pop("expected_generation_id")
        status, response = self.request("/v1/commands/select", body)
        self.assertEqual(status, 200)
        self.assertEqual(self.service.select_calls, 1)


class LiveControllerTests(unittest.TestCase):
    def test_disconnected_state_and_host_verification(self):
        def config_factory():
            return ServiceConfig(
                device=DeviceConfig("127.0.0.1", 12100, "mac-profile"),
                journal_path=Path("/tmp/streamsr11-live-controller-test.json"),
                scope="mac-profile",
            )

        def reject(host):
            raise ValueError("host mismatch")

        controller = LivePlaybackController(
            config_factory, host_verifier=reject,
        )
        status = controller.status()
        self.assertEqual(status.state, ServiceState.STOPPED)
        self.assertFalse(status.connected)
        self.assertFalse(controller.now_playing().connected)
        self.assertTrue(controller.capabilities().shared_session)
        self.assertFalse(controller.uncertainty().available)
        self.assertIsNone(controller.command_outcome("missing"))
        with self.assertRaises(ServiceNotRunning):
            controller.play()
        with self.assertRaises(ValueError):
            controller.start()
        self.assertEqual(controller.status().state, ServiceState.STOPPED)

    def test_start_and_shutdown_create_one_service(self):
        created = []

        class FakeStreamSR11Service:
            def __init__(self, config, *, session_factory=None):
                self.config = config
                self.started = False
                self.stopped = False
                created.append(self)

            def start(self):
                self.started = True

            def shutdown(self, *, timeout=10.0):
                self.stopped = True

            def status(self):
                return ServiceState.RUNNING

            def now_playing(self):
                return None

            def capabilities(self):
                return None

            def uncertainty(self):
                return None

            def command_outcome(self, request_id):
                return None

            def subscribe(self, *, max_buffer=None):
                return None

            def play(self, *, request_id=None):
                return None

            def pause(self, *, request_id=None):
                return None

            def next_track(self, *, request_id=None):
                return None

            def previous_track(self, *, request_id=None):
                return None

            def seek(self, position_ms, *, request_id=None,
                     require_pre_seek_progress=False,
                     pre_seek_margin_ms=10000, expected_track_id=None):
                return None

            def select_track(self, request):
                return None

            def warm_storage(self, *, readiness_timeout=8.0,
                             poll_interval=0.5):
                return {"ready": True, "readiness_timeout": readiness_timeout}

            def library(self, request, *, cancel=None):
                return None

        def config_factory():
            return ServiceConfig(
                device=DeviceConfig("127.0.0.1", 12100, "mac-profile"),
                journal_path=Path("/tmp/streamsr11-live-controller-test.json"),
                scope="mac-profile",
            )

        with mock.patch(
            "streamsr11.live_controller.StreamSR11Service", FakeStreamSR11Service,
        ):
            controller = LivePlaybackController(config_factory)
            self.assertEqual(len(created), 0)
            controller.start()
            self.assertEqual(len(created), 1)
            self.assertTrue(created[0].started)
            readiness = controller.warm_storage(readiness_timeout=5.0)
            self.assertTrue(readiness["ready"])
            self.assertEqual(readiness["readiness_timeout"], 5.0)
            controller.start()
            self.assertEqual(len(created), 1)
            controller.shutdown()
            self.assertTrue(created[0].stopped)
            self.assertEqual(controller.status().state, ServiceState.STOPPED)
            with self.assertRaises(ServiceNotRunning):
                controller.warm_storage()


class LiveControllerShutdownTests(unittest.TestCase):
    class FakeService:
        created = []
        fail_shutdowns = 1

        def __init__(self, config, *, session_factory=None):
            self.config = config
            self.started = False
            self.stopped = False
            LiveControllerShutdownTests.FakeService.created.append(self)

        def start(self):
            self.started = True

        def shutdown(self, *, timeout=10.0):
            if LiveControllerShutdownTests.FakeService.fail_shutdowns > 0:
                LiveControllerShutdownTests.FakeService.fail_shutdowns -= 1
                raise ServiceBusy("synthetic shutdown busy")
            self.stopped = True

        def status(self):
            return ServiceStatus(
                state=(
                    ServiceState.STOPPED if self.stopped
                    else ServiceState.RUNNING
                ),
                device=self.config.device,
                connected=not self.stopped,
                generation=1,
                observation_active=not self.stopped,
                observation_suspended=False,
                busy=False,
                blocking_uncertainty=False,
                pending_commit=False,
                journal_revision=1,
                last_error=None,
            )

        def now_playing(self):
            return None

        def capabilities(self):
            return None

        def uncertainty(self):
            return None

        def command_outcome(self, request_id):
            return None

        def subscribe(self, *, max_buffer=None):
            return None

        def play(self, *, request_id=None):
            return None

        def pause(self, *, request_id=None):
            return None

        def next_track(self, *, request_id=None):
            return None

        def previous_track(self, *, request_id=None):
            return None

        def seek(self, position_ms, *, request_id=None,
                 require_pre_seek_progress=False,
                 pre_seek_margin_ms=10000, expected_track_id=None):
            return None

        def select_track(self, request):
            return None

        def library(self, request, *, cancel=None):
            return None

    def setUp(self):
        self.FakeService.created = []
        self.FakeService.fail_shutdowns = 1

    def _config_factory(self):
        return ServiceConfig(
            device=DeviceConfig("127.0.0.1", 12100, "mac-profile"),
            journal_path=Path("/tmp/streamsr11-live-controller-test.json"),
            scope="mac-profile",
        )

    def test_shutdown_failure_retains_service_and_retry_succeeds(self):
        with mock.patch(
            "streamsr11.live_controller.StreamSR11Service", self.FakeService,
        ):
            controller = LivePlaybackController(self._config_factory)
            controller.start()
            self.assertEqual(len(self.FakeService.created), 1)
            with self.assertRaises(ServiceBusy):
                controller.shutdown()
            # The original service is retained and still reports RUNNING.
            self.assertEqual(controller.status().state, ServiceState.RUNNING)
            # A new start must not construct a replacement service.
            controller.start()
            self.assertEqual(len(self.FakeService.created), 1)
            # A retry can safely complete cleanup.
            controller.shutdown()
            self.assertEqual(controller.status().state, ServiceState.STOPPED)
            self.assertTrue(self.FakeService.created[0].stopped)
            # A subsequent start creates exactly one new service.
            controller.start()
            self.assertEqual(len(self.FakeService.created), 2)
            self.assertTrue(self.FakeService.created[1].started)
            controller.shutdown()

    def test_concurrent_lifecycle_transitions_are_rejected(self):
        self.FakeService.fail_shutdowns = 0
        entered = threading.Event()
        gate = threading.Event()
        fake = self.FakeService

        class BlockingService(fake):
            def start(self):
                entered.set()
                gate.wait(5)
                super().start()

        with mock.patch(
            "streamsr11.live_controller.StreamSR11Service", BlockingService,
        ):
            controller = LivePlaybackController(self._config_factory)
            thread = threading.Thread(target=controller.start)
            thread.start()
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ServiceBusy):
                controller.shutdown()
            with self.assertRaises(ServiceBusy):
                controller.start()
            gate.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(controller.status().state, ServiceState.RUNNING)
            controller.shutdown()

    def test_playback_rejected_while_shutting_down(self):
        self.FakeService.fail_shutdowns = 0
        with mock.patch(
            "streamsr11.live_controller.StreamSR11Service", self.FakeService,
        ):
            controller = LivePlaybackController(self._config_factory)
            controller.start()
            controller._shutting_down = True
            try:
                with self.assertRaises(ServiceBusy):
                    controller.play()
                with self.assertRaises(ServiceBusy):
                    controller.shutdown()
            finally:
                controller._shutting_down = False
            controller.shutdown()


class OfflineOnlyBackendTests(unittest.TestCase):
    def test_offline_only_environment_disables_device_contact(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            catalogue = directory / "sr11" / "library.sqlite"
            catalogue.parent.mkdir()
            library = MusicLibrary(catalogue)
            library.import_catalogue(_snapshot(fixture_albums()))
            library.close()
            root = Path(__file__).resolve().parents[1]
            environment = os.environ.copy()
            environment["STREAMSR11_OFFLINE_ONLY"] = "1"
            process = subprocess.Popen(
                [
                    sys.executable, str(root / "tools/macos_backend.py"),
                    "--devices-root", str(directory),
                    "--host", "127.0.0.1",
                    "--token", "test-token",
                ],
                cwd=str(root), env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.PIPE, text=True,
            )
            try:
                handshake = json.loads(process.stdout.readline())
                self.assertTrue(handshake["offline_only"])
                connection = HTTPConnection(
                    "127.0.0.1", handshake["port"], timeout=5,
                )
                try:
                    connection.request(
                        "POST", "/v1/service/start", body=b"{}",
                        headers={
                            "Authorization": "Bearer test-token",
                            "Content-Type": "application/json",
                        },
                    )
                    response = connection.getresponse()
                    body = json.loads(response.read())
                finally:
                    connection.close()
                self.assertEqual(response.status, 422)
                self.assertIn(
                    "disabled for offline verification", body["message"],
                )
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for stream in (process.stdin, process.stdout, process.stderr):
                    try:
                        stream.close()
                    except Exception:
                        pass


class StaleArtworkTests(unittest.TestCase):
    def test_stale_identity_does_not_show_old_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            catalogue = directory / "catalogue.sqlite"
            art_db = directory / "artwork.sqlite"
            art_dir = directory / "artwork"
            original = [(
                "Same Name", [
                    ("Original", "Original Artist", {"genre": "Rock"}),
                ],
            )]
            library = MusicLibrary(catalogue)
            library.import_catalogue(_snapshot(original))
            library.close()
            store = LibraryStore.open_read_only(catalogue)
            try:
                query = LibraryQuery(store, device_profile_key="mac-profile")
                album = query.find_albums("Same Name")[0]
                identity = query.album_identity(album.id)
            finally:
                store.close()
            image = directory / "cover.png"
            image.write_bytes(image_bytes("PNG", (20, 20)))
            artwork = ArtworkStore(art_db, art_dir).open()
            try:
                artwork.import_album_artwork(
                    device_profile_key="mac-profile",
                    album_name_exact=album.name,
                    album_identity=identity.key,
                    image_path=image,
                )
            finally:
                artwork.close()
            replacement = [(
                "Same Name", [
                    ("Replacement", "Replacement Artist", {"genre": "Jazz"}),
                ],
            )]
            library = MusicLibrary(catalogue)
            library.import_catalogue(_snapshot(replacement))
            library.close()
            cached = CachedLibrary(
                catalogue, profile_key="mac-profile",
                artwork_db_path=art_db, artwork_dir=art_dir,
            )
            try:
                page = cached.albums(limit=10)
                self.assertEqual(len(page["items"]), 1)
                self.assertFalse(page["items"][0]["artwork"]["available"])
                with self.assertRaises(CachedLibraryNotFound):
                    cached.artwork_thumbnail(page["items"][0]["id"])
            finally:
                cached.close()


class LocalLibraryAPITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        self.library = MusicLibrary(self.catalogue)
        self.library.import_catalogue(_snapshot(fixture_albums()))
        self.library.close()
        store = LibraryStore.open_read_only(self.catalogue)
        try:
            query = LibraryQuery(store, device_profile_key="mac-profile")
            album = query.find_albums("Alpha Album")[0]
            identity = query.album_identity(album.id)
        finally:
            store.close()
        image = self.directory / "alpha.png"
        image.write_bytes(image_bytes("PNG", (40, 30)))
        artwork = ArtworkStore(self.art_db, self.art_dir).open()
        try:
            artwork.import_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact=album.name,
                album_identity=identity.key,
                image_path=image,
            )
        finally:
            artwork.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.art_db, artwork_dir=self.art_dir,
        )
        self.api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(
                host="127.0.0.1", port=0, token="test-token",
                allowed_origins=("http://allowed.test",),
                shutdown_service=False,
            ),
            cached_library=self.cached,
        )
        self.api.start()
        self.addCleanup(self._stop)
        self.port = self.api.port

    def _stop(self):
        self.api.stop(timeout=2)
        self.cached.close()

    def request(self, path, *, token="test-token", host=None, origin=None,
                extra_headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if host is not None:
            headers["Host"] = host
        if origin is not None:
            headers["Origin"] = origin
        if extra_headers:
            headers.update(extra_headers)
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            body = response.read()
            return response.status, dict(response.getheaders()), body
        finally:
            connection.close()

    def test_local_endpoints(self):
        for path in (
            "/v1/local/health", "/v1/local/stats",
            "/v1/local/albums?limit=3", "/v1/local/artists?limit=3",
            "/v1/local/genres?limit=3", "/v1/local/tracks?limit=3",
            "/v1/local/search?q=a&limit=3",
            "/v1/local/search?q=a&limit=500&offset=1&scope=tracks",
        ):
            status, headers, body = self.request(path)
            self.assertEqual(status, 200, path)
            self.assertIn("application/json", headers["Content-Type"])
        status, headers, body = self.request("/v1/local/albums?limit=10")
        albums = json.loads(body)["items"]
        alpha = next(item for item in albums if item["name"] == "Alpha Album")
        status, headers, body = self.request(
            f"/v1/local/albums/{alpha['id']}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["album"]["name"], "Alpha Album")

    def test_artwork_content_type_and_etag(self):
        status, headers, body = self.request("/v1/local/albums?limit=10")
        albums = json.loads(body)["items"]
        alpha = next(item for item in albums if item["name"] == "Alpha Album")
        status, headers, body = self.request(alpha["artwork"]["thumbnail_url"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertIn("ETag", headers)
        self.assertGreater(len(body), 0)
        status, headers, body = self.request(
            alpha["artwork"]["thumbnail_url"],
            extra_headers={"If-None-Match": headers["ETag"]},
        )
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")

    def test_missing_artwork_returns_404(self):
        status, headers, body = self.request("/v1/local/albums?limit=10")
        albums = json.loads(body)["items"]
        zeta = next(item for item in albums if item["name"] == "Zeta Album")
        status, headers, body = self.request(f"/v1/local/artwork/{zeta['id']}")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")

    def test_security_and_offline_service_routes(self):
        status, _, _ = self.request("/v1/local/health", token=None)
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "/v1/local/health", host="evil.example",
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "/v1/local/health", origin="http://evil.test",
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "/v1/local/health", origin="http://allowed.test",
        )
        self.assertEqual(status, 200)
        status, _, body = self.request("/v1/status")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["error"], "service_not_running")
        status, _, body = self.request("/v1/events")
        self.assertEqual(status, 503)

    def test_invalid_queries_return_422(self):
        for path in (
            "/v1/local/albums?limit=0",
            "/v1/local/albums?sort=bogus",
            "/v1/local/albums/not-an-id",
            "/v1/local/search?q=",
            "/v1/local/search?q=a&limit=501",
            "/v1/local/search?q=a&offset=-1",
            "/v1/local/search?q=a&scope=bogus",
            "/v1/local/artwork/not-an-id",
        ):
            status, _, body = self.request(path)
            self.assertEqual(status, 422, path)
            self.assertEqual(json.loads(body)["error"], "invalid_request")

    def test_no_filesystem_paths_in_api_json(self):
        status, _, body = self.request("/v1/local/stats")
        text = body.decode("utf-8")
        for forbidden in (
            str(self.catalogue), str(self.art_db), str(self.art_dir),
            "file_path", "stored_path",
        ):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()


class AlbumDeviceOrderTests(unittest.TestCase):
    """Album pages follow the SR11's album order."""

    def _cached(self, albums):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        catalogue = Path(tmp.name) / "catalogue.sqlite"
        library = MusicLibrary(catalogue)
        library.import_catalogue(_snapshot(albums))
        library.close()
        cached = CachedLibrary(catalogue, profile_key="mac-profile")
        self.addCleanup(cached.close)
        return cached

    def _titles(self, cached, name):
        page = cached.albums(limit=50)
        album = next(item for item in page["items"] if item["name"] == name)
        return [track["title"] for track in cached.album(album["id"])["tracks"]]

    def test_untagged_album_uses_device_album_order_not_titles(self):
        cached = self._cached([
            ("Soundtrack", [
                ("Main Titles", "Composer", {}),
                ("Travel Music", "Composer", {}),
                ("'Echoes'", "Composer", {}),
            ]),
        ])
        self.assertEqual(
            self._titles(cached, "Soundtrack"),
            ["Main Titles", "Travel Music", "'Echoes'"],
        )

    def test_device_order_wins_over_title_order_with_track_numbers(self):
        cached = self._cached([
            ("Numbered", [
                ("B Song", "Band", {"track_number": 1}),
                ("A Song", "Band", {"track_number": 2}),
            ]),
        ])
        self.assertEqual(self._titles(cached, "Numbered"), ["B Song", "A Song"])

    def test_ambiguous_album_names_fall_back_to_existing_sort(self):
        cached = self._cached([
            ("Twin", [("Zed", "Artist A", {}), ("Alpha", "Artist A", {})]),
            ("Twin", [("Yak", "Artist B", {})]),
        ])
        page = cached.albums(limit=50)
        for item in page["items"]:
            titles = [t["title"] for t in cached.album(item["id"])["tracks"]]
            self.assertEqual(titles, sorted(titles))
