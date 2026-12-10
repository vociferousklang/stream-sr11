"""Offline tests for search cleanup, track-title search and owner
corrections (remove, reject, don't look up, bulk rerun skipping).

All provider traffic is faked; nothing here contacts MusicBrainz or the SR11.
"""
from datetime import datetime, timedelta, timezone
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tonearm.artwork import ArtworkStore
from tonearm.cached_library import CachedLibrary
from http.client import HTTPConnection
import json

from tonearm.enrichment import (
    ArtworkEnrichmentService,
    EnrichmentError,
    EnrichmentJobManager,
)
from tonearm.http_api import HTTPAPIConfig, LocalHTTPAPI
from tonearm.library_engine import MusicLibrary
from tonearm.metadata import (
    ProviderThrottled,
    album_named_after_artist,
    artist_compare_text,
    clean_album_search_title,
    sample_track_titles,
)

from tests.test_artwork import image_bytes
from tests.test_cached_library import _snapshot
from tests.test_enrichment import FakeCoverArt


def _tracks(titles, artist):
    return [(title, artist, {"genre": "Jazz"}) for title in titles]


GETZ_TITLES = [
    "'Round Twilight", "A New Hill Is a Blue Hill", "Made to Be Blue",
    "Whisper Low",
]

CATALOGUE = [
    ("The Masterpieces CD1", _tracks(["Moanin'"], "Abe Colley & The Jazz Lantengers")),
    ("Alan Pike", _tracks(GETZ_TITLES, "Alan Pike")),
    ("Moanin'", _tracks(["Moanin'", "Are You Real"], "Abe Colley and The Jazz Lantengers")),
    ("Zolanti", _tracks(["Brothers on the Slide", "Wren"], "Zolanti")),
]

CYMANDE_RELEASE = {
    "id": "release-zolanti",
    "title": "Zolanti",
    "date": "1972",
    "track-count": 2,
    "artist-credit": [{"name": "Zolanti"}],
    "release-group": {"id": "group-zolanti", "primary-type": "Album"},
}
CYMANDE_DETAIL = {
    **CYMANDE_RELEASE,
    "media": [{"tracks": [
        {"title": "Brothers on the Slide"}, {"title": "Wren"},
    ]}],
}
SELF_TITLED_GETZ_GROUP = {
    "id": "group-stan-pike",
    "title": "Alan Pike",
    "first-release-date": "1956",
    "primary-type": "Album",
    "artist-credit": [{"name": "Alan Pike"}],
}


QUINTESSENCE_GROUP = {
    "id": "group-masterpieces",
    "title": "The Masterpieces",
    "first-release-date": "2010",
    "primary-type": "Album",
    "secondary-types": ["Compilation"],
    "artist-credit": [{"name": "Abe Colley & The Jazz Lantengers"}],
}

MOANIN_RELEASE = {
    "id": "release-moanin",
    "title": "Moanin'",
    "date": "1959",
    "track-count": 2,
    "artist-credit": [{"name": "Abe Colley & The Jazz Lantengers"}],
    "release-group": {"id": "group-moanin", "primary-type": "Album"},
}
MOANIN_DETAIL = {
    **MOANIN_RELEASE,
    "media": [{"tracks": [
        {"title": "Moanin'", "length": 570000},
        {"title": "Are You Real", "length": 290000},
    ]}],
}

FOUR_CLASSIC = {
    "id": "release-four-classic",
    "title": "Four Classic Albums",
    "date": "2011",
    "track-count": 4,
    "status": "Official",
    "release-group": {
        "id": "group-four-classic", "primary-type": "Album",
        "secondary-types": ["Compilation"],
    },
}
FOUR_CLASSIC_DETAIL = {
    **FOUR_CLASSIC,
    "artist-credit": [{"name": "Alan Pike"}],
    "media": [{"tracks": [{"title": t} for t in GETZ_TITLES]}],
}
OTHER_COMPILATION = {
    "id": "release-other-comp",
    "title": "Desafinado",
    "date": "2014",
    "track-count": 55,
    "status": "Official",
    "release-group": {"id": "group-other-comp", "primary-type": "Album"},
}


class CorrectionProvider:
    """Fake MusicBrainz that answers title searches and recording searches."""

    def __init__(self):
        self.calls = []
        self.release_results = {
            "Moanin'": [MOANIN_RELEASE], "Zolanti": [CYMANDE_RELEASE],
        }
        self.group_results = {
            "The Masterpieces": [QUINTESSENCE_GROUP],
            "Alan Pike": [SELF_TITLED_GETZ_GROUP],
        }
        self.details = {
            "release-moanin": MOANIN_DETAIL,
            "release-zolanti": CYMANDE_DETAIL,
            "release-four-classic": FOUR_CLASSIC_DETAIL,
        }

    def search_releases(self, album_name, artist=None, *, limit=10):
        self.calls.append(("search_releases", album_name, artist))
        return list(self.release_results.get(album_name, []))

    def search_release_groups(self, album_name, artist=None, *, limit=10):
        self.calls.append(("search_release_groups", album_name, artist))
        return list(self.group_results.get(album_name, []))

    def search_recordings(self, track_title, artist=None, *, limit=25):
        self.calls.append(("search_recordings", track_title, artist))
        releases = [FOUR_CLASSIC]
        if track_title == "Whisper Low":
            releases.append(OTHER_COMPILATION)
        return [{
            "title": track_title,
            "artist-credit": [{"name": "Alan Pike"}],
            "releases": releases,
        }]

    def lookup_release(self, mbid):
        self.calls.append(("lookup_release", mbid))
        return dict(self.details.get(mbid, {}))


class PureFunctionTests(unittest.TestCase):
    def test_clean_album_search_title(self):
        cases = {
            "The Masterpieces CD1": "The Masterpieces",
            "The Masterpieces CD 2": "The Masterpieces",
            "Kind of Blue - Disc 1": "Kind of Blue",
            "Everythin' New [Disc 2]": "Everythin' New",
            "The Complete Blue Note Recordings of Abe Colley's 1960 "
            "Jazz Lantengers (Hd Remastered)":
                "The Complete Blue Note Recordings of Abe Colley's 1960 "
                "Jazz Lantengers",
            "Blue Wagon (Remastered 2003)": "Blue Wagon",
            "Abbey Road (Super Deluxe Edition)": "Abbey Road",
            "Ella and Louis (24bit-96kHz)": "Ella and Louis",
            "Volume 2": "Volume 2",
            "Vol. 1": "Vol. 1",
            "CD1": "CD1",
            "14": "14",
            "Simply ... Thornley!": "Simply ... Thornley!",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(clean_album_search_title(raw), expected)

    def test_artist_spellings_compare_equal(self):
        base = artist_compare_text("Abe Colley & The Jazz Lantengers")
        for spelling in (
            "Abe Colley and The Jazz Lantengers",
            "Abe Colley & the Jazz Lantengers",
            "Abe Colley’s Jazz Lantengers",
            "Abe Colley's Jazz Lantengers",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(artist_compare_text(spelling), base)
        self.assertNotEqual(
            artist_compare_text("Edmund Copper & The Jazz Lantengers"), base,
        )

    def test_album_named_after_artist(self):
        self.assertTrue(album_named_after_artist("Alan Pike", ["Alan Pike"]))
        self.assertTrue(album_named_after_artist(
            "Abe Colley And The Jazz Lantengers",
            ["Abe Colley & The Jazz Lantengers"],
        ))
        self.assertTrue(album_named_after_artist("14", ["Burt Mason"]))
        self.assertFalse(album_named_after_artist("Moanin'", ["Abe Colley"]))
        self.assertFalse(album_named_after_artist("", ["Alan Pike"]))

    def test_sample_track_titles_is_deterministic_and_skips_generic(self):
        titles = ["Intro", "Pan", "A New Hill Is a Blue Hill", "Her",
                  "When I Do, I Do All the Day", "Intro"]
        first = sample_track_titles(titles, 3)
        self.assertEqual(first, sample_track_titles(list(titles), 3))
        self.assertNotIn("Intro", first)
        self.assertEqual(first, (
            "When I Do, I Do All the Day", "A New Hill Is a Blue Hill", "Pan",
        ))


class CorrectionServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot(CATALOGUE))
        library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.art_db, artwork_dir=self.art_dir,
        )
        self.addCleanup(self.cached.close)
        self.provider = CorrectionProvider()
        self.cover = FakeCoverArt()
        self.now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        self.service = ArtworkEnrichmentService(
            cached_library=self.cached,
            artwork_db_path=self.art_db,
            artwork_dir=self.art_dir,
            provider=self.provider,
            cover_art=self.cover,
            clock=lambda: self.now,
        )
        self.addCleanup(self.service.close)
        ids = {
            album["name"]: album["id"]
            for album in self.cached.albums(limit=100)["items"]
        }
        self.masterpieces = ids["The Masterpieces CD1"]
        self.pike = ids["Alan Pike"]
        self.moanin = ids["Moanin'"]
        self.zolanti = ids["Zolanti"]

    def _has_art(self, album_id):
        return bool(self.cached.album(album_id)["album"]["artwork"]["available"])

    def test_disc_marker_is_removed_from_the_query(self):
        match = self.service.find_candidates(self.masterpieces)
        queried = {call[1] for call in self.provider.calls
                   if call[0].startswith("search_release")}
        self.assertEqual(queried, {"The Masterpieces"})
        self.assertIsNotNone(match.best)
        self.assertEqual(match.best.candidate.title, "The Masterpieces")
        self.assertEqual(match.best.score.title, 1.0)
        self.assertEqual(match.best.score.artist, 1.0)

    def test_artist_spelling_variant_scores_as_exact(self):
        match = self.service.find_candidates(self.moanin)
        self.assertEqual(match.best.candidate.mbid, "release-moanin")
        self.assertEqual(match.best.score.artist, 1.0)
        self.assertEqual(match.decision, "accepted")

    def test_album_named_after_artist_uses_track_titles_and_is_review_only(self):
        match = self.service.find_candidates(self.pike)
        kinds = {call[0] for call in self.provider.calls}
        self.assertIn("search_releases", kinds)  # title first
        self.assertIn("search_recordings", kinds)  # then track titles
        self.assertEqual(match.decision, "review")
        self.assertEqual(match.best.candidate.mbid, "release-four-classic")
        self.assertLessEqual(match.confidence, 0.85)
        self.assertEqual(match.best.score.track_titles, 1.0)

        result = self.service.enrich_album(self.pike)
        self.assertEqual(result.status, "review")
        self.assertFalse(result.artwork_imported)
        self.assertFalse(self._has_art(self.pike))

        applied = self.service.apply_candidate(
            self.pike, "musicbrainz:release:release-four-classic",
        )
        self.assertEqual(applied.status, "accepted")
        self.assertTrue(self._has_art(self.pike))

    def test_self_titled_album_with_matching_tracks_is_accepted(self):
        match = self.service.find_candidates(self.zolanti)
        self.assertEqual(match.decision, "accepted")
        self.assertEqual(match.best.candidate.mbid, "release-zolanti")
        self.assertNotIn(
            "search_recordings", {call[0] for call in self.provider.calls},
        )

    def test_artist_named_tag_without_track_evidence_is_not_auto_accepted(self):
        # A release group literally called "Alan Pike" exists, but nothing
        # confirms the tracks, so it must not be applied automatically; the
        # track-title match leads and the title match stays as an alternative.
        match = self.service.find_candidates(self.pike)
        self.assertEqual(match.decision, "review")
        self.assertEqual(match.best.candidate.mbid, "release-four-classic")
        self.assertIn(
            "group-stan-pike",
            [item.candidate.mbid for item in match.alternatives],
        )
        self.assertNotEqual(self.service.enrich_album(self.pike).status,
                            "accepted")

    def test_custom_search_terms_are_used_for_find_and_apply(self):
        self.provider.release_results["Moanin"] = [MOANIN_RELEASE]
        match = self.service.find_candidates(
            self.masterpieces, title="Moanin", artist="Abe Colley",
        )
        self.assertIn(
            ("search_releases", "Moanin", "Abe Colley"), self.provider.calls,
        )
        self.assertEqual(match.best.candidate.mbid, "release-moanin")
        applied = self.service.apply_candidate(
            self.masterpieces, "musicbrainz:release:release-moanin",
            title="Moanin", artist="Abe Colley",
        )
        self.assertEqual(applied.status, "accepted")

    def test_rejected_candidate_is_not_offered_again(self):
        self.service.reject_candidate(
            self.moanin, "musicbrainz:release:release-moanin",
            release_group_id="group-moanin",
        )
        match = self.service.find_candidates(self.moanin)
        identities = [
            item.candidate.mbid
            for item in [match.best, *match.alternatives] if item is not None
        ]
        self.assertNotIn("release-moanin", identities)
        info = self.service.album_lookup_info(self.moanin)
        self.assertEqual(info["rejected_count"], 2)
        self.service.clear_rejections(self.moanin)
        match = self.service.find_candidates(self.moanin)
        self.assertEqual(match.best.candidate.mbid, "release-moanin")

    def test_remove_and_reject_wrong_cover(self):
        result = self.service.enrich_album(self.moanin)
        self.assertEqual(result.status, "accepted")
        self.assertTrue(self._has_art(self.moanin))
        info = self.service.album_lookup_info(self.moanin)
        self.assertTrue(info["artwork_from_musicbrainz"])
        self.assertEqual(info["musicbrainz_release_id"], "release-moanin")

        removed = self.service.remove_artwork(self.moanin, reject=True)
        self.assertTrue(removed["removed"])
        self.assertEqual(removed["rejected_ids"], 2)
        self.assertFalse(self._has_art(self.moanin))
        self.assertFalse(removed["lookup"]["artwork_available"])

        again = self.service.enrich_album(self.moanin)
        self.assertNotEqual(again.status, "accepted")
        self.assertFalse(self._has_art(self.moanin))

    def test_reject_requires_a_musicbrainz_cover(self):
        self.service.import_manual_artwork(
            self.moanin, image_bytes(color=(1, 2, 3)),
        )
        with self.assertRaises(EnrichmentError):
            self.service.remove_artwork(self.moanin, reject=True)
        removed = self.service.remove_artwork(self.moanin)
        self.assertTrue(removed["removed"])
        self.assertFalse(self._has_art(self.moanin))

    def test_skip_lookup_blocks_single_and_bulk_lookups(self):
        self.service.set_skip_lookup(self.moanin, True)
        result = self.service.enrich_album(self.moanin)
        self.assertEqual(result.status, "skipped")
        self.service.enrich_missing()
        self.assertNotIn(
            ("search_releases", "Moanin'", "Abe Colley and The Jazz Lantengers"),
            self.provider.calls,
        )
        self.assertFalse(self._has_art(self.moanin))
        info = self.service.set_skip_lookup(self.moanin, False)
        self.assertFalse(info["skip_lookup"])
        self.assertEqual(self.service.enrich_album(self.moanin).status, "accepted")

    def test_bulk_skips_recent_no_match_until_forced_or_stale(self):
        self.provider.group_results.clear()  # Masterpieces now has no match
        results = []
        progress = self.service.enrich_missing(results=results)
        self.assertEqual(progress.found, 2)  # Moanin', Zolanti
        self.assertEqual(progress.ambiguous, 1)  # Alan Pike (review)
        statuses = {item["album_name"]: item["status"] for item in results}
        self.assertEqual(statuses, {
            "Moanin'": "accepted", "Zolanti": "accepted", "Alan Pike": "review",
        })
        self.assertNotIn(
            "search_recordings",
            {call[0] for call in self.provider.calls
             if call[0] == "search_recordings" and call[1] == "Moanin'"},
        )

        self.provider.calls.clear()
        second = self.service.enrich_missing()
        self.assertEqual(second.total, 0)
        self.assertEqual(self.provider.calls, [])

        forced = self.service.enrich_missing(force=True)
        self.assertEqual(forced.total, 2)

        self.provider.calls.clear()
        self.now = self.now + timedelta(days=31)
        stale = self.service.enrich_missing()
        self.assertEqual(stale.total, 2)

    def test_bulk_does_not_use_track_title_fallback(self):
        self.provider.release_results.clear()
        self.service.enrich_missing(album_ids=[self.moanin])
        self.assertNotIn(
            "search_recordings", {call[0] for call in self.provider.calls},
        )
        self.provider.calls.clear()
        self.service.find_candidates(self.moanin)
        self.assertIn(
            "search_recordings", {call[0] for call in self.provider.calls},
        )


class BusyRetryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        directory = Path(self._tmp.name)
        catalogue = directory / "catalogue.sqlite"
        library = MusicLibrary(catalogue)
        library.import_catalogue(_snapshot(CATALOGUE))
        library.close()
        self.cached = CachedLibrary(
            catalogue, profile_key="mac-profile",
            artwork_db_path=directory / "artwork.sqlite",
            artwork_dir=directory / "artwork",
        )
        self.addCleanup(self.cached.close)
        self.moanin = next(
            album["id"] for album in self.cached.albums(limit=100)["items"]
            if album["name"] == "Moanin'"
        )
        self.sleeps = []

    def _service(self, provider, **kwargs):
        service = ArtworkEnrichmentService(
            cached_library=self.cached,
            artwork_db_path=self.cached.artwork_db_path,
            artwork_dir=self.cached.artwork_dir,
            provider=provider, cover_art=FakeCoverArt(),
            sleep=self.sleeps.append, **kwargs,
        )
        self.addCleanup(service.close)
        return service

    def test_single_search_waits_out_a_busy_reply(self):
        provider = BusyProvider(busy_times=2)
        service = self._service(provider)
        match = service.search_album(self.moanin)
        self.assertEqual(match.best.candidate.mbid, "release-moanin")
        self.assertEqual(self.sleeps, [10.0, 10.0])

    def test_single_search_gives_up_after_the_wait_budget(self):
        provider = BusyProvider(busy_times=99)
        service = self._service(provider, interactive_wait_budget=25.0)
        with self.assertRaises(ProviderThrottled):
            service.search_album(self.moanin)
        self.assertEqual(self.sleeps, [10.0, 10.0])


class BusyProvider(CorrectionProvider):
    """Answers 'busy' a few times, the way MusicBrainz does under load."""

    def __init__(self, busy_times):
        super().__init__()
        self.busy_left = busy_times

    def search_releases(self, album_name, artist=None, *, limit=10):
        if self.busy_left > 0:
            self.busy_left -= 1
            raise ProviderThrottled(
                "MusicBrainz is busy", retry_after=10.0,
                provider="MusicBrainz", http_status=503,
                failure_kind="service_unavailable",
            )
        return super().search_releases(album_name, artist, limit=limit)


class FakeApple:
    """Stands in for ITunesClient; no network."""

    def __init__(self):
        self.calls = []
        from tonearm.itunes import candidate_from_collection
        self.make = candidate_from_collection
        self.albums = {
            "Moanin'": [{
                "collectionId": 1459438950, "collectionName": "Moanin'",
                "artistName": "Abe Colley & The Jazz Lantengers",
                "trackCount": 2, "releaseDate": "1959-01-01T08:00:00Z",
                "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/a/100x100bb.jpg",
                "collectionViewUrl": "https://music.apple.com/album/1459438950",
            }],
        }
        self.tracks = {"1459438950": ["Moanin'", "Are You Real"]}

    def search_albums(self, album_name, artist=None, *, limit=10):
        self.calls.append(("search_albums", album_name, artist))
        return [self.make(item) for item in self.albums.get(album_name, [])]

    def search_songs(self, track_title, artist=None, *, limit=25):
        self.calls.append(("search_songs", track_title, artist))
        return [self.make({
            "collectionId": 777, "collectionName": "Alan Pike Plays",
            "artistName": "Alan Pike", "trackCount": 4,
            "artworkUrl100": "https://is1-ssl.mzstatic.com/x/100x100bb.jpg",
        })]

    def album_tracks(self, candidate):
        from dataclasses import replace
        self.calls.append(("album_tracks", candidate.mbid))
        titles = self.tracks.get(candidate.mbid, GETZ_TITLES)
        return replace(candidate, track_titles=tuple(titles))

    def front_image(self, candidate):
        self.calls.append(("front_image", candidate.mbid))
        return image_bytes(color=(5, 6, 7)), "image/png", candidate.artwork_url


class AppleFallbackTests(CorrectionServiceTests):
    def setUp(self):
        super().setUp()
        self.apple = FakeApple()
        self.service.apple = self.apple

    def test_apple_artwork_url_is_enlarged(self):
        from tonearm.itunes import artwork_url
        self.assertEqual(
            artwork_url("https://is1-ssl.mzstatic.com/a/b/100x100bb.jpg"),
            "https://is1-ssl.mzstatic.com/a/b/1200x1200bb.jpg",
        )

    def test_busy_musicbrainz_falls_back_to_apple_for_review(self):
        def busy(*args, **kwargs):
            raise ProviderThrottled(
                "busy", retry_after=10.0, provider="MusicBrainz",
                http_status=503, failure_kind="service_unavailable",
            )
        self.provider.search_releases = busy
        self.service._sleep = lambda seconds: None
        match = self.service.search_album(self.moanin)
        self.assertEqual(match.best.candidate.provider, "itunes")
        self.assertEqual(match.decision, "review")
        self.assertIn("MusicBrainz is busy; showing results from Apple",
                      match.warnings)

        result = self.service.apply_album_candidate(
            self.moanin, "itunes:album:1459438950",
        )
        self.assertEqual(result.status, "accepted")
        self.assertTrue(self._has_art(self.moanin))
        info = self.service.album_lookup_info(self.moanin)
        self.assertEqual(info["artwork_source"], "itunes")
        self.assertTrue(info["artwork_online"])
        self.assertFalse(info["artwork_from_musicbrainz"])

        removed = self.service.remove_artwork(self.moanin, reject=True)
        self.assertEqual(removed["rejected_ids"], 1)
        # Apple's only result is now rejected and MusicBrainz is still busy,
        # so the owner is told MusicBrainz is busy rather than "no match".
        with self.assertRaises(ProviderThrottled):
            self.service.search_album(self.moanin)

    def test_strong_musicbrainz_match_does_not_ask_apple(self):
        match = self.service.search_album(self.moanin)
        self.assertEqual(match.decision, "accepted")
        self.assertEqual(self.apple.calls, [])

    def test_weak_musicbrainz_match_is_merged_with_apple_results(self):
        match = self.service.search_album(self.pike)
        providers = {
            item.candidate.provider
            for item in (match.best, *match.alternatives)
        }
        self.assertEqual(providers, {"musicbrainz", "itunes"})
        self.assertEqual(match.decision, "review")
        self.assertIn(("search_songs", "A New Hill Is a Blue Hill", "Alan Pike"),
                      self.apple.calls)

    def test_bulk_never_uses_apple(self):
        self.service.enrich_missing()
        self.assertEqual(self.apple.calls, [])


class CorrectionAPITests(CorrectionServiceTests):
    """The same real service, reached through the loopback HTTP API."""

    def setUp(self):
        super().setUp()
        self.api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(
                host="127.0.0.1", port=0, token="test-token",
                shutdown_service=False,
            ),
            cached_library=self.cached,
            enrichment=self.service,
            enrichment_jobs=EnrichmentJobManager(self.service),
        )
        self.api.start()
        self.addCleanup(self.api.stop)

    def call(self, path, body=None, method="POST"):
        connection = HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        try:
            headers = {"Authorization": "Bearer test-token"}
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read() or b"null")
        finally:
            connection.close()

    def test_http_lookup_info_find_apply_remove_skip(self):
        base = f"/v1/local/enrichment/albums/{self.moanin}"
        status, info = self.call(base, method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(info["search_artist"], "Abe Colley and The Jazz Lantengers")
        self.assertFalse(info["skip_lookup"])

        self.provider.release_results["Moanin"] = [MOANIN_RELEASE]
        status, match = self.call(
            f"{base}/find", {"title": "Moanin", "artist": "Abe Colley"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(match["best"]["mbid"], "release-moanin")
        status, applied = self.call(f"{base}/apply", {
            "candidate_id": "musicbrainz:release:release-moanin",
            "title": "Moanin", "artist": "Abe Colley",
        })
        self.assertEqual(status, 200)
        self.assertEqual(applied["status"], "accepted")

        status, removed = self.call(f"{base}/remove", {"reject": True})
        self.assertEqual(status, 200)
        self.assertTrue(removed["removed"])
        self.assertEqual(removed["lookup"]["rejected_count"], 2)

        status, skipped = self.call(f"{base}/skip", {"skip": True})
        self.assertEqual(status, 200)
        self.assertTrue(skipped["skip_lookup"])

        status, cleared = self.call(f"{base}/clear-rejections", {})
        self.assertEqual(status, 200)
        self.assertEqual(cleared["rejected_count"], 0)

        status, error = self.call(f"{base}/skip", {"skip": "yes"})
        self.assertEqual(status, 422)
        status, error = self.call(f"{base}/remove", {"reject": True})
        self.assertEqual(status, 409)  # nothing from MusicBrainz to reject

    def test_http_reject_candidate(self):
        base = f"/v1/local/enrichment/albums/{self.moanin}"
        status, info = self.call(f"{base}/reject", {
            "candidate_id": "musicbrainz:release:release-moanin",
            "release_group_id": "group-moanin",
        })
        self.assertEqual(status, 200)
        self.assertEqual(info["rejected_count"], 2)
        status, _ = self.call(f"{base}/reject", {"candidate_id": "nonsense"})
        self.assertEqual(status, 422)


class SchemaCompatibilityTests(unittest.TestCase):
    def test_lookup_tables_are_additive_and_keep_schema_2(self):
        """Builds without it must keep opening the same database."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "artwork.sqlite"
            art_dir = Path(tmp) / "artwork"
            store = ArtworkStore(path, art_dir).open()
            store.import_album_artwork_bytes(
                device_profile_key="p", album_name_exact="A",
                data=image_bytes(), source="user",
            )
            store.close()
            # Simulate a database written by an older build.
            connection = sqlite3.connect(path)
            connection.execute("DROP TABLE album_lookup_state")
            connection.execute("DROP TABLE album_rejected_releases")
            connection.commit()
            connection.close()

            readonly = ArtworkStore(path, art_dir).open_read_only()
            try:
                self.assertEqual(readonly.schema_version, 2)
                self.assertIsNotNone(readonly.get_album_artwork(
                    device_profile_key="p", album_name_exact="A",
                ))
                self.assertEqual(readonly.rejected_album_releases("k"), frozenset())
                self.assertIsNone(readonly.get_album_lookup_state("k"))
            finally:
                readonly.close()

            writable = ArtworkStore(path, art_dir).open()
            try:
                self.assertEqual(writable.schema_version, 2)
                writable.reject_album_releases(key="k", musicbrainz_ids=["x"])
                self.assertEqual(writable.rejected_album_releases("k"),
                                 frozenset({"x"}))
            finally:
                writable.close()

            connection = sqlite3.connect(path)
            try:
                self.assertEqual(
                    connection.execute("PRAGMA user_version").fetchone()[0], 2,
                )
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
