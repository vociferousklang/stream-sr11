"""Offline tests for the loopback HTTP/JSON and SSE adapter."""
from dataclasses import replace
from http.client import HTTPConnection
import json
import socket
import tempfile
import threading
import time
import unittest

from streamsr11.coordinator import CommandState
from streamsr11.http_api import (
    HTTPAPIConfig,
    LocalHTTPAPI,
    _translate_service_error,
)
from streamsr11.library import BrowseContext, Track
from streamsr11.service import (
    Capabilities,
    Capability,
    CommandResult,
    DeviceConfig,
    DuplicateRequestError,
    DurableCommandOutcome,
    EventKind,
    LibraryKind,
    LibraryResult,
    NowPlaying,
    ServiceBusy,
    ServiceEvent,
    ServiceJournalBusy,
    ServiceNotRunning,
    ServiceState,
    ServiceStatus,
    ServiceUnavailable,
    ServiceUncertaintyBlocked,
    SubscriptionClosed,
    UncertaintyReport,
    ValidationLevel,
)


def now_playing():
    return NowPlaying(
        track_id=1, pos_id=1, title='Track', artist='Artist', album='Album',
        state=0, progress_ms=1000, work_mode='LOCAL',
        track_observed_at=1.0, state_observed_at=1.0, progress_observed_at=1.0,
        track_freshness='fresh', state_freshness='fresh',
        progress_freshness='fresh', progress_provisional=False,
        track_provenance='observed', state_provenance='observed',
        progress_provenance='observed', connected=True, generation=1,
        disconnected_at=None, conflict_reason=None,
        estimated_progress_ms=1000, stale_frame_count=0,
    )


def service_status(state=ServiceState.RUNNING):
    return ServiceStatus(
        state=state,
        device=DeviceConfig('127.0.0.1', 12100, 'test'),
        connected=True, generation=1, observation_active=True,
        observation_suspended=False, busy=False,
        blocking_uncertainty=False, pending_commit=False,
        journal_revision=73, last_error=None,
    )


def command_result(state=CommandState.CONFIRMED, request_id='req-1'):
    return CommandResult(
        request_id=request_id, intent_id='intent-1', operation='play',
        state=state, generation=1, transmission_possible=True,
        device_confirmed=state == CommandState.CONFIRMED,
        durable=True if state == CommandState.CONFIRMED else None,
        effect='playing', reason=None, started_at=0.0, finished_at=0.1,
        observation_restored=True, restore_error=None,
        now_playing=now_playing(),
    )


def capabilities():
    return Capabilities(
        shared_session=True, one_shot_fallback=True,
        operations=(
            Capability('play', ValidationLevel.PHYSICAL),
            Capability('next', ValidationLevel.OFFLINE),
        ),
        library=Capability('library', ValidationLevel.OFFLINE),
        events=True,
    )


class FakeSubscription:
    def __init__(self, max_buffer):
        self._events = []
        self._condition = threading.Condition()
        self._closed = False
        self._dropped = 0
        self.max_buffer = max_buffer

    @property
    def dropped(self):
        with self._condition:
            return self._dropped

    def push(self, event):
        with self._condition:
            if self._closed:
                return
            if len(self._events) >= self.max_buffer:
                self._events.pop(0)
                self._dropped += 1
            self._events.append(event)
            self._condition.notify()

    def next(self, timeout=None):
        with self._condition:
            if not self._events:
                if self._closed:
                    raise SubscriptionClosed('closed')
                if not self._condition.wait(timeout):
                    from streamsr11.service import EventTimeout
                    raise EventTimeout('timeout')
                if not self._events and self._closed:
                    raise SubscriptionClosed('closed')
            return self._events.pop(0)

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()


class FakeService:
    def __init__(self):
        self._status = service_status()
        self._now = now_playing()
        self._command = command_result()
        self._library = LibraryResult(
            kind=LibraryKind.ALL_SONGS, rows=(Track(1, 'Track', 'Artist'),),
            reported_total=1, retrieved_count=1, pages=1, complete=True,
            reason=None, cancelled=False, diagnostics=None,
            observation_restored=True, restore_error=None,
        )
        self.calls = []
        self.start_calls = 0
        self.shutdown_calls = 0
        self.subscription = None
        self.command_exception = None
        self.command_block_event = None
        self.command_release = threading.Event()
        self.library_block = False
        self.library_entered = threading.Event()
        self.library_release = threading.Event()
        self._last_command = None
        self._outcomes = {}

    def start(self):
        self.start_calls += 1
        self._status = service_status(ServiceState.RUNNING)

    def shutdown(self, *, timeout=10.0):
        self.shutdown_calls += 1
        self._status = service_status(ServiceState.STOPPED)

    def status(self):
        return self._status

    def now_playing(self):
        return self._now

    def capabilities(self):
        return capabilities()

    def uncertainty(self):
        return UncertaintyReport(
            available=True, revision=73, pending_commit=False,
            blocking=(), error=None,
        )

    @property
    def last_command(self):
        return self._last_command

    def command_outcome(self, request_id):
        self.calls.append(('command_outcome', request_id, {}))
        return self._outcomes.get(request_id)

    def _run(self, name, request_id=None, **kwargs):
        self.calls.append((name, request_id, kwargs))
        if self.command_block_event is not None:
            self.command_block_event.set()
            self.command_release.wait(3)
        if self.command_exception is not None:
            raise self.command_exception
        result = replace(
            self._command,
            request_id=request_id or 'generated',
            operation=name,
        )
        self._last_command = result
        return result

    def play(self, *, request_id=None):
        return self._run('play', request_id)

    def pause(self, *, request_id=None):
        return self._run('pause', request_id)

    def next_track(self, *, request_id=None):
        return self._run('next', request_id)

    def previous_track(self, *, request_id=None):
        return self._run('previous', request_id)

    def seek(self, position_ms, *, request_id=None, **kwargs):
        return self._run('seek', request_id, position_ms=position_ms, **kwargs)

    def select_track(self, request):
        return self._run('select', request.request_id, request=request)

    def library(self, request, *, cancel=None):
        self.calls.append(('library', None, {'request': request}))
        if self.library_block:
            self.library_entered.set()
            while not self.library_release.wait(0.02):
                if cancel is not None and cancel.is_set():
                    return replace(
                        self._library, cancelled=True, complete=False,
                        reason='cancelled', rows=(), retrieved_count=0, pages=0,
                    )
        return self._library

    def subscribe(self, *, max_buffer=None):
        self.subscription = FakeSubscription(max_buffer or 16)
        return self.subscription


class HTTPAPITests(unittest.TestCase):
    def test_journal_busy_maps_to_retryable_conflict(self):
        error = _translate_service_error(ServiceJournalBusy('journal locked'))
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, 'journal_busy')

    def make(self, **config):
        service = FakeService()
        defaults = dict(
            port=0, token='test-token', max_request_bytes=2048,
            max_connections=8, event_buffer=8, heartbeat_seconds=1.0,
            shutdown_service=True,
        )
        defaults.update(config)
        api = LocalHTTPAPI(service, HTTPAPIConfig(**defaults))
        api.start()
        self.addCleanup(api.stop)
        return api, service

    def request(self, api, method, path, body=None, *, token=True,
                origin=None, content_type=True, headers=None, timeout=3):
        conn = HTTPConnection('127.0.0.1', api.port, timeout=timeout)
        request_headers = dict(headers or {})
        if token:
            request_headers['Authorization'] = f'Bearer {api.token}'
        if origin is not None:
            request_headers['Origin'] = origin
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body).encode()
            else:
                data = body
            if content_type:
                request_headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=data, headers=request_headers)
        response = conn.getresponse()
        raw = response.read()
        result_headers = dict(response.getheaders())
        conn.close()
        try:
            parsed = json.loads(raw.decode())
        except Exception:
            parsed = raw
        return response.status, result_headers, parsed

    def test_config_rejects_non_loopback_and_invalid_limits(self):
        for host in ('0.0.0.0', '192.168.1.10', '::'):
            with self.assertRaises(ValueError):
                HTTPAPIConfig(host=host)
        with self.assertRaises(ValueError):
            HTTPAPIConfig(request_timeout=0)
        with self.assertRaises(ValueError):
            HTTPAPIConfig(request_timeout=301)
        with self.assertRaises(ValueError):
            HTTPAPIConfig(allowed_origins=('*',))
        with self.assertRaises(ValueError):
            HTTPAPIConfig(max_connections=0)

    def test_auth_origin_and_host(self):
        api, _ = self.make()
        status, _, _ = self.request(api, 'GET', '/v1/status', token=False)
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            api, 'GET', '/v1/status', token=True, origin='http://evil.example',
        )
        self.assertEqual(status, 403)
        status, headers, body = self.request(
            api, 'GET', '/v1/status', origin=f'http://127.0.0.1:{api.port}',
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Access-Control-Allow-Origin'),
                         f'http://127.0.0.1:{api.port}')
        self.assertNotEqual(headers.get('Access-Control-Allow-Origin'), '*')

        sock = socket.create_connection(('127.0.0.1', api.port), timeout=2)
        sock.sendall(
            f'GET /v1/status HTTP/1.1\r\nHost: evil.example\r\n'
            f'Authorization: Bearer {api.token}\r\nConnection: close\r\n\r\n'.encode()
        )
        response = sock.recv(4096)
        sock.close()
        self.assertIn(b' 403 ', response.split(b'\r\n', 1)[0])

    def test_invalid_oversized_and_unsupported_bodies(self):
        api, _ = self.make(max_request_bytes=1024)
        status, _, _ = self.request(api, 'POST', '/v1/commands/play', body=b'{')
        self.assertEqual(status, 400)
        status, _, _ = self.request(
            api, 'POST', '/v1/commands/play', body=b'[]',
        )
        self.assertEqual(status, 422)
        status, _, _ = self.request(
            api, 'POST', '/v1/commands/play', body=b'{}', content_type=False,
        )
        self.assertEqual(status, 415)
        status, _, _ = self.request(
            api, 'POST', '/v1/commands/play', body={'x': 'a' * 2000},
        )
        self.assertEqual(status, 413)
        status, _, _ = self.request(api, 'PUT', '/v1/status', body={})
        self.assertEqual(status, 405)

    def test_typed_get_and_command_endpoints(self):
        api, service = self.make()
        for path, keys in (
            ('/v1/status', ('state', 'connected')),
            ('/v1/capabilities', ('shared_session', 'operations')),
            ('/v1/now-playing', ('track_id', 'track_freshness')),
            ('/v1/uncertainty', ('available', 'blocking')),
        ):
            status, _, body = self.request(api, 'GET', path)
            self.assertEqual(status, 200)
            for key in keys:
                self.assertIn(key, body)

        status, _, body = self.request(
            api, 'POST', '/v1/commands/play', body={'request_id': 'play-http'},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body['request_id'], 'play-http')
        self.assertEqual(service.calls[-1][0], 'play')

        status, _, _ = self.request(
            api, 'POST', '/v1/commands/seek',
            body={'position_ms': 45000, 'request_id': 'seek-http',
                  'expected_track_id': 7},
        )
        self.assertEqual(status, 200)
        self.assertEqual(service.calls[-1][2]['position_ms'], 45000)
        self.assertEqual(service.calls[-1][2]['expected_track_id'], 7)

        calls = len(service.calls)
        for bad in ('7', -1, True):
            status, _, _ = self.request(
                api, 'POST', '/v1/commands/seek',
                body={'position_ms': 45000, 'expected_track_id': bad},
            )
            self.assertEqual(status, 422)
        self.assertEqual(len(service.calls), calls)

        status, _, _ = self.request(
            api, 'POST', '/v1/commands/select',
            body={
                'context': 'all_songs', 'position': 1,
                'expected_title': '"8260"', 'expected_id': 643,
                'expected_total': 2979, 'fast': True,
                'request_id': 'select-http',
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(service.calls[-1][0], 'select')

        status, _, _ = self.request(
            api, 'POST', '/v1/commands/select',
            body={
                'context': 'artist', 'context_name': 'Max Orwin',
                'position': 1, 'expected_title': '"8260"',
                'expected_id': 643, 'fast': True,
                'request_id': 'artist-select-http',
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            service.calls[-1][2]['request'].context,
            BrowseContext.ARTIST_TRACKS,
        )

    def test_request_specific_durable_outcome_lookup(self):
        api, service = self.make()
        service._outcomes['req-1'] = DurableCommandOutcome(
            request_id='req-1', intent_id='intent-1', description='toggle',
            state=CommandState.CONFIRMED, generation=1,
            transmission_possible=True, device_confirmed=True, durable=True,
            reason=None, created_at=1.0, finished_at=2.0,
            journal_revision=73, pending_commit=False,
        )
        status, _, body = self.request(api, 'GET', '/v1/commands/req-1')
        self.assertEqual(status, 200)
        self.assertEqual(body['request_id'], 'req-1')
        self.assertEqual(body['state'], 'confirmed')
        self.assertTrue(body['durable'])
        self.assertTrue(body['device_confirmed'])
        self.assertEqual(body['journal_revision'], 73)
        self.assertFalse(any(call[0] == 'play' for call in service.calls))

        status, _, body = self.request(api, 'GET', '/v1/commands/missing')
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'no_command')

        status, _, _ = self.request(api, 'GET', '/v1/commands/a%2Fb')
        self.assertEqual(status, 404)

    def test_last_command_endpoint_still_routes(self):
        api, service = self.make()
        status, _, _ = self.request(api, 'GET', '/v1/commands/last')
        self.assertEqual(status, 404)
        service._last_command = command_result()
        status, _, body = self.request(api, 'GET', '/v1/commands/last')
        self.assertEqual(status, 200)
        self.assertEqual(body['request_id'], 'req-1')

    def test_transport_failure_is_not_a_command_outcome(self):
        api, service = self.make()
        service.command_exception = ServiceUnavailable('link down')
        status, _, body = self.request(api, 'POST', '/v1/commands/play', body={})
        self.assertEqual(status, 503)
        self.assertEqual(body['error'], 'service_unavailable')
        self.assertIsNone(service.last_command)

    def test_request_read_timeout(self):
        api, _ = self.make(request_timeout=0.2)
        sock = socket.create_connection(('127.0.0.1', api.port), timeout=3)
        sock.sendall(
            f'POST /v1/commands/play HTTP/1.1\r\nHost: 127.0.0.1:{api.port}\r\n'
            f'Authorization: Bearer {api.token}\r\n'
            f'Content-Type: application/json\r\nContent-Length: 10\r\n'
            f'Connection: close\r\n\r\n'.encode() + b'{'
        )
        data = b''
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
            if b'\r\n\r\n' in data:
                break
        sock.close()
        self.assertIn(b' 408 ', data.split(b'\r\n', 1)[0])

    def test_connection_limit_before_handlers(self):
        api, _ = self.make(max_connections=1, heartbeat_seconds=30.0)
        sock = socket.create_connection(('127.0.0.1', api.port), timeout=3)
        sock.sendall(
            f'GET /v1/events HTTP/1.1\r\nHost: 127.0.0.1:{api.port}\r\n'
            f'Authorization: Bearer {api.token}\r\n'
            f'Connection: keep-alive\r\n\r\n'.encode()
        )
        data = b''
        deadline = time.monotonic() + 3.0
        while b'event: snapshot' not in data and time.monotonic() < deadline:
            data += sock.recv(4096)
        self.assertIn(b'event: snapshot', data)

        status, _, body = self.request(api, 'GET', '/v1/status')
        self.assertEqual(status, 503)
        self.assertEqual(body['error'], 'busy')
        sock.close()

    def test_deterministic_shutdown_joins_handlers(self):
        api, service = self.make(heartbeat_seconds=30.0)
        server = api._server
        sock = socket.create_connection(('127.0.0.1', api.port), timeout=3)
        sock.sendall(
            f'GET /v1/events HTTP/1.1\r\nHost: 127.0.0.1:{api.port}\r\n'
            f'Authorization: Bearer {api.token}\r\n'
            f'Connection: keep-alive\r\n\r\n'.encode()
        )
        data = b''
        deadline = time.monotonic() + 3.0
        while b'event: snapshot' not in data and time.monotonic() < deadline:
            data += sock.recv(4096)
        self.assertIn(b'event: snapshot', data)
        sock.close()
        api.stop()
        self.assertIsNone(api._server)
        self.assertFalse(server._handler_threads)
        self.assertGreaterEqual(service.shutdown_calls, 1)
        self.assertTrue(server.permits.acquire(blocking=False))
        server.permits.release()

    def test_duplicate_busy_and_uncertain_errors(self):
        api, service = self.make()
        service.command_exception = DuplicateRequestError('duplicate')
        status, _, body = self.request(api, 'POST', '/v1/commands/play', body={})
        self.assertEqual(status, 409)
        self.assertEqual(body['error'], 'duplicate_request')

        service.command_exception = ServiceBusy('busy')
        status, _, body = self.request(api, 'POST', '/v1/commands/play', body={})
        self.assertEqual(status, 409)

        service.command_exception = ServiceUncertaintyBlocked('blocked')
        status, _, body = self.request(api, 'POST', '/v1/commands/play', body={})
        self.assertEqual(status, 409)

        service.command_exception = None
        service._command = command_result(CommandState.UNCERTAIN)
        status, _, body = self.request(api, 'POST', '/v1/commands/play', body={})
        self.assertEqual(status, 200)
        self.assertEqual(body['state'], 'uncertain')

    def test_library_and_cancellation(self):
        api, service = self.make()
        status, _, body = self.request(
            api, 'POST', '/v1/library/query', body={'kind': 'all_songs'},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body['complete'])
        self.assertIn('operation_id', body)

        service.library_block = True
        service.library_entered.clear()
        result = []

        def run():
            result.append(self.request(
                api, 'POST', '/v1/library/query',
                body={'kind': 'all_songs', 'operation_id': 'cancel-me'},
                timeout=5,
            ))

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(service.library_entered.wait(2.0))
        status, _, cancelled = self.request(api, 'DELETE', '/v1/library/cancel-me')
        self.assertEqual(status, 202)
        self.assertTrue(cancelled['cancelled'])
        thread.join(5.0)
        self.assertFalse(thread.is_alive())
        status, _, body = result[0]
        self.assertEqual(status, 200)
        self.assertTrue(body['cancelled'])
        self.assertFalse(body['complete'])

    def test_service_lifecycle_and_graceful_stop(self):
        api, service = self.make()
        status, _, _ = self.request(api, 'POST', '/v1/service/start', body={})
        self.assertEqual(status, 200)
        self.assertEqual(service.start_calls, 1)
        status, _, _ = self.request(api, 'POST', '/v1/service/shutdown', body={})
        self.assertEqual(status, 200)
        self.assertEqual(service.shutdown_calls, 1)
        api.stop()
        self.assertGreaterEqual(service.shutdown_calls, 1)
        with self.assertRaises(OSError):
            socket.create_connection(('127.0.0.1', api.port), timeout=0.2).close()

    def test_command_disconnect_does_not_replay(self):
        api, service = self.make()
        entered = threading.Event()
        service.command_block_event = entered
        sock = socket.create_connection(('127.0.0.1', api.port), timeout=2)
        body = b'{}'
        sock.sendall(
            f'POST /v1/commands/play HTTP/1.1\r\nHost: 127.0.0.1:{api.port}\r\n'
            f'Authorization: Bearer {api.token}\r\n'
            f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n'
            f'Connection: close\r\n\r\n'.encode() + body
        )
        self.assertTrue(entered.wait(2.0))
        sock.close()
        service.command_release.set()
        time.sleep(0.2)
        self.assertEqual(len([c for c in service.calls if c[0] == 'play']), 1)

    def test_sse_snapshot_events_and_dropped_resync(self):
        api, service = self.make(event_buffer=2, heartbeat_seconds=2.0)
        conn = HTTPConnection('127.0.0.1', api.port, timeout=3)
        conn.request(
            'GET', '/v1/events',
            headers={
                'Authorization': f'Bearer {api.token}',
                'Origin': f'http://127.0.0.1:{api.port}',
            },
        )
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader('Content-Type').startswith('text/event-stream'))
        fp = response.fp
        initial = read_sse_event(fp)
        self.assertEqual(initial['event'], 'snapshot')
        self.assertIn('status', initial['data'])

        service.subscription._dropped = 1
        service.subscription.push(ServiceEvent(
            sequence=7, kind=EventKind.COMMAND, at=1.0, wall_at=1.0,
            data={'state': 'confirmed'},
        ))
        resync = read_sse_event(fp)
        self.assertEqual(resync['event'], 'resync')
        self.assertGreaterEqual(resync['data']['dropped_events'], 1)
        event = read_sse_event(fp)
        self.assertEqual(event['event'], 'command')
        self.assertEqual(event['id'], 7)
        self.assertEqual(event['data']['state'], 'confirmed')
        conn.close()
        api.stop()
        self.assertTrue(service.subscription._closed)


    def test_sse_client_close_cleans_subscription(self):
        api, service = self.make(heartbeat_seconds=1.0)
        sock = socket.create_connection(('127.0.0.1', api.port), timeout=2)
        sock.sendall(
            f'GET /v1/events HTTP/1.1\r\nHost: 127.0.0.1:{api.port}\r\n'
            f'Authorization: Bearer {api.token}\r\nConnection: keep-alive\r\n\r\n'.encode()
        )
        data = b''
        deadline = time.monotonic() + 2.0
        while b'event: snapshot' not in data and time.monotonic() < deadline:
            data += sock.recv(4096)
        self.assertIn(b'200 OK', data)
        self.assertIn(b'event: snapshot', data)
        sock.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not service.subscription._closed:
            time.sleep(0.05)
        self.assertTrue(service.subscription._closed)


def read_sse_event(fp):
    lines = []
    while True:
        line = fp.readline()
        if not line:
            raise AssertionError('SSE stream closed')
        text = line.decode().rstrip('\r\n')
        if text == '':
            break
        lines.append(text)
    event = {'id': None, 'event': None, 'data': None}
    for line in lines:
        if line.startswith('id: '):
            event['id'] = int(line[4:])
        elif line.startswith('event: '):
            event['event'] = line[7:]
        elif line.startswith('data: '):
            event['data'] = json.loads(line[6:])
    return event


if __name__ == '__main__':
    unittest.main()
