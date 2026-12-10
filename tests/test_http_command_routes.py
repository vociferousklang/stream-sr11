"""Regression: HTTP playback routes must reach the real service methods.

Testing with a real SR11 found that
``/v1/commands/next`` and ``/v1/commands/previous`` looked up ``next`` and
``previous`` on the service, which only defines ``next_track`` and
``previous_track``.  Every press returned 500 before any device contact.  The
existing HTTP tests used a fake service, so the mismatch went unnoticed.  These
tests drive the routes against the real ``StreamSR11Service`` (over a fake
shared session) and check the method names on ``LivePlaybackController``.
"""
import tempfile
import unittest

from tests import test_http_api
from tests.test_service import make_service
from streamsr11.coordinator import NextIntent, PreviousIntent, ToggleIntent
from streamsr11.http_api import _COMMAND_METHODS, HTTPAPIConfig, LocalHTTPAPI
from streamsr11.live_controller import LivePlaybackController
from streamsr11.service import StreamSR11Service


class CommandRouteTests(unittest.TestCase):
    request = test_http_api.HTTPAPITests.request

    def test_route_methods_exist_on_real_service_and_controller(self):
        for route, method in _COMMAND_METHODS.items():
            with self.subTest(route=route):
                self.assertTrue(callable(getattr(StreamSR11Service, method, None)))
                self.assertTrue(
                    callable(getattr(LivePlaybackController, method, None)),
                )

    def test_each_command_route_reaches_the_real_service(self):
        expected = {
            'play': (ToggleIntent, {'require_paused': True}),
            'pause': (ToggleIntent, {'require_playing': True}),
            'next': (NextIntent, {}),
            'previous': (PreviousIntent, {}),
        }
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            api = LocalHTTPAPI(service, HTTPAPIConfig(
                port=0, token='test-token', max_request_bytes=2048,
                max_connections=8, event_buffer=8, heartbeat_seconds=1.0,
            ))
            api.start()
            self.addCleanup(api.stop)
            service.start()
            self.addCleanup(service.shutdown)
            for route, (intent_type, fields) in expected.items():
                with self.subTest(route=route):
                    status, _, body = self.request(
                        api, 'POST', f'/v1/commands/{route}',
                        {'request_id': f'route-{route}'},
                    )
                    self.assertEqual(status, 200, body)
                    self.assertEqual(body['operation'], route)
                    self.assertEqual(body['request_id'], f'route-{route}')
                    intent = shared.commands[-1]
                    self.assertIsInstance(intent, intent_type)
                    self.assertEqual(intent.request_id, f'route-{route}')
                    for name, value in fields.items():
                        self.assertEqual(getattr(intent, name), value)
            self.assertEqual(len(shared.commands), 4)


if __name__ == '__main__':
    unittest.main()
