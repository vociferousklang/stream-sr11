"""Offline tests for album facts, credits and introductions."""
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlparse

from streamsr11.album_info import (
    AlbumDetailsClient,
    AlbumInfoError,
    AlbumInfoService,
    AlbumInfoStore,
    WikipediaClient,
    basic_facts,
    credit_facts,
    shorten,
)
from streamsr11.artwork import AlbumEnrichment
from streamsr11.cached_library import CachedLibrary
from streamsr11.enrichment import ArtworkEnrichmentService
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library_engine import MusicLibrary
from streamsr11.metadata import HttpResponse, ProviderUnavailable

from tests.test_cached_library import _snapshot, fixture_albums
from tests.test_enrichment import FakeProvider


ALPHA = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


def search_release(number, group, artist="Alpha Artist"):
    return {
        "id": f"release-{number}", "title": "Alpha Album",
        "date": "2020-01-01", "track-count": 1,
        "artist-credit": [{"name": artist}],
        "release-group": {"id": group, "primary-type": "Album"},
    }


def with_tracks(release):
    # Like the real answer, without the release group.
    detail = {key: value for key, value in release.items()
              if key != "release-group"}
    return {**detail, "media": [
        {"tracks": [{"title": "Alpha Track", "length": 225000}]},
    ]}


def credit(kind, name, *attributes):
    return {"type": kind, "artist": {"name": name},
            "attributes": list(attributes)}


def edition(*, tracks=1, date=None, label=None, relations=(), songs=(),
            status="Official"):
    return {
        "date": date, "status": status,
        "label-info": [{"label": {"name": label}}] if label else [],
        "relations": list(relations),
        "media": [{"track-count": tracks, "tracks": [
            {"recording": {"relations": list(songs)}},
        ]}],
    }


GROUP = {
    "id": ALPHA, "title": "Alpha Album", "first-release-date": "1988-05-24",
    "artist-credit": [
        {"name": "Alpha", "joinphrase": " & "}, {"name": "Beta"},
    ],
    "relations": [{
        "type": "wikidata",
        "url": {"resource": "https://www.wikidata.org/wiki/Q42"},
    }],
}


def facts(group, releases, track_count):
    return {**basic_facts(group, releases),
            **credit_facts(releases, track_count)}


class SummaryTests(unittest.TestCase):
    def roles(self, info, section):
        return {item["role"]: item["names"] for item in info[section]}

    def test_collects_release_song_and_work_credits(self):
        info = facts(GROUP, [edition(
            date="1988", label="Alpha Label",
            relations=[
                credit("producer", "Pat"),
                credit("producer", "Max", "executive"),
                credit("engineer", "Kim", "assistant"),
                credit("booking", "Nobody"),
            ],
            songs=[
                credit("vocal", "Sam", "lead vocals"),
                credit("vocal", "Ed", "background vocals"),
                credit("instrument", "Ed", "electric guitar"),
                credit("instrument", "Ed", "guitar", "solo"),
                credit("instrument", "Al", "drums (drum set)"),
                credit("instrument", "Jo", "string synthesizer", "guest"),
                {"type": "recorded at", "place": {"name": "Studio One"}},
                {"type": "performance", "work": {
                    "relations": [credit("composer", "Ed")],
                }},
            ],
        )], 1)
        self.assertEqual(info["artist"], "Alpha & Beta")
        self.assertEqual(info["released"], "1988-05-24")
        self.assertEqual(info["labels"], ["Alpha Label"])
        self.assertEqual(info["places"], ["Studio One"])
        self.assertEqual(self.roles(info, "crew"), {
            "Written by": ["Ed"], "Producer": ["Pat"],
            "Executive producer": ["Max"], "Assistant engineer": ["Kim"],
        })
        self.assertEqual(self.roles(info, "musicians"), {
            "Vocals": ["Sam"], "Backing vocals": ["Ed"], "Guitar": ["Ed"],
            "Drums": ["Al"], "String synthesizer": ["Jo"],
        })
        self.assertEqual(info["crew"][0]["role"], "Written by")
        self.assertEqual(info["musicians"][0]["role"], "Vocals")

    def test_bonus_editions_do_not_add_their_credits(self):
        short = edition(tracks=10, relations=[credit("producer", "Pat")])
        deluxe = edition(tracks=30, relations=[
            credit("producer", "Pat"), credit("producer", "Live Crew"),
        ])
        info = facts(GROUP, [deluxe, short], 10)
        self.assertEqual(self.roles(info, "crew"), {"Producer": ["Pat"]})

    def test_label_comes_from_the_first_official_edition(self):
        info = facts(GROUP, [
            edition(date="2004", label="Reissue Label"),
            edition(date="1988-05-24", label="First Label"),
            edition(date="1987", label="Pirate", status="Bootleg"),
            edition(date="1986", label="[no label]"),
            edition(label="Undated"),
        ], 1)
        self.assertEqual(info["labels"], ["First Label"])

    def test_long_lists_are_cut_and_counted(self):
        info = facts(GROUP, [edition(relations=[
            credit("writer", f"Writer {n}") for n in range(15)
        ])], 1)
        self.assertEqual(len(info["crew"][0]["names"]), 12)
        self.assertEqual(info["crew"][0]["more"], 3)

    def test_no_editions_still_gives_the_basic_facts(self):
        info = facts(GROUP, [], 1)
        self.assertEqual(info["title"], "Alpha Album")
        self.assertEqual((info["crew"], info["labels"]), ([], []))

    def test_shorten_keeps_whole_sentences(self):
        self.assertEqual(shorten("One.\n\nTwo."), "One.\nTwo.")
        self.assertEqual(shorten("First one. Second one.", 14), "First one. …")


class FakeTransport:
    def __init__(self, *payloads, status=200):
        self.payloads = list(payloads)
        self.status = status
        self.urls = []

    def get(self, url, *, headers=None, max_bytes=None):
        self.urls.append(urlparse(url))
        body = json.dumps(self.payloads.pop(0)).encode()
        return HttpResponse(status=self.status, headers={}, body=body, url=url)


class WikipediaTests(unittest.TestCase):
    def test_follows_the_item_to_the_article(self):
        transport = FakeTransport(
            {"entities": {"Q42": {"sitelinks": {
                "enwiki": {"title": "Alpha (album)"}}}}},
            {"query": {"pages": [
                {"title": "Alpha (album)", "extract": "Alpha is an album."},
            ]}},
        )
        result = WikipediaClient(transport=transport).introduction("Q42")
        self.assertEqual(result, {
            "text": "Alpha is an album.", "title": "Alpha (album)",
            "url": "https://en.wikipedia.org/wiki/Alpha_(album)",
        })
        self.assertEqual(
            [url.hostname for url in transport.urls],
            ["www.wikidata.org", "en.wikipedia.org"],
        )
        self.assertEqual(
            parse_qs(transport.urls[1].query)["titles"], ["Alpha (album)"],
        )

    def test_item_without_an_english_article(self):
        transport = FakeTransport({"entities": {"Q42": {"sitelinks": []}}})
        self.assertIsNone(
            WikipediaClient(transport=transport).introduction("Q42"),
        )

    def test_busy_answer_is_a_temporary_failure(self):
        transport = FakeTransport({}, status=429)
        with self.assertRaises(ProviderUnavailable):
            WikipediaClient(transport=transport).introduction("Q42")


class FakeClient:
    """Answers MusicBrainz requests in order and remembers them."""

    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.requests = []

    def _request_json(self, path, params, *, ttl):
        self.requests.append((path, params))
        return self.payloads.pop(0)


class DetailsTests(unittest.TestCase):
    def test_one_request_gives_the_album_and_its_editions(self):
        release = {**edition(date="1988", label="Alpha Label"),
                   "release-group": GROUP}
        client = FakeClient({"releases": [release]})
        self.assertEqual(
            AlbumDetailsClient(client).basics(ALPHA), (GROUP, [release]),
        )
        (path, params), = client.requests
        self.assertEqual((path, params["release-group"]), ("/release", ALPHA))

    def test_album_without_editions_is_asked_for_itself(self):
        client = FakeClient({"releases": []}, GROUP)
        self.assertEqual(AlbumDetailsClient(client).basics(ALPHA), (GROUP, []))
        self.assertEqual(client.requests[1][0], f"/release-group/{ALPHA}")


class FakeDetails:
    def __init__(self):
        self.calls = []
        self.error = None
        self.credits_error = None
        self.credits_calls = []
        self.producer = "Pat"
        self.group_of_calls = []

    def group_of(self, release):
        self.group_of_calls.append(release)
        return {"release-1": ALPHA, "release-2": OTHER}[release]

    def basics(self, mbid):
        self.calls.append(mbid)
        if self.error is not None:
            raise self.error
        return {**GROUP, "id": mbid}, [
            edition(date="1988", label="Alpha Label"),
        ]

    def credits(self, mbid):
        self.credits_calls.append(mbid)
        if self.credits_error is not None:
            raise self.credits_error
        return [edition(relations=[credit("producer", self.producer)])]


class FakeWikipedia:
    def __init__(self):
        self.error = None
        self.calls = []

    def introduction(self, item):
        self.calls.append(item)
        if self.error is not None:
            raise self.error
        return {"text": "Alpha is an album.", "title": "Alpha",
                "url": "https://en.wikipedia.org/wiki/Alpha"}


class ServiceCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        library = MusicLibrary(self.directory / "catalogue.sqlite")
        library.import_catalogue(_snapshot(fixture_albums()))
        library.close()
        self.cached = CachedLibrary(
            self.directory / "catalogue.sqlite", profile_key="mac-profile",
            artwork_db_path=self.directory / "artwork.sqlite",
            artwork_dir=self.directory / "artwork",
        )
        self.addCleanup(self.cached.close)
        alpha = search_release(1, ALPHA)
        self.provider = FakeProvider(
            releases=[alpha], details={"release-1": with_tracks(alpha)},
        )
        self.enrichment = ArtworkEnrichmentService(
            cached_library=self.cached,
            artwork_db_path=self.directory / "artwork.sqlite",
            artwork_dir=self.directory / "artwork",
            provider=self.provider, cover_art=object(),
            interactive_wait_budget=0,
        )
        self.addCleanup(self.enrichment.close)
        self.now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        self.details = FakeDetails()
        self.wikipedia = FakeWikipedia()
        self.store = AlbumInfoStore(self.directory / "album-info.sqlite").open()
        self.service = AlbumInfoService(
            enrichment=self.enrichment, store=self.store,
            details=self.details, wikipedia=self.wikipedia,
            clock=lambda: self.now,
        )
        self.addCleanup(self.service.close)
        self.alpha_id = next(
            item["id"] for item in self.cached.albums()["items"]
            if item["name"] == "Alpha Album"
        )

    def look_up(self, **options):
        """Both steps, as the app asks for them."""
        answer = self.service.lookup(self.alpha_id, **options)
        if answer["credits_pending"]:
            answer = self.service.lookup(self.alpha_id)
        return answer


class ServiceTests(ServiceCase):
    def test_reading_never_goes_online(self):
        answer = self.service.saved(self.alpha_id)
        self.assertEqual(answer["status"], "none")
        self.assertTrue(answer["needs_lookup"])
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.details.calls, [])

    def test_basics_come_before_the_credits(self):
        first = self.service.lookup(self.alpha_id)
        self.assertEqual(first["status"], "found")
        self.assertTrue(first["credits_pending"])
        self.assertTrue(first["needs_lookup"])
        self.assertEqual(first["info"]["released"], "1988-05-24")
        self.assertEqual(first["info"]["labels"], ["Alpha Label"])
        self.assertIsNotNone(first["info"]["introduction"])
        self.assertEqual(first["info"]["crew"], [])
        self.assertEqual(self.details.credits_calls, [])
        second = self.service.lookup(self.alpha_id)
        self.assertFalse(second["credits_pending"])
        self.assertFalse(second["needs_lookup"])
        self.assertEqual(second["info"]["crew"][0]["names"], ["Pat"])
        self.assertEqual(second["info"]["labels"], ["Alpha Label"])
        self.assertEqual(self.details.calls, [ALPHA])

    def test_the_searched_album_is_not_asked_for_again(self):
        self.look_up()
        self.assertEqual(self.details.group_of_calls, [])

    def test_failed_credits_keep_the_basics_and_are_tried_again(self):
        self.details.credits_error = ProviderUnavailable("down")
        self.service.lookup(self.alpha_id)
        with self.assertRaises(ProviderUnavailable):
            self.service.lookup(self.alpha_id)
        saved = self.service.saved(self.alpha_id)
        self.assertEqual(saved["info"]["released"], "1988-05-24")
        self.assertTrue(saved["needs_lookup"])
        self.details.credits_error = None
        self.assertFalse(self.look_up()["needs_lookup"])
        self.assertEqual(self.details.calls, [ALPHA])

    def test_looking_up_again_keeps_the_old_credits_until_the_new(self):
        self.look_up()
        self.details.producer = "Kim"
        answer = self.service.lookup(self.alpha_id, refresh=True)
        self.assertEqual(answer["info"]["crew"][0]["names"], ["Pat"])
        self.assertTrue(answer["credits_pending"])
        answer = self.service.lookup(self.alpha_id)
        self.assertEqual(answer["info"]["crew"][0]["names"], ["Kim"])

    def test_info_saved_by_the_first_version_is_complete(self):
        self.look_up()
        key = self.enrichment._identity_key(self.alpha_id)
        document = self.store.get(key)
        del document["credits_pending"]
        self.store.set(key, document)
        answer = self.service.saved(self.alpha_id)
        self.assertFalse(answer["needs_lookup"])
        self.assertFalse(answer["credits_pending"])

    def test_another_album_does_not_wait_for_this_one(self):
        other_id = next(
            item["id"] for item in self.cached.albums()["items"]
            if item["id"] != self.alpha_id
        )
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        basics = self.details.basics

        def slow(mbid):
            if mbid == ALPHA:
                started.set()
                release.wait(5)
            return basics(mbid)

        self.details.basics = slow
        ahead = threading.Thread(target=self.service.lookup,
                                 args=(self.alpha_id,))
        ahead.start()
        self.assertTrue(started.wait(5))
        answer = self.service.lookup(other_id, release_group_id=OTHER)
        self.assertEqual(answer["status"], "found")
        self.assertEqual(self.service.saved(self.alpha_id)["status"], "none")
        release.set()
        ahead.join(5)
        self.assertEqual(self.service.saved(self.alpha_id)["status"], "found")

    def test_lookup_is_saved_and_not_repeated(self):
        answer = self.look_up()
        self.assertEqual(answer["status"], "found")
        self.assertEqual(answer["info"]["labels"], ["Alpha Label"])
        self.assertEqual(
            answer["info"]["introduction"]["text"], "Alpha is an album.",
        )
        self.assertFalse(answer["needs_lookup"])
        self.now += timedelta(days=400)
        self.assertEqual(self.service.lookup(self.alpha_id), answer)
        self.assertEqual(self.service.saved(self.alpha_id), answer)
        self.assertEqual(self.details.calls, [ALPHA])

    def test_saved_info_survives_a_restart(self):
        self.service.lookup(self.alpha_id)
        self.store.close()
        self.store.open()
        self.assertEqual(self.service.saved(self.alpha_id)["status"], "found")

    def test_accepted_cover_saves_the_search(self):
        self.enrichment._artwork_store().upsert_album_enrichment(AlbumEnrichment(
            album_key=self.enrichment._identity_key(self.alpha_id),
            device_profile_key="mac-profile", album_name_exact="Alpha Album",
            musicbrainz_release_group_id=OTHER,
        ))
        self.service.lookup(self.alpha_id)
        self.assertEqual(self.details.calls, [OTHER])
        self.assertEqual(self.provider.calls, [])

    def test_missing_introduction_is_tried_again_the_next_day(self):
        self.wikipedia.error = ProviderUnavailable("busy")
        answer = self.look_up()
        self.assertEqual(answer["status"], "found")
        self.assertIsNone(answer["info"]["introduction"])
        self.assertFalse(answer["needs_lookup"])
        self.now += timedelta(days=1)
        self.wikipedia.error = None
        self.assertTrue(self.service.saved(self.alpha_id)["needs_lookup"])
        answer = self.look_up()
        self.assertIsNotNone(answer["info"]["introduction"])

    def test_outage_saves_nothing(self):
        self.details.error = ProviderUnavailable("down")
        with self.assertRaises(ProviderUnavailable):
            self.service.lookup(self.alpha_id)
        self.assertEqual(self.service.saved(self.alpha_id)["status"], "none")

    def test_unknown_album_is_remembered_for_a_month(self):
        self.provider.releases = []
        answer = self.service.lookup(self.alpha_id)
        self.assertEqual(answer["status"], "not_found")
        self.assertFalse(answer["needs_lookup"])
        self.now += timedelta(days=30)
        self.assertTrue(self.service.saved(self.alpha_id)["needs_lookup"])

    def test_wrong_album_offers_the_others_and_takes_the_choice(self):
        other = search_release(2, OTHER)
        self.provider.releases.append(other)
        self.provider.details["release-2"] = with_tracks(other)
        self.service.lookup(self.alpha_id, release_group_id=ALPHA)
        answer = self.service.reject(self.alpha_id)
        self.assertEqual(answer["status"], "choose")
        self.assertIsNone(answer["info"])
        self.assertEqual(
            [item["release_group_id"] for item in answer["choices"]], [OTHER],
        )
        answer = self.service.lookup(self.alpha_id, release_group_id=OTHER)
        self.assertEqual(answer["status"], "found")
        self.assertEqual(self.details.calls, [ALPHA, OTHER])

    def test_wrong_album_is_forgotten_even_if_the_search_fails(self):
        self.service.lookup(self.alpha_id)
        self.provider.error = ProviderUnavailable("down")
        with self.assertRaises(ProviderUnavailable):
            self.service.reject(self.alpha_id)
        self.assertIsNone(self.service.saved(self.alpha_id)["info"])

    def test_bad_choice_is_refused(self):
        with self.assertRaises(ValueError):
            self.service.lookup(self.alpha_id, release_group_id="../artist")

    def test_closed_store_reports_an_error(self):
        self.store.close()
        with self.assertRaises(AlbumInfoError):
            self.service.saved(self.alpha_id)


class RouteTests(ServiceCase):
    def setUp(self):
        super().setUp()
        self.api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(host="127.0.0.1", port=0, token="test-token",
                                 shutdown_service=False),
            cached_library=self.cached, enrichment=self.enrichment,
            album_info=self.service,
        )
        self.api.start()
        self.addCleanup(self.api.stop)

    def request(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.api.port, timeout=5)
        try:
            connection.request(
                method, path,
                body=None if body is None else json.dumps(body),
                headers={"Authorization": "Bearer test-token",
                         "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_read_look_up_and_reject(self):
        path = f"/v1/local/album-info/{self.alpha_id}"
        self.assertEqual(self.request("GET", path)[1]["status"], "none")
        status, answer = self.request("POST", path + "/lookup", {})
        self.assertEqual((status, answer["status"]), (200, "found"))
        self.assertEqual(self.request("GET", path), (200, answer))
        status, answer = self.request("POST", path + "/reject", {})
        self.assertEqual((status, answer["info"]), (200, None))

    def test_errors(self):
        path = f"/v1/local/album-info/{self.alpha_id}"
        self.assertEqual(self.request("GET", "/v1/local/album-info/999")[0], 404)
        self.assertEqual(
            self.request("POST", path + "/lookup", {"refresh": 1})[0], 422)
        self.assertEqual(
            self.request("POST", path + "/lookup",
                         {"release_group_id": "x"})[0], 422)
        self.assertEqual(self.request("POST", path + "/other", {})[0], 404)
        self.details.error = ProviderUnavailable("down")
        self.assertEqual(self.request("POST", path + "/lookup", {})[0], 503)
        self.api.album_info = None
        self.assertEqual(self.request("GET", path)[0], 503)
        self.api.album_info = self.service


if __name__ == "__main__":
    unittest.main()
