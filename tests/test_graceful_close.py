"""Offline tests for bounded graceful TCP close and release reporting.

These tests use loopback sockets only. They never contact the SR11.
"""
import socket
import threading
import time
import unittest

from streamsr11.connection import ConnectionSupervisor
from streamsr11.local import LocalSession

IDENTITY = 'a599000c0301'


def loopback_pair():
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    client = socket.socket()
    client.connect(server.getsockname())
    conn, _ = server.accept()
    session = LocalSession(
        '127.0.0.1', timeout=2.0, port=server.getsockname()[1],
    )
    session.sock = client
    session.identified = True
    session.identity = IDENTITY
    return session, conn, server


class GracefulCloseTests(unittest.TestCase):
    def test_delayed_remote_closure_is_observed(self):
        session, conn, server = loopback_pair()
        server_done = threading.Event()

        def close_later():
            try:
                time.sleep(0.25)
                conn.shutdown(socket.SHUT_WR)
                time.sleep(0.05)
            finally:
                conn.close()
                server.close()
                server_done.set()

        thread = threading.Thread(target=close_later)
        thread.start()
        try:
            result = session.close_gracefully(timeout=1.0)
        finally:
            thread.join(2)
        self.assertTrue(server_done.is_set())
        self.assertTrue(result['remote_eof'])
        self.assertFalse(result['timed_out'])
        self.assertGreaterEqual(result['waited_seconds'], 0.2)
        self.assertIsNone(result['error'])
        self.assertIsNone(session.sock)
        self.assertFalse(session.identified)

    def test_shutdown_timeout_is_bounded_and_reported(self):
        session, conn, server = loopback_pair()
        try:
            started = time.monotonic()
            result = session.close_gracefully(timeout=0.12)
            elapsed = time.monotonic() - started
        finally:
            conn.close()
            server.close()
        self.assertFalse(result['remote_eof'])
        self.assertTrue(result['timed_out'])
        self.assertGreaterEqual(elapsed, 0.1)
        self.assertLess(elapsed, 1.0)
        self.assertIsNone(session.sock)

    def test_close_remains_immediate_and_does_not_wait(self):
        session, conn, server = loopback_pair()
        try:
            started = time.monotonic()
            session.close()
            elapsed = time.monotonic() - started
        finally:
            conn.close()
            server.close()
        self.assertLess(elapsed, 0.1)
        self.assertIsNone(session.sock)

    def test_already_closed_session_reports_no_remote_eof(self):
        session = LocalSession('127.0.0.1', timeout=1.0)
        result = session.close_gracefully(timeout=0.1)
        self.assertFalse(result['remote_eof'])
        self.assertFalse(result['timed_out'])
        self.assertEqual(result['waited_seconds'], 0.0)


class FakeGracefulContext:
    identity = IDENTITY
    identified = True

    def __init__(self, factory):
        self.factory = factory

    def __enter__(self):
        self.factory.entered += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self.factory.exited += 1
        return False

    def close_gracefully(self, timeout):
        self.factory.graceful_calls.append(timeout)
        return {
            'graceful': True,
            'remote_eof': True,
            'timed_out': False,
            'waited_seconds': 0.03,
            'bytes_read': 0,
            'frames_observed': 0,
            'error': None,
        }


class FakePlainContext:
    identity = IDENTITY
    identified = True

    def __init__(self, factory):
        self.factory = factory

    def __enter__(self):
        self.factory.entered += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self.factory.exited += 1
        return False


class ContextFactory:
    def __init__(self, context):
        self.context = context
        self.entered = 0
        self.exited = 0
        self.graceful_calls = []

    def __call__(self):
        return self.context(self)


class SupervisorReleaseTests(unittest.TestCase):
    def test_default_release_keeps_immediate_close_behaviour(self):
        factory = ContextFactory(FakeGracefulContext)
        supervisor = ConnectionSupervisor(
            factory, max_attempts=1, initial_backoff=0,
        )
        supervisor.connect()
        state = supervisor.release()
        self.assertFalse(state.connected)
        self.assertEqual(factory.exited, 1)
        self.assertEqual(factory.graceful_calls, [])
        released = supervisor.last_release
        self.assertFalse(released['graceful'])
        self.assertIsNone(released['remote_eof'])

    def test_graceful_release_observes_and_reports_remote_eof(self):
        factory = ContextFactory(FakeGracefulContext)
        supervisor = ConnectionSupervisor(
            factory, max_attempts=1, initial_backoff=0,
        )
        supervisor.connect()
        state = supervisor.release(graceful=True, grace_timeout=0.3)
        self.assertFalse(state.connected)
        self.assertEqual(factory.graceful_calls, [0.3])
        self.assertEqual(factory.exited, 1)
        released = supervisor.last_release
        self.assertTrue(released['graceful'])
        self.assertTrue(released['supported'])
        self.assertTrue(released['remote_eof'])
        self.assertFalse(released['timed_out'])

    def test_unsupported_graceful_session_is_reported_not_hidden(self):
        factory = ContextFactory(FakePlainContext)
        supervisor = ConnectionSupervisor(
            factory, max_attempts=1, initial_backoff=0,
        )
        supervisor.connect()
        state = supervisor.release(graceful=True, grace_timeout=0.1)
        self.assertFalse(state.connected)
        self.assertEqual(factory.exited, 1)
        released = supervisor.last_release
        self.assertTrue(released['graceful'])
        self.assertFalse(released['supported'])
        self.assertIn('does not support graceful close', released['error'])


if __name__ == '__main__':
    unittest.main()
