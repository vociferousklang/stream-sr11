"""Offline tests for optional attached playback observation.

No real SR11 is contacted. Simulated sessions cover deterministic event
sequences; one loopback test uses the real LocalSession and supervisor.
"""
import json
import socket
import threading
import time
import unittest
from pathlib import Path

from streamsr11.attached import (
    AttachedObservationError,
    AttachedObservationSession,
)
from streamsr11.connection import ConnectionBusyError, ConnectionSupervisor, local_session_factory
from streamsr11.observation import Freshness
from streamsr11.protocol import Frame, FrameDecoder


PLAYING = {
    'work_mode': 'LOCAL',
    'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track 1'},
    'state': 0,
}
TRACK2 = {
    'work_mode': 'LOCAL',
    'song': {'id': 2, 'pos_id': 2, 'song_name': 'Track 2'},
    'state': 0,
}


def frame(command, payload=b''):
    return {'command': command, 'status': {}, 'progress_ms': None}


def status_event(update):
    return {'command': 'a202', 'status': update, 'observed': {}}


def progress_event(value):
    return {'command': 'a103', 'progress_ms': value, 'observed': {}}


class FakeSession:
    def __init__(self, factory):
        self.factory = factory
        self.identity = 'a599000c0301'
        self.identified = True
        self.write_observer = None

    def __enter__(self):
        self.factory.entered += 1
        self.factory.live.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.factory.exited += 1
        self.factory.live.remove(self)
        return False

    def status(self):
        self.factory.commands.append('0202')
        return dict(self.factory.status)

    def observe_events(self, *, deadline, cancel, on_event, read_slice):
        if self.factory.failure is not None:
            raise self.factory.failure
        events = []
        for event in self.factory.events:
            if cancel():
                return {'events': events, 'cancelled': True}
            on_event(event)
            events.append(event)
            if cancel():
                return {'events': events, 'cancelled': True}
        return {'events': events, 'cancelled': cancel()}


class FakeFactory:
    def __init__(self, status=None, events=None, failure=None):
        self.status = dict(status or PLAYING)
        self.events = list(events or [])
        self.failure = failure
        self.commands = []
        self.entered = 0
        self.exited = 0
        self.live = []

    def __call__(self):
        return FakeSession(self)


class AttachedObservationTests(unittest.TestCase):
    def make(self, status=None, events=None, failure=None):
        factory = FakeFactory(status=status, events=events, failure=failure)
        supervisor = ConnectionSupervisor(
            factory, clock=time.monotonic, max_attempts=1, initial_backoff=0,
        )
        return AttachedObservationSession(supervisor, read_slice=0.05), factory, supervisor

    def test_initial_status_progress_and_track_transition(self):
        events = [
            progress_event(1000),
            status_event({'state': 2}),
            status_event({'state': 1}),
            status_event(TRACK2),
            progress_event(0),
            progress_event(1000),
        ]
        session, factory, supervisor = self.make(events=events)
        report = session.run(duration=1.0)

        self.assertEqual(report.identity, 'a599000c0301')
        self.assertEqual(report.generation, 1)
        self.assertEqual(report.initial_status, PLAYING)
        self.assertEqual(report.status_events, 3)
        self.assertEqual(report.progress_events, 3)
        self.assertEqual(report.track_transitions, 1)
        self.assertFalse(report.connected)
        self.assertFalse(report.unexpected_closure)
        self.assertEqual(report.observation.track_id, 2)
        self.assertEqual(report.observation.pos_id, 2)
        self.assertEqual(report.observation.state, 0)
        self.assertEqual(report.observation.progress_ms, 1000)
        self.assertEqual(report.observation.track_freshness, Freshness.STALE)
        self.assertEqual(report.observation.progress_freshness, Freshness.STALE)
        self.assertEqual(report.sequence.transition_count, 1)
        self.assertEqual(factory.commands, ['0202'])
        self.assertEqual(factory.entered, 1)
        self.assertEqual(factory.exited, 1)
        self.assertEqual(factory.live, [])
        self.assertFalse(supervisor.snapshot().connected)
        # State 2 is retained exactly as observed, not mapped to an interpretation.
        self.assertTrue(any(event['state'] == 2 for event in report.events))

    def test_missing_identity_state_only_and_conflicting_identity(self):
        events = [
            progress_event(1000),
            status_event({'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track 1'}}),
            status_event({'state': 1}),
            status_event({'song': {'id': 1, 'pos_id': 2, 'song_name': 'Track 1'}}),
            progress_event(1500),
            status_event({'state': 2}),
        ]
        session, factory, supervisor = self.make(
            status={'work_mode': 'LOCAL'}, events=events,
        )
        report = session.run(duration=1.0)

        self.assertEqual(report.conflicts, 1)
        self.assertEqual(report.observation.track_id, 1)
        self.assertEqual(report.observation.pos_id, 1)
        self.assertEqual(report.observation.state, 2)
        self.assertEqual(report.observation.progress_ms, 1500)
        self.assertEqual(report.status_events, 4)
        self.assertEqual(report.progress_events, 2)
        self.assertIsNotNone(report.observation.conflict_reason)
        self.assertEqual(factory.commands, ['0202'])

    def test_first_progress_is_provisional_until_track_identity_arrives(self):
        events = [
            progress_event(1000),
            status_event({'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track 1'}}),
        ]
        session, factory, supervisor = self.make(
            status={'work_mode': 'LOCAL'}, events=events,
        )
        report = session.run(duration=1.0)
        first = report.events[0]
        self.assertTrue(first['progress_provisional'])
        self.assertIsNone(first['track_id'])
        self.assertEqual(report.observation.track_id, 1)

    def test_stale_progress_from_other_generation_is_counted_not_applied(self):
        session, factory, supervisor = self.make(events=[progress_event(1000)])
        session.start()
        try:
            # Simulate evidence from an older/other observation generation.
            session.observation.mark_connected(99)
            session._observe_loop(1.0, None, None)
        finally:
            session.close()
        report = session._report()
        self.assertGreaterEqual(report.stale_progress_frames, 1)
        self.assertIsNone(report.observation.progress_ms)

    def test_public_observe_rejects_callable_cancel(self):
        session, factory, supervisor = self.make(events=[])
        session.start()
        try:
            with self.assertRaises(ValueError):
                session.observe(duration=0.1, cancel=lambda: False)
        finally:
            session.close()

    def test_public_observe_accepts_event_and_returns_report(self):
        session, factory, supervisor = self.make(events=[progress_event(1000)])
        cancel = threading.Event()
        session.start()
        try:
            report = session.observe(duration=0.2, cancel=cancel)
            self.assertEqual(report.progress_events, 1)
            self.assertTrue(report.connected)
        finally:
            session.close()

    def test_unexpected_closure_marks_stale_and_releases(self):
        session, factory, supervisor = self.make(
            failure=ConnectionError('peer closed'),
        )
        report = session.run(duration=1.0)

        self.assertTrue(report.unexpected_closure)
        self.assertIn('peer closed', report.error)
        self.assertFalse(report.connected)
        self.assertFalse(report.cancelled)
        self.assertEqual(factory.commands, ['0202'])
        self.assertEqual(factory.entered, 1)
        self.assertEqual(factory.exited, 1)
        self.assertEqual(factory.live, [])
        self.assertFalse(supervisor.snapshot().connected)

    def test_observer_cancellation_is_clean_and_bounded(self):
        cancel = threading.Event()
        events = [progress_event(1000), progress_event(2000)]
        session, factory, supervisor = self.make(events=events)

        def on_event(event):
            cancel.set()

        report = session.run(duration=5.0, cancel=cancel, on_event=on_event)
        self.assertTrue(report.cancelled)
        self.assertFalse(report.unexpected_closure)
        self.assertFalse(report.connected)
        self.assertEqual(len(report.events), 1)
        self.assertEqual(factory.commands, ['0202'])
        self.assertEqual(factory.entered, 1)
        self.assertEqual(factory.exited, 1)
        self.assertFalse(supervisor.snapshot().connected)

    def test_single_connection_ownership_and_one_shot_recovery(self):
        session, factory, supervisor = self.make(events=[])
        session.start()
        try:
            with self.assertRaises(ConnectionBusyError):
                supervisor.connect()
            with self.assertRaises(ConnectionBusyError):
                supervisor.release()
            with self.assertRaises(ConnectionBusyError):
                AttachedObservationSession(supervisor).start()
        finally:
            session.close()

        state = supervisor.connect()
        self.assertTrue(state.connected)
        supervisor.release()
        self.assertFalse(supervisor.snapshot().connected)
        self.assertEqual(factory.entered, 2)
        self.assertEqual(factory.exited, 2)

    def test_session_is_not_reusable(self):
        session, factory, supervisor = self.make(events=[])
        session.run(duration=0.1)
        with self.assertRaises(AttachedObservationError):
            session.start()


class Loopback:
    def __init__(self, handler):
        self.handler = handler
        self.commands = []
        self.errors = []
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(2)
        self.server.settimeout(3)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve)

    def _serve(self):
        try:
            conn, _ = self.server.accept()
            with conn:
                conn.settimeout(3)
                self.handler(conn, self.commands)
            self.server.settimeout(0.3)
            try:
                extra, _ = self.server.accept()
            except socket.timeout:
                return
            extra.close()
            self.errors.append(AssertionError('unexpected second connection'))
        except BaseException as exc:
            self.errors.append(exc)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.thread.join(5)
        self.server.close()
        if self.thread.is_alive():
            raise AssertionError('loopback did not finish')
        if self.errors:
            raise self.errors[0]


def next_frame(conn, decoder, pending):
    while not pending:
        data = conn.recv(4096)
        if not data:
            return None
        pending.extend(decoder.feed(data))
    return pending.pop(0)


def send_frame(conn, command, payload=b''):
    conn.sendall(Frame(command, payload).encode())


class AttachedLoopbackTests(unittest.TestCase):
    def test_real_local_session_passive_observation_and_clean_shutdown(self):
        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []
            frame = next_frame(conn, decoder, pending)
            assert frame is not None and frame.command == '0599'
            commands.append(frame.command)
            send_frame(conn, 'a599', b'0301')
            frame = next_frame(conn, decoder, pending)
            assert frame is not None and frame.command == '0202'
            commands.append(frame.command)
            send_frame(conn, 'a202', json.dumps(PLAYING).encode())
            send_frame(conn, 'a103', b'000003e8')       # 1000 ms
            send_frame(conn, 'a202', b'{"state":1}')
            send_frame(conn, 'a202', json.dumps(TRACK2).encode())
            send_frame(conn, 'a103', b'00000000')       # reset
            send_frame(conn, 'a103', b'000003e8')       # advance
            while conn.recv(4096):
                pass

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=2, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            session = AttachedObservationSession(supervisor, read_slice=0.05)
            cancel = threading.Event()
            seen = []

            def on_event(event):
                seen.append(event)
                if len(seen) >= 5:
                    cancel.set()

            report = session.run(duration=2.0, cancel=cancel, on_event=on_event)

        self.assertTrue(report.cancelled)
        self.assertFalse(report.unexpected_closure)
        self.assertFalse(report.connected)
        self.assertEqual(report.identity, 'a599000c0301')
        self.assertEqual(report.status_events, 2)
        self.assertEqual(report.progress_events, 3)
        self.assertEqual(report.track_transitions, 1)
        self.assertEqual(report.observation.track_id, 2)
        self.assertEqual(report.observation.state, 0)
        self.assertEqual(report.observation.progress_ms, 1000)
        self.assertEqual(report.observation.track_freshness, Freshness.STALE)
        self.assertEqual(loopback.commands, ['0599', '0202'])
        self.assertFalse(supervisor.snapshot().connected)

    def test_graceful_release_waits_for_remote_eof(self):
        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []
            frame = next_frame(conn, decoder, pending)
            assert frame is not None and frame.command == '0599'
            commands.append(frame.command)
            send_frame(conn, 'a599', b'0301')
            frame = next_frame(conn, decoder, pending)
            assert frame is not None and frame.command == '0202'
            commands.append(frame.command)
            send_frame(conn, 'a202', json.dumps(PLAYING).encode())
            send_frame(conn, 'a103', b'000003e8')
            # Return only after the client half-closes; the context manager
            # then closes the server side and sends its FIN.
            while conn.recv(4096):
                pass

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=2, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            session = AttachedObservationSession(
                supervisor, read_slice=0.05,
                graceful_close=True, grace_timeout=2.0,
            )
            cancel = threading.Event()

            def on_event(event):
                cancel.set()

            report = session.run(duration=5.0, cancel=cancel, on_event=on_event)

        self.assertTrue(report.cancelled)
        self.assertFalse(report.connected)
        self.assertTrue(report.graceful_close)
        self.assertTrue(report.release_supported)
        self.assertTrue(report.remote_eof)
        self.assertFalse(report.release_timed_out)
        self.assertIsNone(report.release_error)
        self.assertIsNotNone(report.release_seconds)
        self.assertEqual(loopback.commands, ['0599', '0202'])
        self.assertFalse(supervisor.snapshot().connected)


if __name__ == '__main__':
    unittest.main()
