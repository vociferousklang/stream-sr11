"""Exercise the production supervisor with offline fixtures and injected failures."""
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch

from streamsr11.connection import ConnectionCancelled, ConnectionSupervisor
from streamsr11.lifecycle import CloseReason
from streamsr11.live_controller import LivePlaybackController
from streamsr11.shared_session import _BorrowedSessionLease
from tests import test_attached
from tests.test_connection_supervisor import FakeFactory, FakeSession


class SessionTests(unittest.TestCase):
    def test_cancel_while_identity_is_in_flight(self):
        factory = FakeFactory()
        entered, resume = threading.Event(), threading.Event()

        class LateIdentity(FakeSession):
            def __enter__(self):
                entered.set()
                if not resume.wait(3):
                    raise TimeoutError
                return super().__enter__()

        sup = ConnectionSupervisor(lambda: LateIdentity(factory, 1))
        self.addCleanup(sup.release)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(sup.connect)
            try:
                self.assertTrue(entered.wait(2))
                sup.cancel()
            finally:
                resume.set()
            with self.assertRaises(ConnectionCancelled):
                result.result(timeout=3)
        self.assertEqual((sup.state.generation, sup.state.close_reason), (0, CloseReason.CANCELLED))
        self.assertEqual((factory.exit_calls, factory.live), (1, []))
        sup.reset_cancellation()
        self.assertEqual(sup.connect().generation, 1)

    def test_lost_session_requires_release_and_explicit_reconnect(self):
        factory = FakeFactory()
        sup = ConnectionSupervisor(factory)
        self.addCleanup(sup.release)
        old = sup.connect()
        lease = _BorrowedSessionLease(sup, sup.session, old)
        sup.mark_lost(CloseReason.PEER_FIN, generation=old.generation)
        self.assertFalse(sup.connect().connected)
        self.assertEqual(factory.calls, 1)
        sup.release()
        new = sup.connect()
        self.assertEqual(new.generation, 2)
        with self.assertRaises(ConnectionError):
            lease.connect()
        lease.note_activity(now=9999)
        sup.mark_lost(CloseReason.PEER_RST, generation=old.generation)
        self.assertEqual(sup.snapshot(), new)
        self.assertEqual((factory.calls, len(factory.live)), (2, 1))

    def test_late_frame_from_previous_reader_is_ignored(self):
        session, factory, sup = test_attached.AttachedObservationTests().make()
        session.start()
        session.close()
        sup.connect()
        self.addCleanup(sup.release)
        before = sup.snapshot()
        session.route_frame('a103', progress_ms=123)
        self.assertEqual(session.report().progress_events, 0)
        self.assertEqual(sup.snapshot(), before)
        self.assertEqual(len(factory.live), 1)

    def test_delayed_close_preserves_newer_observations(self):
        session, _, sup = test_attached.AttachedObservationTests().make(failure=ConnectionError())
        session.start()
        self.addCleanup(session.close)
        session.observation.mark_connected(2)
        session.sequence.mark_connected(2)
        session.observe(duration=0.1)
        self.assertFalse(sup.state.connected)
        session.close()
        self.assertTrue(session.snapshot().connected)
        self.assertTrue(session.sequence.snapshot().connected)

    def test_settle_waits_out_the_remaining_delay(self):
        with patch("streamsr11.live_controller.time.monotonic", return_value=20.5), \
                patch("streamsr11.live_controller.time.sleep") as wait:
            LivePlaybackController._settle(20)
            wait.assert_called_once_with(1.5)
