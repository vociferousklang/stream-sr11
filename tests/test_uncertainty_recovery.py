"""Offline regression tests for explicit recovery after an uncertain write.

An uncertain playback outcome blocked every later write
with no recovery path short of editing or restoring the journal.  These tests
cover the explicit, local-only operator reconciliation path: it never contacts
the device, requires a named blocking intent, a decision and a note, commits
through the durable journal, and only then resumes passive observation.
"""
import json
import socket
import tempfile
import time
import unittest
from unittest import mock

from tests.test_attached import Loopback, PLAYING, send_frame
from tests.support import initialize_journal
from tests import test_http_api
from tests.test_service import FakeShared, make_service
from streamsr11.connection import local_session_factory
from streamsr11.coordinator import CommandOutcome, CommandState
from streamsr11.live_controller import LivePlaybackController
from streamsr11.http_api import HTTPAPIConfig, LocalHTTPAPI
from streamsr11.persistence import DurableUncertaintyStore, StoreDurabilityError
from streamsr11.protocol import FrameDecoder
from streamsr11.service import (
    DeviceConfig,
    EventKind,
    ServiceBusy,
    ServiceConfig,
    ServiceJournalBusy,
    ServiceNotRunning,
    ServiceReconciliationRefused,
    ServiceUncertaintyBlocked,
    StreamSR11Service,
)
from streamsr11.uncertainty import (
    CommandKind,
    IntentState,
    ReconciliationDecision,
    TransmissionRecord,
)


def write_uncertain_intent(journal, *, intent_id='intent-u', request_id='req-u',
                           uncertain=True):
    store = DurableUncertaintyStore(journal, scope='test')
    store.open()
    try:
        store.record_before_transmission(TransmissionRecord(
            intent_id=intent_id,
            kind=CommandKind.PLAYBACK_WRITE,
            description='toggle',
            generation=1,
            recorded_wall=1000.0,
            request_id=request_id,
        ))
        if uncertain:
            ledger = store.load_ledger()
            intent = ledger.mark_uncertain(intent_id, 'confirmation timed out')
            store.record_outcome(intent)
    finally:
        store.close()


def write_pending_commit(journal, *, intent_id='intent-p', request_id='req-p'):
    """A confirmed outcome whose durable commit was interrupted mid-way."""
    store = DurableUncertaintyStore(journal, scope='test')
    store.open()
    try:
        store.record_before_transmission(TransmissionRecord(
            intent_id=intent_id,
            kind=CommandKind.PLAYBACK_WRITE,
            description='toggle',
            generation=1,
            recorded_wall=1000.0,
            request_id=request_id,
        ))
        ledger = store.load_ledger()
        confirmed = ledger.mark_confirmed(intent_id)
        try:
            with mock.patch.object(
                DurableUncertaintyStore, '_fsync_directory',
                side_effect=OSError('simulated directory sync failure'),
            ):
                store.record_outcome(confirmed)
        except StoreDurabilityError:
            pass
        else:
            raise AssertionError('expected a pending durable commit')
    finally:
        store.close()


def read_intent(journal, intent_id):
    store = DurableUncertaintyStore(journal, scope='test')
    store.open()
    try:
        ledger = store.load_ledger()
        return ledger.get_intent(intent_id), ledger.has_blocking_uncertainty(), (
            store.has_pending_commit
        )
    finally:
        store.close()


class ServiceReconciliationTests(unittest.TestCase):
    def test_reconcile_clears_block_commits_durably_and_resyncs(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            # An uncertain command leaves the observation suspended.
            shared.suspend_observation()
            write_uncertain_intent(journal)
            self.assertTrue(service.status().blocking_uncertainty)
            self.assertEqual(
                [b.intent_id for b in service.uncertainty().blocking],
                ['intent-u'],
            )
            subscription = service.subscribe()
            self.addCleanup(subscription.close)

            result = service.reconcile_uncertainty(
                'intent-u', 'no_effect_observed',
                note='  SR11 still paused on the same track  ',
            )

            self.assertEqual(result.decision,
                             ReconciliationDecision.NO_EFFECT_OBSERVED)
            self.assertEqual(result.request_id, 'req-u')
            self.assertEqual(result.note, 'SR11 still paused on the same track')
            self.assertFalse(result.blocking_uncertainty)
            self.assertTrue(result.observation_restored)
            self.assertIsNone(result.restore_error)
            # No write was attempted on this service's connection.
            self.assertFalse(result.reconnect_required)
            # Local only: no device command was issued.
            self.assertEqual(shared.commands, [])
            self.assertEqual(shared.resume_calls, 1)
            self.assertFalse(service.status().observation_suspended)

            intent, blocking, pending = read_intent(journal, 'intent-u')
            self.assertEqual(intent.state, IntentState.RECONCILED)
            self.assertIs(intent.durable, True)
            self.assertEqual(intent.reconciliation,
                             ReconciliationDecision.NO_EFFECT_OBSERVED)
            self.assertEqual(intent.reconciliation_note,
                             'SR11 still paused on the same track')
            self.assertEqual(intent.failure_reason, 'confirmation timed out')
            self.assertFalse(blocking)
            self.assertFalse(pending)
            self.assertFalse(service.status().blocking_uncertainty)
            self.assertEqual(service.uncertainty().blocking, ())
            self.assertEqual(result.journal_revision,
                             service.uncertainty().revision)

            kinds = []
            while True:
                try:
                    event = subscription.next(timeout=0.2)
                except Exception:
                    break
                kinds.append((event.kind, dict(event.data)))
            uncertainty_events = [d for k, d in kinds
                                  if k == EventKind.UNCERTAINTY]
            self.assertEqual(len(uncertainty_events), 1)
            self.assertEqual(uncertainty_events[0]['state'], 'reconciled')
            self.assertEqual(uncertainty_events[0]['decision'],
                             'no_effect_observed')

    def test_transmission_possible_intent_is_reconcilable(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, journal = make_service(directory)
            write_uncertain_intent(journal, uncertain=False)
            result = service.reconcile_uncertainty(
                'intent-u', ReconciliationDecision.EFFECT_OBSERVED,
                note='device paused',
            )
            self.assertFalse(result.blocking_uncertainty)
            # Stopped service: nothing to resync, and nothing attempted.
            self.assertFalse(result.observation_restored)
            intent, blocking, _ = read_intent(journal, 'intent-u')
            self.assertEqual(intent.state, IntentState.RECONCILED)
            self.assertFalse(blocking)

    def test_invalid_requests_are_rejected_without_journal_change(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            write_uncertain_intent(journal)
            before = journal.read_bytes()
            for args, kwargs in (
                (('', 'abandoned'), {'note': 'n'}),
                (('intent-u', 'maybe'), {'note': 'n'}),
                (('intent-u', 'abandoned'), {'note': '   '}),
                (('intent-u', 'abandoned'), {'note': 'x' * 501}),
            ):
                with self.assertRaises(ValueError):
                    service.reconcile_uncertainty(*args, **kwargs)
            with self.assertRaises(ServiceReconciliationRefused):
                service.reconcile_uncertainty(
                    'unknown', 'abandoned', note='n',
                )
            self.assertEqual(journal.read_bytes(), before)

            service.reconcile_uncertainty('intent-u', 'abandoned', note='n')
            after = journal.read_bytes()
            # A second reconciliation of a resolved intent is refused.
            with self.assertRaises(ServiceReconciliationRefused):
                service.reconcile_uncertainty('intent-u', 'abandoned',
                                              note='again')
            self.assertEqual(journal.read_bytes(), after)
            self.assertEqual(shared.commands, [])

    def test_confirmed_intent_cannot_be_reconciled(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, journal = make_service(directory)
            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                store.record_before_transmission(TransmissionRecord(
                    intent_id='ok', kind=CommandKind.PLAYBACK_WRITE,
                    description='toggle', generation=1,
                    recorded_wall=1.0, request_id='ok-1',
                ))
                ledger = store.load_ledger()
                ledger.mark_confirmed('ok')
                store.record_outcome(ledger.mark_durable('ok'))
            finally:
                store.close()
            with self.assertRaises(ServiceReconciliationRefused):
                service.reconcile_uncertainty('ok', 'abandoned', note='n')

    def test_pending_commit_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, journal = make_service(directory)
            write_uncertain_intent(journal)
            document = json.loads(journal.read_text())
            document['pending_commit'] = {
                'intent_id': 'intent-u', 'target_state': 'reconciled',
                'started_wall': 1.0,
            }
            # Make the row consistent with a staged reconciled commit.
            for row in document['ledger']['intents']:
                if row['intent_id'] == 'intent-u':
                    row.update(state='reconciled', durable=True,
                               reconciliation='abandoned',
                               reconciliation_note='staged')
            journal.write_text(json.dumps(document))
            with self.assertRaises(ServiceReconciliationRefused):
                service.reconcile_uncertainty('intent-u', 'abandoned',
                                              note='n')

    def test_busy_service_and_locked_journal_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, journal = make_service(directory)
            write_uncertain_intent(journal)
            service._operation_lock.acquire()
            try:
                with self.assertRaises(ServiceBusy):
                    service.reconcile_uncertainty('intent-u', 'abandoned',
                                                  note='n')
            finally:
                service._operation_lock.release()
            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                with self.assertRaises(ServiceJournalBusy):
                    service.reconcile_uncertainty('intent-u', 'abandoned',
                                                  note='n')
            finally:
                store.close()
            _, blocking, _ = read_intent(journal, 'intent-u')
            self.assertTrue(blocking)

    def test_no_resync_while_another_intent_still_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            shared.suspend_observation()
            write_uncertain_intent(journal)
            # Inject a second blocking row directly; the store itself refuses
            # to stage a second unresolved write, but a damaged or legacy
            # journal could contain one and must not be cleared by guess.
            document = json.loads(journal.read_text())
            rows = document['ledger']['intents']
            second = dict(rows[0], intent_id='intent-v', request_id='req-v')
            rows.append(second)
            journal.write_text(json.dumps(document))
            result = service.reconcile_uncertainty('intent-u', 'abandoned',
                                                   note='n')
            self.assertTrue(result.blocking_uncertainty)
            self.assertFalse(result.observation_restored)
            self.assertEqual(shared.resume_calls, 0)
            self.assertEqual(
                [b.intent_id for b in service.uncertainty().blocking],
                ['intent-v'],
            )


    def test_uncertain_write_on_this_connection_requires_reconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.outcome_factory = lambda intent: CommandOutcome(
                intent_id='intent-u', request_id=intent.request_id,
                kind=None, state=CommandState.UNCERTAIN,
                transmission_possible=True, generation=1,
                started_at=0.0, finished_at=0.1,
                reason='confirmation failed', device_confirmed=False,
                durable=True,
            )
            service, shared, journal = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            write_uncertain_intent(journal)
            self.assertEqual(service.pause(request_id='req-u').state,
                             CommandState.UNCERTAIN)
            result = service.reconcile_uncertainty(
                'intent-u', 'effect_observed', note='SR11 paused',
            )
            self.assertTrue(result.reconnect_required)
            self.assertTrue(result.observation_restored)
            self.assertEqual(len(shared.commands), 1)

    def test_exception_after_submission_requires_reconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.command_exception = TimeoutError('response lost')
            service, shared, journal = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            write_uncertain_intent(journal)
            with self.assertRaises(Exception):
                service.pause(request_id='req-x')
            result = service.reconcile_uncertainty(
                'intent-u', 'abandoned', note='unknown',
            )
            self.assertTrue(result.reconnect_required)


class PendingCommitRecoveryTests(unittest.TestCase):
    def test_recovery_completes_commit_without_changing_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            shared.suspend_observation()
            write_pending_commit(journal)
            report = service.uncertainty()
            self.assertTrue(report.pending_commit)
            self.assertEqual(report.blocking, ())
            self.assertEqual(report.pending.intent_id, 'intent-p')
            self.assertEqual(report.pending.state, 'confirmed')
            self.assertTrue(service.status().blocking_uncertainty)
            # Operator reconciliation must not guess at a pending commit.
            with self.assertRaises(ServiceReconciliationRefused):
                service.reconcile_uncertainty('intent-p', 'abandoned',
                                              note='n')

            result = service.recover_pending_commit('intent-p')

            self.assertEqual(result.state, 'confirmed')
            self.assertEqual(result.request_id, 'req-p')
            self.assertFalse(result.blocking_uncertainty)
            self.assertTrue(result.observation_restored)
            self.assertFalse(result.reconnect_required)
            self.assertEqual(shared.commands, [])
            intent, blocking, pending = read_intent(journal, 'intent-p')
            self.assertEqual(intent.state, IntentState.CONFIRMED)
            self.assertIs(intent.durable, True)
            self.assertFalse(blocking)
            self.assertFalse(pending)
            report = service.uncertainty()
            self.assertFalse(report.pending_commit)
            self.assertIsNone(report.pending)
            self.assertFalse(service.status().blocking_uncertainty)
            outcome = service.command_outcome('req-p')
            self.assertTrue(outcome.device_confirmed)
            self.assertTrue(outcome.durable)

            # Nothing left to recover.
            with self.assertRaises(ServiceReconciliationRefused):
                service.recover_pending_commit('intent-p')

    def test_wrong_or_missing_intent_is_refused_without_change(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, journal = make_service(directory)
            with self.assertRaises(ServiceReconciliationRefused):
                service.recover_pending_commit('anything')
            write_pending_commit(journal)
            before = journal.read_bytes()
            with self.assertRaises(ValueError):
                service.recover_pending_commit('')
            with self.assertRaises(ServiceReconciliationRefused):
                service.recover_pending_commit('other-intent')
            self.assertEqual(journal.read_bytes(), before)
            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                with self.assertRaises(ServiceJournalBusy):
                    service.recover_pending_commit('intent-p')
            finally:
                store.close()
            self.assertEqual(journal.read_bytes(), before)

    def test_recover_commit_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            api = LocalHTTPAPI(service, HTTPAPIConfig(
                port=0, token='test-token', max_request_bytes=2048,
                max_connections=8, event_buffer=8, heartbeat_seconds=1.0,
            ))
            api.start()
            self.addCleanup(api.stop)
            write_pending_commit(journal)
            request = test_http_api.HTTPAPITests.request
            status, _, body = request(self, api, 'GET', '/v1/uncertainty')
            self.assertEqual(status, 200)
            self.assertTrue(body['pending_commit'])
            self.assertEqual(body['pending']['intent_id'], 'intent-p')
            path = '/v1/uncertainty/recover-commit'
            status, _, body = request(self, api, 'POST', path, {})
            self.assertEqual(status, 422)
            status, _, body = request(self, api, 'POST', path,
                                      {'intent_id': 'nope'})
            self.assertEqual(status, 409)
            self.assertEqual(body['error'], 'reconciliation_refused')
            status, _, body = request(self, api, 'POST', path,
                                      {'intent_id': 'intent-p'})
            self.assertEqual(status, 200, body)
            self.assertEqual(body['recovery']['state'], 'confirmed')
            self.assertFalse(body['uncertainty']['pending_commit'])
            self.assertIsNone(body['uncertainty']['pending'])
            self.assertFalse(body['status']['pending_commit'])
            self.assertEqual(shared.commands, [])


class LiveControllerReconcileTests(unittest.TestCase):
    def test_controller_proxies_only_while_connected(self):
        class FakeLive:
            calls = []

            def __init__(self, config, **kwargs):
                self.config = config

            def start(self):
                pass

            def shutdown(self, *, timeout=10.0):
                pass

            def status(self):
                return None

            def reconcile_uncertainty(self, intent_id, decision, *, note):
                FakeLive.calls.append((intent_id, decision, note))
                return 'ok'

            def recover_pending_commit(self, intent_id):
                FakeLive.calls.append(('recover', intent_id))
                return 'recovered'

        def config_factory():
            return ServiceConfig(
                device=DeviceConfig('127.0.0.1'), journal_path='/tmp/x.json',
                scope='test',
            )

        controller = LivePlaybackController(config_factory)
        with self.assertRaises(ServiceNotRunning):
            controller.reconcile_uncertainty('i', 'abandoned', note='n')
        with self.assertRaises(ServiceNotRunning):
            controller.recover_pending_commit('i')
        with mock.patch('streamsr11.live_controller.StreamSR11Service', FakeLive):
            controller.start()
            self.assertEqual(
                controller.reconcile_uncertainty('i', 'abandoned', note='n'),
                'ok',
            )
            self.assertEqual(controller.recover_pending_commit('p'),
                             'recovered')
        self.assertEqual(FakeLive.calls,
                         [('i', 'abandoned', 'n'), ('recover', 'p')])


class ReconcileHTTPTests(unittest.TestCase):
    request = test_http_api.HTTPAPITests.request

    def make(self, directory):
        service, shared, journal = make_service(directory)
        api = LocalHTTPAPI(service, HTTPAPIConfig(
            port=0, token='test-token', max_request_bytes=2048,
            max_connections=8, event_buffer=8, heartbeat_seconds=1.0,
        ))
        api.start()
        self.addCleanup(api.stop)
        return api, service, shared, journal

    def test_reconcile_endpoint_round_trip_and_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            api, _, shared, journal = self.make(directory)
            write_uncertain_intent(journal)
            path = '/v1/uncertainty/reconcile'

            status, _, body = self.request(api, 'POST', path, {
                'intent_id': 'intent-u', 'decision': 'abandoned',
            })
            self.assertEqual(status, 422)
            self.assertEqual(body['error'], 'invalid_body')

            status, _, body = self.request(api, 'POST', path, {
                'intent_id': 'intent-u', 'decision': 'guess', 'note': 'n',
            })
            self.assertEqual(status, 422)

            status, _, body = self.request(api, 'POST', path, {
                'intent_id': 'missing', 'decision': 'abandoned', 'note': 'n',
            })
            self.assertEqual(status, 409)
            self.assertEqual(body['error'], 'reconciliation_refused')

            status, _, body = self.request(api, 'POST', path, {
                'intent_id': 'intent-u', 'decision': 'effect_observed',
                'note': 'device shows paused',
            }, token=False)
            self.assertEqual(status, 401)

            status, _, body = self.request(api, 'POST', path, {
                'intent_id': 'intent-u', 'decision': 'effect_observed',
                'note': 'device shows paused',
            })
            self.assertEqual(status, 200, body)
            self.assertEqual(body['reconciliation']['intent_id'], 'intent-u')
            self.assertEqual(body['reconciliation']['request_id'], 'req-u')
            self.assertEqual(body['reconciliation']['decision'],
                             'effect_observed')
            self.assertFalse(body['reconciliation']['blocking_uncertainty'])
            self.assertEqual(body['uncertainty']['blocking'], [])
            self.assertTrue(body['uncertainty']['available'])
            self.assertFalse(body['status']['blocking_uncertainty'])
            self.assertEqual(shared.commands, [])

            status, _, body = self.request(api, 'GET', '/v1/commands/req-u')
            self.assertEqual(status, 200)
            self.assertEqual(body['state'], 'reconciled')
            self.assertTrue(body['durable'])


def _device_handler(writes, *, confirm_writes):
    """One loopback SR11 connection; optionally drops write confirmations."""

    def handler(conn, commands):
        decoder = FrameDecoder()
        pending = []

        def next_message():
            while not pending:
                try:
                    data = conn.recv(4096)
                except ConnectionResetError:
                    return None
                if not data:
                    return None
                pending.extend(decoder.feed(data))
            return pending.pop(0)

        frame = next_message()
        assert frame is not None and frame.command == '0599'
        commands.append(frame.command)
        send_frame(conn, 'a599', b'0301')
        frame = next_message()
        assert frame is not None and frame.command == '0202'
        commands.append(frame.command)
        send_frame(conn, 'a202', json.dumps(PLAYING).encode())
        conn.settimeout(0.05)
        progress = 1000
        while True:
            try:
                frame = next_message()
            except socket.timeout:
                progress += 1000
                send_frame(conn, 'a103', f'{progress:08x}'.encode())
                continue
            if frame is None:
                break
            commands.append(frame.command)
            if frame.command == '0202':
                send_frame(conn, 'a202', json.dumps(PLAYING).encode())
            elif frame.command == '0201':
                writes.append(frame.encode().decode())
                if confirm_writes:
                    send_frame(conn, 'a202', json.dumps({'state': 1}).encode())
                # Otherwise the response is lost: the outcome is uncertain.

    return handler


def _start_service(port, journal):
    config = ServiceConfig(
        device=DeviceConfig('127.0.0.1', port=port),
        journal_path=journal,
        scope='test',
        observation_duration=30.0,
        event_buffer=16,
    )
    service = StreamSR11Service(
        config,
        session_factory=local_session_factory(
            '127.0.0.1', timeout=1.0, port=port,
        ),
    )
    service.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if service.status().observation_active:
            break
        time.sleep(0.01)
    time.sleep(0.1)
    return service


class UncertainWriteRecoveryLoopbackTests(unittest.TestCase):
    """End to end over loopback: uncertain, blocked, reconciled, new session."""

    def test_uncertain_pause_blocks_until_explicit_reconciliation(self):
        self._run(retry_before_reconcile=True)

    def test_reconcile_resumes_observation_left_suspended(self):
        self._run(retry_before_reconcile=False)

    def _run(self, *, retry_before_reconcile):
        first_writes, second_writes = [], []
        with tempfile.TemporaryDirectory() as directory:
            journal = initialize_journal(directory)
            with Loopback(_device_handler(
                    first_writes, confirm_writes=False)) as loopback:
                service = _start_service(loopback.port, journal)
                try:
                    first = service.pause(request_id='lost-response')
                    self.assertEqual(first.state, CommandState.UNCERTAIN)
                    self.assertFalse(first.observation_restored)
                    self.assertTrue(service.status().blocking_uncertainty)
                    self.assertTrue(service.status().observation_suspended)
                    self.assertEqual(len(first_writes), 1)

                    if retry_before_reconcile:
                        # Every later write is blocked before transmission.
                        with self.assertRaises(ServiceUncertaintyBlocked):
                            service.pause(request_id='blocked-retry')
                        self.assertEqual(len(first_writes), 1)

                    blocking = service.uncertainty().blocking
                    self.assertEqual(len(blocking), 1)
                    self.assertEqual(blocking[0].request_id, 'lost-response')

                    result = service.reconcile_uncertainty(
                        blocking[0].intent_id, 'no_effect_observed',
                        note='owner inspected SR11: still playing',
                    )
                    self.assertFalse(result.blocking_uncertainty)
                    self.assertTrue(result.reconnect_required)
                    # Resync resumes passive observation only if the uncertain
                    # command left it suspended; a blocked retry restored it.
                    self.assertIs(result.observation_restored,
                                  not retry_before_reconcile)
                    self.assertIsNone(result.restore_error)
                    self.assertFalse(service.status().observation_suspended)
                    self.assertFalse(service.status().blocking_uncertainty)
                    # Reconciliation itself sent nothing.
                    self.assertEqual(len(first_writes), 1)

                    # The connection that carried the uncertain write keeps
                    # its session-level guard: still no second write on it.
                    time.sleep(0.1)
                    same = service.pause(request_id='same-session')
                    self.assertEqual(
                        same.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
                    )
                    self.assertEqual(len(first_writes), 1)
                finally:
                    service.shutdown()
            self.assertEqual(loopback.commands.count('0201'), 1)

            # A new session (Disconnect/Connect) may write again.
            with Loopback(_device_handler(
                    second_writes, confirm_writes=True)) as loopback:
                service = _start_service(loopback.port, journal)
                try:
                    self.assertFalse(service.status().blocking_uncertainty)
                    second = service.pause(request_id='after-recovery')
                    self.assertEqual(second.state, CommandState.CONFIRMED,
                                     second.reason)
                    self.assertTrue(second.durable)
                    self.assertEqual(len(second_writes), 1)
                finally:
                    service.shutdown()
            self.assertEqual(loopback.commands.count('0201'), 1)


if __name__ == '__main__':
    unittest.main()
