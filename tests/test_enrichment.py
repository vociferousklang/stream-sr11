"""Offline tests for artwork enrichment orchestration."""
import tempfile
import threading
import unittest
from pathlib import Path

from streamsr11.artwork import ArtworkStore
from streamsr11.cached_library import CachedLibrary
from streamsr11.enrichment import (
    ArtworkEnrichmentService,
    EnrichmentError,
    EnrichmentJobManager,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.metadata import (
    ArtworkUnavailable,
    ProviderThrottled,
    ProviderUnavailable,
)

from tests.test_artwork import image_bytes
from tests.test_cached_library import _snapshot, fixture_albums


RELEASE = {
    "id": "release-alpha",
    "title": "Alpha Album",
    "date": "2020-01-01",
    "country": "GB",
    "track-count": 1,
    "artist-credit": [{"name": "Alpha Artist"}],
    "release-group": {"id": "group-alpha", "primary-type": "Album"},
    "label-info": [{"label": {"name": "Alpha Label"}}],
}

RELEASE_DETAIL = {
    **RELEASE,
    "media": [{"tracks": [{"title": "Alpha Track", "length": 225000}]}],
}

RELEASE_OTHER = {
    "id": "release-other",
    "title": "Alpha Album",
    "date": "2001-01-01",
    "track-count": 1,
    "artist-credit": [{"name": "Alpha Artists"}],
    "release-group": {"id": "group-other", "primary-type": "Album"},
}

RELEASE_OTHER_DETAIL = {
    **RELEASE_OTHER,
    "media": [{"tracks": [{"title": "Alpha Track", "length": 225000}]}],
}


class FakeProvider:
    def __init__(self, *, releases=None, groups=None, details=None,
                 error=None):
        self.releases = list(releases or [])
        self.groups = list(groups or [])
        self.details = dict(details or {})
        self.error = error
        self.calls = []

    def search_releases(self, album_name, artist=None, *, limit=10):
        self.calls.append(("search_releases", album_name, artist))
        if self.error is not None:
            raise self.error
        return list(self.releases)

    def search_release_groups(self, album_name, artist=None, *, limit=10):
        self.calls.append(("search_release_groups", album_name, artist))
        if self.error is not None:
            raise self.error
        return list(self.groups)

    def lookup_release(self, mbid):
        self.calls.append(("lookup_release", mbid))
        return dict(self.details.get(mbid, {}))


class ThrottleOnceProvider(FakeProvider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.throttled = False

    def search_releases(self, album_name, artist=None, *, limit=10):
        if not self.throttled:
            self.throttled = True
            raise ProviderThrottled(
                "rate limited", retry_after=2.0,
                provider="MusicBrainz", http_status=429,
                failure_kind="rate_limited",
            )
        return super().search_releases(
            album_name, artist, limit=limit,
        )


class FakeCoverArt:
    def __init__(self, data=None, *, media_type="image/png", error=None):
        self.data = data if data is not None else image_bytes()
        self.media_type = media_type
        self.error = error
        self.calls = []

    def front_image(self, *, release_id=None, release_group_id=None):
        self.calls.append((release_id, release_group_id))
        if self.error is not None:
            raise self.error
        return self.data, self.media_type, "https://archive.org/cover.png"


class GroupFallbackCoverArt(FakeCoverArt):
    """Exact release has no cover; the release group does."""

    def front_image(self, *, release_id=None, release_group_id=None):
        self.calls.append((release_id, release_group_id))
        if release_id is not None:
            raise ArtworkUnavailable("no exact-release cover")
        return self.data, self.media_type, "https://archive.org/group.png"


class ManualDuringDownloadCover(FakeCoverArt):
    """Simulate a manual import landing while the automatic download runs."""

    def __init__(self, service, album_id, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.service = service
        self.album_id = album_id

    def front_image(self, *, release_id=None, release_group_id=None):
        self.service.import_manual_artwork(
            self.album_id, image_bytes(color=(9, 9, 9)),
            original_name="manual-during-download.png",
        )
        return super().front_image(
            release_id=release_id, release_group_id=release_group_id,
        )


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot(fixture_albums()))
        library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.art_db, artwork_dir=self.art_dir,
        )
        self.addCleanup(self.cached.close)
        self.provider = FakeProvider(
            releases=[RELEASE],
            details={"release-alpha": RELEASE_DETAIL},
        )
        self.cover = FakeCoverArt()
        self.service = ArtworkEnrichmentService(
            cached_library=self.cached,
            artwork_db_path=self.art_db,
            artwork_dir=self.art_dir,
            provider=self.provider,
            cover_art=self.cover,
        )
        self.addCleanup(self.service.close)
        self.alpha_id = next(
            album["id"] for album in self.cached.albums(limit=100)["items"]
            if album["name"] == "Alpha Album"
        )

    def test_exact_match_imports_artwork_and_provenance(self):
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "accepted")
        self.assertTrue(result.artwork_imported)
        album = self.cached.album(self.alpha_id)["album"]
        self.assertTrue(album["artwork"]["available"])
        store = ArtworkStore(self.art_db, self.art_dir).open_read_only()
        try:
            asset = store.get_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=self.cached.album_identity_key(self.alpha_id),
            )
            self.assertIsNotNone(asset)
            self.assertIn("coverartarchive", asset.provenance)
            self.assertFalse(asset.user_selected)
            enrichment = store.get_album_enrichment(
                self.cached.album_identity_key(self.alpha_id),
            )
            self.assertEqual(enrichment.musicbrainz_release_id, "release-alpha")
            self.assertEqual(enrichment.confidence, result.confidence)
        finally:
            store.close()

    def test_ambiguous_match_requires_review_and_imports_nothing(self):
        self.provider.releases = [RELEASE, RELEASE_OTHER]
        self.provider.details = {
            "release-alpha": RELEASE_DETAIL,
            "release-other": RELEASE_OTHER_DETAIL,
        }
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "review")
        self.assertFalse(result.artwork_imported)
        self.assertFalse(
            self.cached.album(self.alpha_id)["album"]["artwork"]["available"]
        )

    def test_existing_artwork_is_preserved(self):
        store = ArtworkStore(self.art_db, self.art_dir).open()
        try:
            original = store.import_album_artwork_bytes(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=self.cached.album_identity_key(self.alpha_id),
                data=image_bytes(color=(10, 20, 30)),
                source="folder",
                provenance="folder-imported",
                original_name="cover.png",
            )
        finally:
            store.close()
        self.cached.invalidate_artwork_cache()
        self.cached.reload_artwork()
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "skipped")
        self.assertFalse(result.artwork_imported)
        album = self.cached.album(self.alpha_id)["album"]
        self.assertTrue(album["artwork"]["available"])
        self.assertEqual(album["artwork"]["sha256"], original.asset.sha256)

    def test_manual_import_is_user_selected(self):
        result = self.service.import_manual_artwork(
            self.alpha_id, image_bytes(color=(1, 2, 3)),
            original_name="manual.png",
        )
        self.assertEqual(result.status, "accepted")
        store = ArtworkStore(self.art_db, self.art_dir).open_read_only()
        try:
            asset = store.get_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=self.cached.album_identity_key(self.alpha_id),
            )
            self.assertTrue(asset.user_selected)
            self.assertEqual(asset.source, "manual")
        finally:
            store.close()

    def test_malformed_artwork_is_rejected(self):
        self.cover.data = b"not an image"
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.artwork_imported)
        self.assertFalse(
            self.cached.album(self.alpha_id)["album"]["artwork"]["available"]
        )

    def test_non_image_content_type_is_rejected(self):
        self.cover.media_type = "text/html"
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "unavailable")
        self.assertFalse(result.artwork_imported)

    def test_throttle_is_reported_without_import(self):
        self.provider.error = ProviderThrottled("slow down")
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "failed")
        self.assertIn("throttled", result.message)
        self.assertFalse(result.artwork_imported)

    def test_provider_unavailable_is_reported(self):
        self.provider.error = ProviderUnavailable("offline")
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "unavailable")
        self.assertIn("unavailable", result.message)

    def test_missing_artwork_listing(self):
        missing = self.service.missing_artwork_albums()
        self.assertTrue(any(item["name"] == "Alpha Album" for item in missing))
        self.service.enrich_album(self.alpha_id)
        missing_after = self.service.missing_artwork_albums()
        self.assertFalse(any(item["name"] == "Alpha Album" for item in missing_after))

    def test_batch_cancellation(self):
        cancel = threading.Event()
        cancel.set()
        progress = self.service.enrich_missing(cancel=cancel)
        self.assertTrue(progress.cancelled)
        self.assertEqual(progress.processed, 0)

    def test_batch_processes_and_reports_progress(self):
        updates = []
        progress = self.service.enrich_missing(
            album_ids=[self.alpha_id],
            on_progress=updates.append,
        )
        self.assertTrue(progress.finished)
        self.assertEqual(progress.found, 1)
        self.assertEqual(progress.processed, 1)
        self.assertTrue(updates)

    def test_job_manager_runs_and_cancels(self):
        manager = EnrichmentJobManager(self.service)
        job_id = manager.start(album_ids=[self.alpha_id])
        job = manager.get(job_id)
        self.assertIsNotNone(job)
        for _ in range(100):
            job = manager.get(job_id)
            if job["status"] != "running":
                break
            import time
            time.sleep(0.01)
        self.assertIn(job["status"], ("finished", "cancelled"))

    def test_find_candidates_does_not_touch_playback(self):
        # The service has no playback dependency; this guards against accidental
        # coupling being introduced later.
        self.assertFalse(hasattr(self.service, "service"))
        self.assertFalse(hasattr(self.service, "coordinator"))


    def test_exact_release_falls_back_to_release_group_cover(self):
        self.service.cover_art = GroupFallbackCoverArt()
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "accepted")
        self.assertTrue(result.artwork_imported)
        store = ArtworkStore(self.art_db, self.art_dir).open_read_only()
        try:
            asset = store.get_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=self.cached.album_identity_key(self.alpha_id),
            )
            self.assertIn("coverartarchive:release_group:group-alpha", asset.provenance)
        finally:
            store.close()

    def test_group_cover_is_found_after_a_detailed_lookup(self):
        # MusicBrainz's release lookup carries no release group here, exactly
        # as with the fields the app asks for.
        provider = self.service.provider
        self.assertTrue(provider.details)
        for payload in provider.details.values():
            payload.pop("release-group", None)
        self.service.cover_art = GroupFallbackCoverArt()
        result = self.service.enrich_album(self.alpha_id)
        self.assertIn(("lookup_release", "release-alpha"), provider.calls)
        self.assertEqual(result.status, "accepted")
        self.assertTrue(result.artwork_imported)

    def test_manual_import_during_download_is_preserved(self):
        self.service.cover_art = ManualDuringDownloadCover(
            self.service, self.alpha_id,
        )
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "skipped")
        self.assertFalse(result.artwork_imported)
        self.assertIn("preserved", result.message)
        store = ArtworkStore(self.art_db, self.art_dir).open_read_only()
        try:
            asset = store.get_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=self.cached.album_identity_key(self.alpha_id),
            )
            self.assertTrue(asset.user_selected)
            self.assertEqual(asset.source, "manual")
        finally:
            store.close()

    def test_store_preserves_manual_artwork_at_update_point(self):
        key = self.cached.album_identity_key(self.alpha_id)
        store = ArtworkStore(self.art_db, self.art_dir).open()
        try:
            manual = store.import_album_artwork_bytes(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=key,
                data=image_bytes(color=(5, 5, 5)),
                source="manual",
                provenance="user-selected",
                original_name="manual.png",
                user_selected=True,
            )
            automatic = store.import_album_artwork_bytes(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=key,
                data=image_bytes(color=(6, 6, 6)),
                source="coverartarchive",
                provenance="coverartarchive:release:r1",
                original_name="auto.png",
                user_selected=False,
            )
            self.assertTrue(automatic.preserved_existing)
            asset = store.get_album_artwork(
                device_profile_key="mac-profile",
                album_name_exact="Alpha Album",
                album_identity=key,
            )
            self.assertEqual(asset.sha256, manual.asset.sha256)
        finally:
            store.close()

    def test_batch_pauses_and_resumes_after_throttling(self):
        self.service.provider = ThrottleOnceProvider(
            releases=[RELEASE],
            details={"release-alpha": RELEASE_DETAIL},
        )
        sleeps = []
        self.service._sleep = lambda seconds: sleeps.append(seconds)
        updates = []
        progress = self.service.enrich_missing(
            album_ids=[self.alpha_id],
            on_progress=lambda value: updates.append(value.as_dict()),
        )
        self.assertTrue(progress.finished)
        self.assertEqual(progress.found, 1)
        self.assertAlmostEqual(sum(sleeps), 2.0, places=1)
        self.assertTrue(any(item["paused"] for item in updates))
        self.assertTrue(any(
            item["provider"] == "MusicBrainz"
            and item["provider_status"] == "HTTP 429"
            for item in updates
        ))
        self.assertFalse(progress.paused)

    def test_batch_bounded_retries_on_persistent_throttling(self):
        self.provider.error = ProviderThrottled(
            "slow down", retry_after=0.1, provider="MusicBrainz",
            http_status=429, failure_kind="rate_limited",
        )
        self.service._sleep = lambda seconds: None
        progress = self.service.enrich_missing(
            album_ids=[self.alpha_id],
        )
        self.assertTrue(progress.finished)
        self.assertEqual(progress.processed, 1)
        self.assertIn("retry limit reached", progress.message)
        self.assertFalse(progress.paused)

    def test_batch_cancellation_during_throttle_pause(self):
        self.provider.error = ProviderThrottled(
            "slow down", retry_after=10.0, provider="MusicBrainz",
            http_status=429, failure_kind="rate_limited",
        )
        cancel = threading.Event()
        self.service._sleep = lambda seconds: cancel.set()
        progress = self.service.enrich_missing(
            album_ids=[self.alpha_id], cancel=cancel,
        )
        self.assertTrue(progress.cancelled)
        self.assertFalse(progress.paused)

    def test_throttling_does_not_cache_unavailable_artwork(self):
        self.provider.error = ProviderThrottled(
            "slow down", retry_after=0.1, provider="MusicBrainz",
            http_status=429, failure_kind="rate_limited",
        )
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failure_kind, "rate_limited")
        self.assertEqual(result.provider, "MusicBrainz")
        self.assertEqual(result.http_status, 429)
        self.assertFalse(
            self.cached.album(self.alpha_id)["album"]["artwork"]["available"]
        )
        self.assertTrue(any(
            item["name"] == "Alpha Album"
            for item in self.service.missing_artwork_albums()
        ))
        self.provider.error = None
        result = self.service.enrich_album(self.alpha_id)
        self.assertEqual(result.status, "accepted")
        self.assertTrue(result.artwork_imported)

    def test_repeated_find_reuses_provider_cache(self):
        from tests.test_metadata import FakeTransport, _json_response
        from streamsr11.metadata import (
            MusicBrainzClient, ProviderCache, RateLimiter,
        )
        with tempfile.TemporaryDirectory() as directory:
            cache = ProviderCache(f"{directory}/cache.sqlite")
            transport = FakeTransport([
                _json_response({"releases": [RELEASE]}),
                _json_response({"release-groups": []}),
                _json_response(RELEASE_DETAIL),
            ])
            provider = MusicBrainzClient(
                transport=transport, cache=cache,
                rate_limiter=RateLimiter(0),
            )
            service = ArtworkEnrichmentService(
                cached_library=self.cached,
                artwork_db_path=self.art_db,
                artwork_dir=self.art_dir,
                provider=provider,
                cover_art=FakeCoverArt(),
                cache=cache,
            )
            try:
                service.find_candidates(self.alpha_id)
                first = len(transport.requests)
                service.find_candidates(self.alpha_id)
                self.assertEqual(len(transport.requests), first)
            finally:
                service.close()
                cache.close()

    def test_job_manager_rejects_start_while_cancelling(self):
        # Keep the worker alive until the second start has been attempted.
        release = threading.Event()
        enrich = self.service.enrich_missing

        def wait_then_enrich(**kwargs):
            release.wait(timeout=5)
            return enrich(**kwargs)

        self.service.enrich_missing = wait_then_enrich
        manager = EnrichmentJobManager(self.service)
        job_id = manager.start(album_ids=[self.alpha_id])
        try:
            self.assertTrue(manager.cancel(job_id))
            with self.assertRaises(EnrichmentError):
                manager.start(album_ids=[self.alpha_id])
        finally:
            release.set()
            manager._jobs[job_id].thread.join(timeout=5)
        self.assertEqual(manager.get(job_id)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
