"""Offline tests for MusicBrainz/Cover Art Archive providers and matching."""
from dataclasses import replace
import json
import tempfile
import unittest

from streamsr11.metadata import (
    ArtworkUnavailable,
    CoverArtClient,
    DownloadRejected,
    HttpResponse,
    MusicBrainzClient,
    ProviderCache,
    ProviderCooldown,
    ProviderResponseError,
    ProviderThrottled,
    ProviderUnavailable,
    RateLimiter,
    USER_AGENT,
    VERSION,
    build_user_agent,
    normalise_provider_http_url,
    resolve_provider_redirect,
    AlbumMatch,
    CatalogueAlbum,
    ProviderCandidate,
    candidates_from_release_group_search,
    candidates_from_release_search,
    candidate_from_release_lookup,
    decide_match,
    normalize_compare_text,
    score_candidate,
    similarity,
)


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, *, headers=None, max_bytes=None):
        self.requests.append((url, dict(headers or {}), max_bytes))
        if not self.responses:
            raise AssertionError(f"unexpected request: {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _json_response(payload, status=200, url="https://musicbrainz.org/ws/2/x"):
    return HttpResponse(
        status=status, headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode("utf-8"), url=url,
    )


def _catalogue(**overrides):
    values = dict(
        album_id=1,
        name="Alpha Album",
        album_artists=("Alpha Artist",),
        track_artists=("Alpha Artist",),
        track_titles=("Alpha Track",),
        track_durations_ms=(225000,),
        year=None,
        ambiguous_name=False,
    )
    values.update(overrides)
    return CatalogueAlbum(**values)


def _candidate(**overrides):
    values = dict(
        provider="musicbrainz", match_type="release", mbid="release-1",
        title="Alpha Album", artist="Alpha Artist", year=2020,
        release_group_id="group-1", release_type="Album",
        country="GB", label="Label", track_count=1,
        track_titles=("Alpha Track",), track_durations_ms=(225000,),
        source_url="https://musicbrainz.org/release/release-1",
    )
    values.update(overrides)
    return ProviderCandidate(**values)


class NormalisationTests(unittest.TestCase):
    def test_edition_suffixes_and_punctuation_are_ignored_for_comparison(self):
        self.assertEqual(
            normalize_compare_text("Alpha Album (Remastered 2011)"),
            "alpha album",
        )
        self.assertEqual(
            normalize_compare_text("Alpha Album - Deluxe Edition"),
            "alpha album",
        )
        self.assertGreater(
            similarity("Café del Mar", "Cafe del Mar"), 0.85,
        )
        self.assertGreater(similarity("Alpha Album", "Alpha Album"), 0.99)


class RateLimiterTests(unittest.TestCase):
    def test_default_interval_is_1_5_seconds(self):
        self.assertEqual(RateLimiter().min_interval, 1.5)

    def test_concurrent_callers_are_serialized(self):
        import threading
        state = {"now": 0.0, "sleeps": []}
        guard = threading.Lock()

        def clock():
            with guard:
                return state["now"]

        def sleep(seconds):
            with guard:
                state["sleeps"].append(seconds)
                state["now"] += seconds

        limiter = RateLimiter(1.5, clock=clock, sleep=sleep)
        threads = [
            threading.Thread(target=limiter.wait) for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(state["sleeps"]), 3)
        for delay in state["sleeps"]:
            self.assertAlmostEqual(delay, 1.5, places=6)

    def test_one_request_per_second_budget(self):
        state = {"now": 0.0, "sleeps": []}

        def clock():
            return state["now"]

        def sleep(seconds):
            state["sleeps"].append(seconds)
            state["now"] += seconds

        limiter = RateLimiter(1.0, clock=clock, sleep=sleep)
        limiter.wait()
        limiter.wait()
        limiter.wait()
        self.assertEqual(state["sleeps"], [1.0, 1.0])

    def test_rate_limiter_burst_keeps_the_average(self):
        state = {"now": 100.0}
        starts = []

        def sleep(seconds):
            state["now"] += seconds
        limiter = RateLimiter(4.0, burst=5, clock=lambda: state["now"], sleep=sleep)
        for _ in range(25):
            limiter.wait()
            starts.append(state["now"])
        self.assertEqual(starts[:6], [100.0] * 5 + [104.0])
        for start in starts:
            self.assertLessEqual(
                sum(start <= other < start + 60 for other in starts), 20)

    def test_short_busy_pause_is_waited_out(self):
        state = {"now": 0.0}

        def sleep(seconds):
            state["now"] += seconds
        clock = lambda: state["now"]
        for pause, answered in ((1.0, True), (30.0, False)):
            transport = FakeTransport([
                HttpResponse(503, {}, b"", "https://musicbrainz.org", pause),
                HttpResponse(200, {}, b'{"releases": []}', "https://musicbrainz.org"),
            ])
            client = MusicBrainzClient(
                transport=transport,
                rate_limiter=RateLimiter(1.5, clock=clock, sleep=sleep),
                cooldown=ProviderCooldown(clock=clock),
            )
            with self.assertRaises(ProviderThrottled):
                client.search_releases("Any")
            if answered:
                self.assertEqual(client.search_releases("Any"), [])
            else:
                with self.assertRaises(ProviderThrottled):
                    client.search_releases("Any")
                self.assertEqual(len(transport.requests), 1)

    def test_musicbrainz_timeout_pauses_the_provider(self):
        class Silent:
            calls = 0

            def get(self, *args, **kwargs):
                Silent.calls += 1
                raise ProviderUnavailable("provider request failed: timed out")
        client = MusicBrainzClient(transport=Silent(), rate_limiter=RateLimiter(0))
        with self.assertRaises(ProviderUnavailable) as caught:
            client.search_releases("Any")
        self.assertEqual(caught.exception.provider, "MusicBrainz")
        with self.assertRaises(ProviderThrottled):
            client.search_releases("Any")
        self.assertEqual(Silent.calls, 1)


class ScoringTests(unittest.TestCase):
    def test_exact_release_is_accepted(self):
        match = decide_match(_catalogue(), [_candidate()])
        self.assertEqual(match.decision, "accepted")
        self.assertGreaterEqual(match.confidence, 0.86)
        self.assertTrue(match.best.score.reasons)

    def test_wrong_artist_and_title_are_not_accepted(self):
        match = decide_match(_catalogue(), [_candidate(
            title="Completely Different", artist="Someone Else",
            track_titles=("Other Track",),
        )])
        self.assertNotEqual(match.decision, "accepted")

    def test_compilation_is_not_auto_accepted_for_a_normal_album(self):
        album = _catalogue(
            track_artists=("A", "B", "C", "D"),
            track_titles=("One", "Two", "Three", "Four"),
            track_durations_ms=(1000, 2000, 3000, 4000),
        )
        candidate = _candidate(
            release_type="Album", track_count=4,
            track_titles=("One", "Two", "Three", "Four"),
            track_durations_ms=(1000, 2000, 3000, 4000),
        )
        match = decide_match(album, [candidate])
        self.assertNotEqual(match.decision, "accepted")
        self.assertLessEqual(match.confidence, 0.80)

    def test_same_release_group_editions_are_accepted(self):
        album = _catalogue()
        first = _candidate(mbid="release-1", year=2001)
        second = _candidate(mbid="release-2", year=2001)
        match = decide_match(album, [first, second])
        self.assertEqual(match.decision, "accepted")
        self.assertFalse(match.identity_conflict)

    def test_conflicting_album_identities_within_margin_require_review(self):
        album = _catalogue()
        first = _candidate(
            mbid="release-1", release_group_id="group-1",
            title="Alpha Album", artist="Alpha Artist",
        )
        second = _candidate(
            mbid="release-2", release_group_id="group-2",
            title="Alpha Album", artist="Alpha Artists",
        )
        match = decide_match(album, [first, second])
        self.assertEqual(match.decision, "review")
        self.assertTrue(match.identity_conflict)

    def test_strong_identity_with_uncertain_edition_is_accepted(self):
        album = _catalogue()
        candidate = _candidate(
            match_type="release_group", mbid="group-1",
            release_group_id="group-1", track_count=None,
            track_titles=(), track_durations_ms=(),
        )
        match = decide_match(album, [candidate])
        self.assertEqual(match.decision, "accepted")
        self.assertTrue(match.edition_uncertain)
        self.assertGreaterEqual(match.identity_confidence, 0.90)

    def test_release_group_is_marked_as_representative(self):
        album = _catalogue()
        candidate = _candidate(
            match_type="release_group", mbid="group-1",
            release_group_id="group-1", track_count=None,
            track_titles=(), track_durations_ms=(),
        )
        score = score_candidate(album, candidate)
        self.assertTrue(any("release group" in w for w in score.warnings))

    def test_ambiguous_catalogue_name_forces_review(self):
        album = _catalogue(ambiguous_name=True)
        match = decide_match(album, [_candidate()])
        self.assertEqual(match.decision, "review")
        self.assertTrue(any("ambiguous" in w for w in match.warnings))

    def test_no_candidates_is_none(self):
        match = decide_match(_catalogue(), [])
        self.assertEqual(match.decision, "none")
        self.assertIsNone(match.best)


class MusicBrainzClientTests(unittest.TestCase):
    def test_search_uses_user_agent_and_query(self):
        transport = FakeTransport([_json_response({"releases": [{
            "id": "release-1", "title": "Alpha Album",
            "artist-credit": [{"name": "Alpha Artist"}],
            "date": "2020-01-01", "track-count": 1,
            "release-group": {"id": "group-1", "primary-type": "Album"},
        }]})])
        client = MusicBrainzClient(transport=transport)
        releases = client.search_releases("Alpha Album", "Alpha Artist")
        self.assertEqual(len(releases), 1)
        url, headers, _ = transport.requests[0]
        self.assertIn("release%3A%22Alpha+Album%22", url)
        self.assertIn("artist%3A%22Alpha+Artist%22", url)
        self.assertIn("StreamSR11/", headers["User-Agent"])

    def test_one_logical_request_waits_once(self):
        class CountingLimiter:
            min_interval = 1.5

            def pause(self, seconds):
                pass

            def __init__(self):
                self.calls = 0

            def wait(self):
                self.calls += 1
                return 0.0

        limiter = CountingLimiter()
        transport = FakeTransport([
            _json_response({"releases": []}),
        ])
        client = MusicBrainzClient(
            transport=transport, rate_limiter=limiter,
        )
        client.search_releases("Alpha")
        self.assertEqual(limiter.calls, 1)

    def test_configured_contact_is_sent(self):
        transport = FakeTransport([_json_response({"releases": []})])
        client = MusicBrainzClient(
            transport=transport,
            maintainer_contact="https://example.test/contact",
        )
        client.search_releases("Alpha")
        _, headers, _ = transport.requests[0]
        self.assertIn("https://example.test/contact", headers["User-Agent"])

    def test_rate_limit_response_is_explicit(self):
        transport = FakeTransport([
            _json_response({}, status=429),
        ])
        client = MusicBrainzClient(transport=transport)
        with self.assertRaises(ProviderThrottled):
            client.search_releases("Alpha")

    def test_server_error_is_unavailable(self):
        transport = FakeTransport([
            _json_response({}, status=502),
        ])
        client = MusicBrainzClient(transport=transport)
        with self.assertRaises(ProviderUnavailable):
            client.search_releases("Alpha")

    def test_throttling_respects_retry_after_and_cools_down(self):
        transport = FakeTransport([
            HttpResponse(
                503, {"Retry-After": "2"}, b"", "https://musicbrainz.org/ws/2/x",
                retry_after=2.0,
            ),
        ])
        client = MusicBrainzClient(transport=transport)
        with self.assertRaises(ProviderThrottled) as context:
            client.search_releases("Alpha")
        self.assertEqual(context.exception.retry_after, 2.0)
        # The cooldown short-circuits the next request without network access.
        with self.assertRaises(ProviderThrottled):
            client.search_releases("Alpha")
        self.assertEqual(len(transport.requests), 1)

    def test_user_agent_contact_defaults_to_project_page_and_is_configurable(self):
        self.assertEqual(
            USER_AGENT,
            f"StreamSR11/{VERSION} (macOS local artwork enrichment; "
            "https://github.com/vociferousklang/stream-sr11)",
        )
        agent = build_user_agent("https://example.test/contact")
        self.assertEqual(
            agent,
            f"StreamSR11/{VERSION} (macOS local artwork enrichment; "
            "https://example.test/contact)",
        )

    def test_malformed_json_is_rejected(self):
        transport = FakeTransport([
            HttpResponse(200, {}, b"not-json", "https://musicbrainz.org/ws/2/x"),
        ])
        client = MusicBrainzClient(transport=transport)
        with self.assertRaises(ProviderResponseError):
            client.search_releases("Alpha")

    def test_cache_reuses_successful_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = ProviderCache(f"{directory}/cache.sqlite")
            transport = FakeTransport([
                _json_response({"releases": [{"id": "r1", "title": "Alpha"}]}),
            ])
            client = MusicBrainzClient(transport=transport, cache=cache)
            first = client.search_releases("Alpha")
            second = client.search_releases("Alpha")
            self.assertEqual(first, second)
            self.assertEqual(len(transport.requests), 1)
            cache.close()

    def test_lookup_parses_tracks_and_durations(self):
        transport = FakeTransport([_json_response({
            "id": "release-1", "title": "Alpha Album",
            "artist-credit": [{"name": "Alpha Artist"}],
            "date": "2020", "country": "GB",
            "release-group": {"id": "group-1", "primary-type": "Album"},
            "label-info": [{"label": {"name": "Label"}}],
            "media": [{"tracks": [
                {"title": "Alpha Track", "length": 225000},
            ]}],
        })])
        client = MusicBrainzClient(transport=transport)
        payload = client.lookup_release("release-1")
        candidate = candidate_from_release_lookup(payload)
        self.assertEqual(candidate.track_titles, ("Alpha Track",))
        self.assertEqual(candidate.track_durations_ms, (225000,))
        self.assertEqual(candidate.track_count, 1)


class CoverArtClientTests(unittest.TestCase):
    def test_front_cover_is_downloaded(self):
        transport = FakeTransport([
            _json_response({
                "images": [{
                    "front": True,
                    "image": "https://archive.org/download/cover.jpg",
                }],
            }, url="https://coverartarchive.org/release/r1"),
            HttpResponse(
                200, {"Content-Type": "image/jpeg"}, b"\xff\xd8image",
                "https://archive.org/download/cover.jpg",
            ),
        ])
        client = CoverArtClient(transport=transport)
        data, media_type, url = client.front_image(release_id="r1")
        self.assertEqual(data, b"\xff\xd8image")
        self.assertEqual(media_type, "image/jpeg")
        self.assertIn("archive.org", url)

    def test_documented_http_thumbnails_are_preferred_and_upgraded(self):
        transport = FakeTransport([
            _json_response({
                "images": [{
                    "front": True,
                    "image": "http://coverartarchive.org/release/r1/original.jpg",
                    "thumbnails": {
                        "250": "http://coverartarchive.org/release/r1/thumb-250.jpg",
                        "500": "http://coverartarchive.org/release/r1/thumb-500.jpg",
                        "1200": "http://coverartarchive.org/release/r1/thumb-1200.jpg",
                    },
                }],
            }, url="https://coverartarchive.org/release/r1"),
            HttpResponse(
                200, {"Content-Type": "image/jpeg"}, b"thumb",
                "https://coverartarchive.org/release/r1/thumb-500.jpg",
            ),
        ])
        client = CoverArtClient(transport=transport)
        data, _, url = client.front_image(release_id="r1")
        self.assertEqual(data, b"thumb")
        self.assertEqual(
            transport.requests[1][0],
            "https://coverartarchive.org/release/r1/thumb-500.jpg",
        )
        self.assertEqual(
            url, "https://coverartarchive.org/release/r1/thumb-500.jpg",
        )

    def test_relative_redirects_are_resolved(self):
        self.assertEqual(
            resolve_provider_redirect(
                "https://coverartarchive.org/release/r1/front",
                "/release/r1/front-500",
            ),
            "https://coverartarchive.org/release/r1/front-500",
        )
        self.assertEqual(
            normalise_provider_http_url(
                "http://coverartarchive.org/release/r1/front-500",
            ),
            "https://coverartarchive.org/release/r1/front-500",
        )

    def test_front_endpoint_is_used_when_json_has_no_front_flag(self):
        transport = FakeTransport([
            _json_response({
                "images": [{
                    "front": False, "back": True,
                    "image": "http://coverartarchive.org/release/r1/back.jpg",
                    "thumbnails": {
                        "500": "http://coverartarchive.org/release/r1/back-500.jpg",
                    },
                }],
            }, url="https://coverartarchive.org/release/r1"),
            HttpResponse(
                200, {"Content-Type": "image/jpeg"}, b"front",
                "https://coverartarchive.org/release/r1/front-500",
            ),
        ])
        client = CoverArtClient(transport=transport)
        data, media_type, url = client.front_image(release_id="r1")
        self.assertEqual(data, b"front")
        self.assertEqual(media_type, "image/jpeg")
        self.assertTrue(url.endswith("/front-500"))
        self.assertTrue(transport.requests[1][0].startswith("https://"))

    def test_missing_entry_is_unavailable(self):
        transport = FakeTransport([
            HttpResponse(404, {}, b"", "https://coverartarchive.org/release/r1"),
        ])
        client = CoverArtClient(transport=transport)
        with self.assertRaises(ArtworkUnavailable):
            client.front_image(release_id="r1")

    def test_transport_rejects_non_provider_hosts(self):
        from streamsr11.metadata import HttpTransport
        transport = HttpTransport(allowed_hosts=("musicbrainz.org",))
        with self.assertRaises(DownloadRejected):
            transport.get("https://example.invalid/image.jpg")


class CandidateConversionTests(unittest.TestCase):
    def test_release_and_group_search_conversion(self):
        releases = candidates_from_release_search([{
            "id": "r1", "title": "Alpha", "track-count": 2,
            "artist-credit": [{"name": "Artist"}],
            "release-group": {
                "id": "g1", "primary-type": "Album",
                "secondary-types": ["Compilation"],
            },
        }])
        groups = candidates_from_release_group_search([{
            "id": "g1", "title": "Alpha", "primary-type": "Album",
            "artist-credit": [{"name": "Artist"}],
        }])
        self.assertEqual(releases[0].match_type, "release")
        self.assertEqual(releases[0].track_count, 2)
        self.assertIn("Compilation", releases[0].release_type)
        self.assertEqual(groups[0].match_type, "release_group")
        self.assertEqual(groups[0].release_group_id, "g1")


if __name__ == "__main__":
    unittest.main()
