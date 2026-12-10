import socket
import threading
import unittest

from streamsr11.connection import (
    ConnectionCancelled,
    ConnectionSupervisor,
    classify_connection_error,
    local_session_factory,
)
from streamsr11.lifecycle import CloseReason, ConnectionPhase, StorageReadinessModel
from streamsr11.protocol import Frame, FrameDecoder, ProtocolError


IDENTITY = 'a599000c0301'
USB = ({'fileName': 'udisk1', 'filePath': '/tmp/udisk1', 'isDir': True},)


class FakeClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeSession:
    def __init__(self, factory, number, *, fail_enter=False, identity=IDENTITY,
                 identified=True, exc_factory=ConnectionRefusedError):
        self.factory = factory
        self.number = number
        self.fail_enter = fail_enter
        self.identity = identity
        self.identified = identified
        self.exc_factory = exc_factory

    def __enter__(self):
        self.factory.enter_calls += 1
        if self.fail_enter:
            raise self.exc_factory('simulated enter failure')
        self.factory.live.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.factory.exit_calls += 1
        self.factory.live.remove(self)
        return False


class FakeFactory:
    def __init__(self, *, fail_calls=(), enter_fail_calls=(), exc_factory=ConnectionRefusedError,
                 identity=IDENTITY, identified=True):
        self.fail_calls = set(fail_calls)
        self.enter_fail_calls = set(enter_fail_calls)
        self.exc_factory = exc_factory
        self.identity = identity
        self.identified = identified
        self.calls = 0
        self.enter_calls = 0
        self.exit_calls = 0
        self.live = []

    def __call__(self):
        self.calls += 1
        if self.calls in self.fail_calls:
            raise self.exc_factory('simulated factory failure')
        return FakeSession(
            self, self.calls, fail_enter=self.calls in self.enter_fail_calls,
            identity=self.identity, identified=self.identified,
            exc_factory=self.exc_factory,
        )


class BlockingSession:
    def __init__(self, entered, release):
        self.entered = entered
        self.release = release
        self.identified = True
        self.identity = IDENTITY

    def __enter__(self):
        self.entered.set()
        self.release.wait(3)
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ConnectionSupervisorTests(unittest.TestCase):
    def test_single_owner_connect_and_clean_release(self):
        clock = FakeClock()
        factory = FakeFactory()
        supervisor = ConnectionSupervisor(
            factory, endpoint='sr11', clock=clock, initial_backoff=0,
        )
        state = supervisor.connect()
        self.assertEqual(state.phase, ConnectionPhase.IDENTIFIED)
        self.assertEqual(state.generation, 1)
        self.assertEqual(state.attempt, 1)
        self.assertEqual(state.identity, IDENTITY)
        self.assertEqual(factory.calls, 1)

        same = supervisor.connect()
        self.assertEqual(same, state)
        self.assertEqual(factory.calls, 1)
        supervisor.note_activity(now=5.0)
        self.assertEqual(supervisor.snapshot().last_activity_at, 5.0)

        released = supervisor.release()
        self.assertEqual(released.phase, ConnectionPhase.DISCONNECTED)
        self.assertEqual(released.close_reason, CloseReason.CLIENT_REQUEST)
        self.assertEqual(factory.exit_calls, 1)
        self.assertEqual(factory.live, [])
        self.assertFalse(released.connected)

        second = supervisor.connect()
        self.assertEqual(second.generation, 2)
        self.assertEqual(factory.calls, 2)

    def test_bounded_attempts_and_refusal_classification(self):
        factory = FakeFactory(fail_calls={1, 2, 3}, exc_factory=ConnectionRefusedError)
        supervisor = ConnectionSupervisor(
            factory, clock=FakeClock(), max_attempts=3, initial_backoff=0,
        )
        with self.assertRaises(ConnectionRefusedError):
            supervisor.connect()
        state = supervisor.snapshot()
        self.assertEqual(factory.calls, 3)
        self.assertEqual(state.phase, ConnectionPhase.FAILED)
        self.assertEqual(state.attempt, 3)
        self.assertEqual(state.close_reason, CloseReason.REFUSED)
        self.assertEqual(state.generation, 0)

    def test_retry_then_success_and_backoff_clock(self):
        clock = FakeClock()
        waits = []
        factory = FakeFactory(fail_calls={1}, exc_factory=ConnectionRefusedError)

        def waiter(seconds):
            waits.append(seconds)
            clock.advance(seconds)

        supervisor = ConnectionSupervisor(
            factory, clock=clock, max_attempts=3, initial_backoff=2.0,
            backoff_multiplier=2.0, waiter=waiter,
        )
        state = supervisor.connect()
        self.assertEqual(factory.calls, 2)
        self.assertEqual(state.phase, ConnectionPhase.IDENTIFIED)
        self.assertEqual(state.generation, 1)
        self.assertEqual(state.attempt, 2)
        self.assertEqual(waits, [2.0])

    def test_cancel_before_connect_prevents_factory_call(self):
        factory = FakeFactory()
        supervisor = ConnectionSupervisor(factory, initial_backoff=0)
        supervisor.cancel()
        with self.assertRaises(ConnectionCancelled):
            supervisor.connect()
        self.assertEqual(factory.calls, 0)
        supervisor.reset_cancellation()
        self.assertEqual(supervisor.connect().generation, 1)

    def test_cancel_during_backoff_is_bounded_and_recorded(self):
        factory = FakeFactory(fail_calls={1}, exc_factory=ConnectionRefusedError)
        supervisor = None

        def waiter(seconds):
            supervisor.cancel()

        supervisor = ConnectionSupervisor(
            factory, clock=FakeClock(), max_attempts=3, initial_backoff=2.0,
            waiter=waiter,
        )
        with self.assertRaises(ConnectionCancelled):
            supervisor.connect()
        state = supervisor.snapshot()
        self.assertEqual(factory.calls, 1)
        self.assertEqual(state.phase, ConnectionPhase.DISCONNECTED)
        self.assertEqual(state.close_reason, CloseReason.CANCELLED)

    def test_timeout_is_retried_within_bound(self):
        factory = FakeFactory(fail_calls={1}, exc_factory=TimeoutError)
        supervisor = ConnectionSupervisor(
            factory, clock=FakeClock(), max_attempts=2, initial_backoff=0,
        )
        state = supervisor.connect()
        self.assertEqual(factory.calls, 2)
        self.assertEqual(state.phase, ConnectionPhase.IDENTIFIED)
        self.assertEqual(state.attempt, 2)

    def test_protocol_error_is_not_retried(self):
        factory = FakeFactory(
            enter_fail_calls={1}, exc_factory=ProtocolError,
        )
        supervisor = ConnectionSupervisor(
            factory, clock=FakeClock(), max_attempts=4, initial_backoff=0,
        )
        with self.assertRaises(ProtocolError):
            supervisor.connect()
        self.assertEqual(factory.calls, 1)
        self.assertEqual(supervisor.snapshot().close_reason, CloseReason.PROTOCOL_ERROR)

    def test_wrong_identity_is_rejected(self):
        factory = FakeFactory(identity='a599000c9999')
        supervisor = ConnectionSupervisor(factory, clock=FakeClock(), initial_backoff=0)
        with self.assertRaises(ProtocolError):
            supervisor.connect()
        self.assertEqual(factory.calls, 1)
        self.assertEqual(factory.exit_calls, 1)
        self.assertEqual(supervisor.snapshot().close_reason, CloseReason.PROTOCOL_ERROR)

    def test_missing_identity_is_rejected_and_session_is_closed(self):
        factory = FakeFactory(identity=None)
        supervisor = ConnectionSupervisor(factory, clock=FakeClock(), initial_backoff=0)
        with self.assertRaises(ProtocolError):
            supervisor.connect()
        self.assertEqual(factory.calls, 1)
        self.assertEqual(factory.exit_calls, 1)
        self.assertEqual(supervisor.snapshot().close_reason, CloseReason.PROTOCOL_ERROR)

    def test_reconnect_generation_does_not_change_storage_epoch(self):
        storage = StorageReadinessModel()
        storage.observe_root(USB)
        supervisor = ConnectionSupervisor(FakeFactory(), initial_backoff=0)
        first = supervisor.connect()
        self.assertEqual(first.generation, 1)
        supervisor.release()
        second = supervisor.connect()
        self.assertEqual(second.generation, 2)
        self.assertEqual(storage.snapshot().epoch, 0)
        self.assertEqual(storage.snapshot().phase.value, 'ready')

    def test_note_activity_updates_connected_timestamp(self):
        clock = FakeClock()
        supervisor = ConnectionSupervisor(FakeFactory(), clock=clock, initial_backoff=0)
        supervisor.connect()
        clock.advance(5)
        supervisor.note_activity()
        self.assertEqual(supervisor.snapshot().last_activity_at, 5.0)
        supervisor.release()

    def test_generation_is_not_current_after_release(self):
        supervisor = ConnectionSupervisor(FakeFactory(), initial_backoff=0)
        state = supervisor.connect()
        self.assertTrue(supervisor.is_current_generation(state.generation))
        supervisor.release()
        self.assertFalse(supervisor.is_current_generation(state.generation))

    def test_concurrent_connect_attempts_share_one_session(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def factory():
            calls.append(1)
            return BlockingSession(entered, release)

        supervisor = ConnectionSupervisor(factory, initial_backoff=0)
        results = []
        errors = []

        def run():
            try:
                results.append(supervisor.connect())
            except BaseException as exc:  # test thread capture
                errors.append(exc)

        first = threading.Thread(target=run)
        second = threading.Thread(target=run)
        first.start()
        self.assertTrue(entered.wait(2))
        second.start()
        release.set()
        first.join(3)
        second.join(3)
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].generation, 1)
        self.assertEqual(results[1].generation, 1)

    def test_local_session_factory_integration(self):
        errors = []
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            server.settimeout(3)

            def serve():
                try:
                    with server.accept()[0] as conn:
                        conn.settimeout(3)
                        decoder = FrameDecoder()
                        frames = []
                        while not frames:
                            data = conn.recv(4096)
                            if not data:
                                raise AssertionError('early identity EOF')
                            frames.extend(decoder.feed(data))
                        self.assertEqual(frames[0], Frame('0599', b'0000'))
                        conn.sendall(Frame('a599', b'0301').encode())
                        while conn.recv(4096):
                            pass
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                supervisor = ConnectionSupervisor(
                    local_session_factory(
                        '127.0.0.1', timeout=2,
                        port=server.getsockname()[1],
                    ),
                    initial_backoff=0, max_attempts=1,
                )
                state = supervisor.connect()
                self.assertEqual(state.identity, IDENTITY)
                self.assertEqual(supervisor.session.identity, IDENTITY)
                supervisor.release()
            finally:
                thread.join(4)
                self.assertFalse(thread.is_alive())
                if errors:
                    raise errors[0]

    def test_classification(self):
        self.assertEqual(classify_connection_error(ConnectionRefusedError()),
                         CloseReason.REFUSED)
        self.assertEqual(classify_connection_error(TimeoutError()),
                         CloseReason.CONNECT_TIMEOUT)
        self.assertEqual(classify_connection_error(ConnectionResetError()),
                         CloseReason.PEER_RST)
        self.assertEqual(classify_connection_error(ConnectionError()),
                         CloseReason.EOF)
        self.assertEqual(classify_connection_error(ProtocolError()),
                         CloseReason.PROTOCOL_ERROR)
        self.assertEqual(classify_connection_error(OSError()),
                         CloseReason.TRANSPORT_ERROR)
        self.assertEqual(classify_connection_error(RuntimeError()),
                         CloseReason.UNKNOWN)


if __name__ == '__main__':
    unittest.main()
