"""Offline tests for the local enrichment HTTP routes."""
from http.client import HTTPConnection
import json
import tempfile
import unittest
from pathlib import Path

from streamsr11.cached_library import CachedLibrary
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library_engine import MusicLibrary
from streamsr11.metadata import ProviderThrottled

from tests.test_artwork import image_bytes
from tests.test_cached_library import _snapshot, fixture_albums


class FakeMatch:
    def as_dict(self):
        return {
            "album_id": 1,
            "album_name": "Alpha Album",
            "decision": "accepted",
            "confidence": 0.95,
            "best": {"mbid": "release-alpha"},
            "alternatives": [],
        }


class FakeResult:
    def __init__(self, status="accepted"):
        self.status = status

    def as_dict(self):
        return {
            "album_id": 1,
            "album_name": "Alpha Album",
            "status": self.status,
            "confidence": 0.95,
            "artwork_imported": self.status == "accepted",
        }


class FakeEnrichment:
    def __init__(self):
        self.find_calls = []
        self.apply_calls = []
        self.manual_calls = []
        self.error = None

    def coverage(self):
        return {"total_albums": 5, "with_artwork": 0, "without_artwork": 5}

    def missing_artwork_albums(self, *, limit=None):
        return [{"id": 1, "name": "Alpha Album", "artwork": {"available": False}}]

    def find_candidates(self, album_id, *, title=None, artist=None):
        self.find_calls.append(album_id)
        if self.error is not None:
            raise self.error
        return FakeMatch()

    def apply_candidate(self, album_id, candidate_id, *, title=None,
                        artist=None):
        self.apply_calls.append((album_id, candidate_id))
        return FakeResult()

    def import_manual_artwork(self, album_id, data, *, original_name=""):
        self.manual_calls.append((album_id, data, original_name))
        return FakeResult()


class FakeJob:
    def __init__(self, job_id):
        self.job_id = job_id

    def as_dict(self):
        return {
            "job_id": self.job_id,
            "status": "running",
            "progress": {"total": 1, "processed": 0},
            "results": [],
        }


class FakeJobs:
    def __init__(self):
        self.started = []
        self.cancelled = []

    def start(self, *, album_ids=None, limit=None, auto_accept=True,
              force=False):
        self.started.append((album_ids, limit, auto_accept))
        return "job-1"

    def get(self, job_id):
        return FakeJob(job_id).as_dict()

    def cancel(self, job_id):
        self.cancelled.append(job_id)
        return True

    def list(self):
        return [FakeJob("job-1").as_dict()]


class EnrichmentAPITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot(fixture_albums()))
        library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.directory / "artwork.sqlite",
            artwork_dir=self.directory / "artwork",
        )
        self.addCleanup(self.cached.close)
        self.enrichment = FakeEnrichment()
        self.jobs = FakeJobs()
        self.api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(
                host="127.0.0.1", port=0, token="test-token",
                shutdown_service=False,
            ),
            cached_library=self.cached,
            enrichment=self.enrichment,
            enrichment_jobs=self.jobs,
        )
        self.api.start()
        self.addCleanup(self.api.stop)
        self.port = self.api.port

    def request(self, path, *, method="POST", body=None, content_type=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Authorization": "Bearer test-token"}
            payload = None
            if body is not None:
                if isinstance(body, (bytes, bytearray)):
                    payload = bytes(body)
                    headers["Content-Type"] = content_type or "application/octet-stream"
                else:
                    payload = json.dumps(body).encode("utf-8")
                    headers["Content-Type"] = "application/json"
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, data
        finally:
            connection.close()

    def test_coverage_route(self):
        status, raw = self.request(
            "/v1/local/enrichment/coverage", method="GET",
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["total_albums"], 5)

    def test_missing_route(self):
        status, raw = self.request(
            "/v1/local/enrichment/missing", method="GET",
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["items"][0]["name"], "Alpha Album")

    def test_find_route(self):
        status, raw = self.request(
            "/v1/local/enrichment/albums/1/find",
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["decision"], "accepted")
        self.assertEqual(self.enrichment.find_calls, [1])

    def test_find_route_maps_throttling(self):
        self.enrichment.error = ProviderThrottled("slow down")
        status, raw = self.request(
            "/v1/local/enrichment/albums/1/find",
        )
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(raw)["error"], "provider_throttled")

    def test_apply_route(self):
        status, raw = self.request(
            "/v1/local/enrichment/albums/1/apply",
            body={"candidate_id": "musicbrainz:release:release-alpha"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["artwork_imported"])
        self.assertEqual(
            self.enrichment.apply_calls,
            [(1, "musicbrainz:release:release-alpha")],
        )

    def test_apply_requires_candidate(self):
        status, raw = self.request(
            "/v1/local/enrichment/albums/1/apply", body={},
        )
        self.assertEqual(status, 422)
        self.assertEqual(json.loads(raw)["error"], "invalid_body")

    def test_run_and_job_routes(self):
        status, raw = self.request(
            "/v1/local/enrichment/run",
            body={"album_ids": [1], "limit": 1, "auto_accept": True},
        )
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(raw)["job_id"], "job-1")
        self.assertEqual(self.jobs.started, [([1], 1, True)])
        status, raw = self.request(
            "/v1/local/enrichment/jobs/job-1", method="GET",
        )
        self.assertEqual(status, 200)
        status, raw = self.request(
            "/v1/local/enrichment/jobs/job-1/cancel",
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.jobs.cancelled, ["job-1"])

    def test_run_rejects_invalid_album_ids(self):
        status, raw = self.request(
            "/v1/local/enrichment/run", body={"album_ids": ["1"]},
        )
        self.assertEqual(status, 422)

    def test_manual_artwork_upload(self):
        status, raw = self.request(
            "/v1/local/artwork/1",
            body=image_bytes(),
            content_type="image/png",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.enrichment.manual_calls), 1)
        self.assertEqual(self.enrichment.manual_calls[0][0], 1)
        self.assertEqual(
            self.enrichment.manual_calls[0][1], image_bytes(),
        )

    def test_manual_artwork_rejects_non_image(self):
        status, raw = self.request(
            "/v1/local/artwork/1",
            body=b"not an image",
            content_type="text/plain",
        )
        self.assertEqual(status, 415)

    # --- persistent keep-alive connection regressions -----------------

    def connection(self):
        return HTTPConnection("127.0.0.1", self.port, timeout=5)

    def send(self, connection, path, *, method="POST", body=None,
             content_type=None, auth=True):
        headers = {}
        if auth:
            headers["Authorization"] = "Bearer test-token"
        payload = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                payload = bytes(body)
                headers["Content-Type"] = (
                    content_type or "application/octet-stream"
                )
            else:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()

    def test_find_then_apply_on_same_connection(self):
        connection = self.connection()
        try:
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/find",
                body={},
            )
            self.assertEqual(status, 200)
            status, raw = self.send(
                connection, "/v1/local/enrichment/albums/1/apply",
                body={"candidate_id": "musicbrainz:release:release-alpha"},
            )
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["artwork_imported"])
        finally:
            connection.close()

    def test_find_then_coverage_on_same_connection(self):
        connection = self.connection()
        try:
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/find",
                body={},
            )
            self.assertEqual(status, 200)
            status, raw = self.send(
                connection, "/v1/local/enrichment/coverage", method="GET",
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["total_albums"], 5)
        finally:
            connection.close()

    def test_cancel_then_job_status_on_same_connection(self):
        connection = self.connection()
        try:
            status, _ = self.send(
                connection, "/v1/local/enrichment/jobs/job-1/cancel",
                body={},
            )
            self.assertEqual(status, 200)
            status, raw = self.send(
                connection, "/v1/local/enrichment/jobs/job-1",
                method="GET",
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["job_id"], "job-1")
        finally:
            connection.close()

    def test_repeated_find_on_same_connection(self):
        connection = self.connection()
        try:
            for _ in range(4):
                status, _ = self.send(
                    connection, "/v1/local/enrichment/albums/1/find",
                    body={},
                )
                self.assertEqual(status, 200)
        finally:
            connection.close()

    def test_invalid_request_then_valid_on_same_connection(self):
        connection = self.connection()
        try:
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/apply",
                body=b"not-json", content_type="application/json",
            )
            self.assertEqual(status, 400)
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/find",
                body={},
            )
            self.assertEqual(status, 200)
        finally:
            connection.close()

    def test_manual_upload_then_find_on_same_connection(self):
        connection = self.connection()
        try:
            status, _ = self.send(
                connection, "/v1/local/artwork/1",
                body=image_bytes(), content_type="image/png",
            )
            self.assertEqual(status, 200)
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/find",
                body={},
            )
            self.assertEqual(status, 200)
        finally:
            connection.close()

    def test_unauthenticated_body_closes_connection(self):
        connection = self.connection()
        try:
            connection.request(
                "POST", "/v1/local/enrichment/albums/1/find",
                body=b"{}", headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 401)
            self.assertEqual(response.getheader("Connection"), "close")
            response.read()
            # HTTPConnection may reconnect transparently; the important
            # guarantee is that the unread body can never become a 501.
            status, _ = self.send(
                connection, "/v1/local/enrichment/albums/1/find",
                body={},
            )
            self.assertNotEqual(status, 501)
        finally:
            connection.close()

    def test_enrichment_unavailable(self):
        self.api.enrichment = None
        status, raw = self.request(
            "/v1/local/enrichment/coverage", method="GET",
        )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(raw)["error"], "enrichment_unavailable")


if __name__ == "__main__":
    unittest.main()
