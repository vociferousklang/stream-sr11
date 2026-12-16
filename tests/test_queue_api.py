"""Offline tests for the local playback-queue HTTP routes."""
from http.client import HTTPConnection
import json
import tempfile
import unittest
from pathlib import Path

from streamsr11.cached_library import CachedLibrary
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.library_engine import MusicLibrary
from streamsr11.queue import (
    PlaybackQueue,
    QueueShutdownIncomplete,
    QueueStore,
)

from tests.test_cached_library import _snapshot
from tests.test_queue import ALBUMS, FakeController


class QueueAPITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.catalogue = self.directory / "catalogue.sqlite"
        library = MusicLibrary(self.catalogue)
        library.import_catalogue(_snapshot(ALBUMS))
        library.close()
        self.cached = CachedLibrary(
            self.catalogue, profile_key="mac-profile",
            artwork_db_path=self.directory / "artwork.sqlite",
            artwork_dir=self.directory / "artwork",
        )
        self.addCleanup(self.cached.close)
        self.controller = FakeController()
        self.queue = PlaybackQueue(
            library=self.cached, controller=self.controller,
            store=QueueStore(self.directory / "queue.sqlite").open(),
            shuffle_fn=lambda items: items.reverse(),
        )
        self.api = LocalHTTPAPI(
            service=None,
            config=HTTPAPIConfig(
                host="127.0.0.1", port=0, token="test-token",
                shutdown_service=False,
            ),
            cached_library=self.cached,
            queue=self.queue,
        )
        self.api.start()
        self.addCleanup(self.api.stop)
        self.port = self.api.port
        albums = self.cached.albums(limit=100)["items"]
        self.album_a = next(a["id"] for a in albums if a["name"] == "Album A")
        self.track_a1 = self.cached.album(self.album_a)["tracks"][0]

    def request(self, path, *, method="POST", body=None, connection=None):
        own = connection is None
        connection = connection or HTTPConnection(
            "127.0.0.1", self.port, timeout=10,
        )
        try:
            headers = {"Authorization": "Bearer test-token"}
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, json.loads(data)
        finally:
            if own:
                connection.close()

    def test_get_empty_queue(self):
        status, body = self.request("/v1/queue", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(body["entries"], [])
        self.assertIsNone(body["current"])

    def test_every_queue_answer_names_its_content(self):
        for path, body in (
            ("play-album", {"album_id": self.album_a}),
            ("add-album", {"album_id": self.album_a}),
            ("add-track", {"device_track_id": self.track_a1["device_track_id"]}),
            ("replace", {"device_track_ids": [self.track_a1["device_track_id"]]}),
            ("play", {}), ("next", {}), ("previous", {}),
            ("shuffle", {"enabled": True}), ("repeat", {"mode": "all"}),
            ("detach", {}), ("clear-upcoming", {}), ("clear", {}),
        ):
            status, answer = self.request("/v1/queue/" + path, body=body)
            self.assertEqual(status, 200, path)
            _, queue = self.request("/v1/queue", method="GET")
            self.assertEqual(answer["tag"], queue["tag"], path)

    def test_unchanged_queue_is_not_sent_again(self):
        _, queue = self.request(
            "/v1/queue/play-album", body={"album_id": self.album_a},
        )
        path = f"/v1/queue?unless={queue['tag']}"
        # A save that only moves the time stamp is not a change.
        self.queue._save()
        self.assertEqual(
            self.request(path, method="GET"),
            (200, {"tag": queue["tag"], "unchanged": True}),
        )
        # A change without a new revision still counts.
        self.queue._state.message = "something to show"
        _, changed = self.request(path, method="GET")
        self.assertEqual(changed["message"], "something to show")
        self.assertNotEqual(changed["tag"], queue["tag"])

    def test_play_album_and_mutate_queue(self):
        status, body = self.request(
            "/v1/queue/play-album", body={"album_id": self.album_a},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["current"]["title"], "A1")
        self.assertEqual(body["mode"], "album_native")
        status, body = self.request(
            "/v1/queue/add-track",
            body={"device_track_id": self.track_a1["device_track_id"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["entries"]), 5)
        entry_id = body["entries"][-1]["entry_id"]
        status, body = self.request(
            "/v1/queue/remove", body={"entry_id": entry_id},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["entries"]), 4)
        status, body = self.request(
            "/v1/queue/reorder",
            body={"entry_id": body["entries"][-1]["entry_id"], "new_index": 0},
        )
        self.assertEqual(status, 200)
        status, body = self.request("/v1/queue/next", body={})
        self.assertEqual(status, 200)
        status, body = self.request("/v1/queue/previous", body={})
        self.assertEqual(status, 200)
        status, body = self.request(
            "/v1/queue/shuffle", body={"enabled": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["shuffle"])
        status, body = self.request(
            "/v1/queue/repeat", body={"mode": "all"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["repeat"], "all")
        status, body = self.request("/v1/queue/clear-upcoming", body={})
        self.assertEqual(status, 200)
        status, body = self.request("/v1/queue/clear", body={})
        self.assertEqual(status, 200)
        self.assertEqual(body["entries"], [])

    def test_add_album_and_replace(self):
        status, body = self.request(
            "/v1/queue/add-album", body={"album_id": self.album_a},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["entries"]), 4)
        status, body = self.request(
            "/v1/queue/replace",
            body={"device_track_ids": [self.track_a1["device_track_id"]]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["entries"]), 1)
        self.assertEqual(body["entries"][0]["title"], "A1")

    def test_invalid_batch_leaves_existing_queue_untouched(self):
        self.queue.add_album(self.album_a)
        before = self.queue.snapshot()["entries"]
        status, _ = self.request("/v1/queue/replace", body={
            "device_track_ids": [self.track_a1["device_track_id"], 999999],
        })
        self.assertEqual(status, 422)
        self.assertEqual(self.queue.snapshot()["entries"], before)

    def test_play_requires_connection(self):
        self.controller.connected = False
        status, body = self.request(
            "/v1/queue/play-album", body={"album_id": self.album_a},
        )
        self.assertEqual(status, 503)
        self.assertEqual(body["error"], "queue_unavailable")

    def test_invalid_request_then_valid_on_same_connection(self):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            status, _ = self.request(
                "/v1/queue/play-album", body={"album_id": "not-an-int"},
                connection=connection,
            )
            self.assertEqual(status, 422)
            status, body = self.request(
                "/v1/queue/add-album", body={"album_id": self.album_a},
                connection=connection,
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(body["entries"]), 4)
        finally:
            connection.close()

    def test_persistent_play_then_get_on_same_connection(self):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            status, _ = self.request(
                "/v1/queue/play-album", body={"album_id": self.album_a},
                connection=connection,
            )
            self.assertEqual(status, 200)
            status, body = self.request(
                "/v1/queue", method="GET", connection=connection,
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["current"]["title"], "A1")
        finally:
            connection.close()

    def test_add_album_does_not_activate(self):
        status, body = self.request(
            "/v1/queue/add-album", body={"album_id": self.album_a},
        )
        self.assertEqual(status, 200)
        self.assertFalse(body["active"])
        self.assertEqual(len(body["entries"]), 4)

    def test_detach_route(self):
        status, body = self.request(
            "/v1/queue/play-album", body={"album_id": self.album_a},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["active"])
        status, body = self.request(
            "/v1/queue/detach", body={"message": "owner selected another track"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(body["active"])
        self.assertTrue(body["detached"])
        self.assertEqual(body["message"], "owner selected another track")
        self.assertEqual(body["detach_reason"], "owner_selection")

    def test_stale_generation_rejected(self):
        status, body = self.request(
            "/v1/queue/play-album",
            body={"album_id": self.album_a, "expected_generation_id": 999},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "stale_queue")

    def test_stale_track_title_rejected(self):
        status, body = self.request(
            "/v1/queue/add-track",
            body={
                "device_track_id": self.track_a1["device_track_id"],
                "expected_title": "Wrong title",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "stale_queue")

    def test_stop_success_closes_queue_and_server(self):
        self.api.stop()
        self.assertIsNone(self.api._server)
        self.assertIsNone(self.api.shutdown_error)
        self.assertIsNone(self.queue.store._connection)
        self.api.queue = None

    def test_stop_propagates_incomplete_queue_shutdown(self):
        class FailingQueue:
            def __init__(self):
                self.store_closed = False
                self.timeout = None

            def close(self, *, timeout=30.0):
                self.timeout = timeout
                raise QueueShutdownIncomplete(
                    "synthetic in-flight queue command"
                )

        real_queue = self.queue
        failing = FailingQueue()
        self.api.queue = failing
        try:
            with self.assertRaises(QueueShutdownIncomplete):
                self.api.stop()
            self.assertIsNone(self.api._server)
            self.assertIn("synthetic", self.api.shutdown_error)
            self.assertEqual(failing.timeout, 10.0)
            self.assertFalse(failing.store_closed)
        finally:
            self.api.queue = None
            real_queue.close()

    def test_queue_unavailable_when_not_configured(self):
        self.addCleanup(self.queue.close)
        self.api.queue = None
        status, body = self.request("/v1/queue", method="GET")
        self.assertEqual(status, 503)
        self.assertEqual(body["error"], "queue_unavailable")


if __name__ == "__main__":
    unittest.main()
