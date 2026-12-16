import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.test_coordinator import Behavior, FakeClock, FakeFactory
from streamsr11.connection import ConnectionSupervisor
from streamsr11.coordinator import (
    CommandCoordinator,
    CommandState,
    DuplicateIntentError,
    ToggleIntent,
)
from streamsr11.persistence import (
    DurableUncertaintyStore,
    StoreAlreadyExistsError,
    StoreCorruptError,
    StoreDurabilityError,
    StoreLockedError,
    StoreInUseError,
    StoreMissingError,
    StoreNotOpenError,
    StorePermissionError,
    StoreRecoveryRequiredError,
    StoreRevisionConflictError,
    StoreScopeError,
    StoreUnresolvedError,
    StoreWriteError,
    UnsupportedStoreSchemaError,
)
from streamsr11.uncertainty import (
    CommandKind,
    CommandUncertaintyLedger,
    IntentState,
    ReconciliationDecision,
    TransmissionRecord,
    UncertaintyPersistenceError,
)


ROOT = Path(__file__).resolve().parents[1]


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self._tmp.name)
        self.path = self.directory / 'uncertainty.json'
        self.clock = FakeClock()
        self.wall = FakeClock(1000.0)

    def tearDown(self):
        self._tmp.cleanup()

    def new_store(self, **kwargs):
        kwargs.setdefault('scope', 'test-device')
        return DurableUncertaintyStore(self.path, **kwargs)

    def record(self, intent_id='intent-1', request_id='request-1', generation=3):
        return TransmissionRecord(
            intent_id=intent_id, kind=CommandKind.PLAYBACK_WRITE,
            description='toggle', generation=generation,
            recorded_wall=1000.0, request_id=request_id,
        )

    def write_raw(self, data):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.chmod(self.path, 0o600)

    def test_initialize_reopen_and_restore_unresolved_intent(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        store.close()

        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)

        reopened = self.new_store()
        reopened.open()
        ledger = reopened.load_ledger()
        intent = ledger.snapshot()[0]
        self.assertEqual(intent.intent_id, 'intent-1')
        self.assertEqual(intent.request_id, 'request-1')
        self.assertEqual(intent.state, IntentState.TRANSMISSION_POSSIBLE)
        self.assertEqual(intent.generation, 3)
        self.assertIsNone(intent.durable)
        self.assertTrue(ledger.has_blocking_uncertainty())
        reopened.close()

    def test_barrier_drops_only_old_finished_commands(self):
        def row(number, state, durable=None):
            return {
                'intent_id': f'i{number}', 'kind': 'playback_write',
                'state': state, 'description': 'toggle',
                'request_id': f'r{number}', 'created_wall': float(number),
                'attempt_count': int(state not in ('created',
                                                   'rejected_before_send')),
                'durable': durable,
            }
        store = self.new_store().initialize_new()
        document = store._document
        store.close()
        rows = [
            row(0, 'created'),
            row(1, 'uncertain'),
            row(2, 'confirmed', False),
            row(3, 'rejected_before_send'),
        ] + [row(n, 'confirmed', True) for n in range(4, 10)]
        document['ledger']['intents'] = rows
        self.write_raw(json.dumps(document).encode())
        with patch('streamsr11.persistence.FINISHED_HISTORY', 3), \
                self.new_store() as store:
            before = store.load_ledger().blocking_intents()
            store.startup_barrier()
            self.assertEqual(store.load_ledger().blocking_intents(), before)
        with self.new_store() as store:
            self.assertEqual(
                [item.intent_id for item in store.load_ledger().snapshot()],
                ['i0', 'i1', 'i2', 'i7', 'i8', 'i9'],
            )

    def test_missing_store_requires_explicit_initialization(self):
        store = self.new_store()
        with self.assertRaises(StoreMissingError):
            store.open()
        store.initialize_new()
        store.close()
        with self.new_store() as reopened:
            self.assertTrue(reopened.is_open)

    def test_coordinator_requires_explicit_profile_scope(self):
        unscoped = DurableUncertaintyStore(self.directory / 'unscoped.json')
        unscoped.initialize_new()
        clock = FakeClock()
        supervisor = ConnectionSupervisor(
            FakeFactory([]), clock=clock, initial_backoff=0, max_attempts=1,
        )
        with self.assertRaises(ValueError):
            CommandCoordinator.from_store(
                supervisor, unscoped, clock=clock, wall_clock=FakeClock(1000.0),
            )
        unscoped.close()

    def test_coordinator_refuses_durable_store_that_is_not_open(self):
        clock = FakeClock()
        factory = FakeFactory([])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        store = self.new_store()
        store.initialize_new()
        store.close()
        with self.assertRaises(ValueError):
            CommandCoordinator(supervisor, persistence=store)
        missing = DurableUncertaintyStore(self.directory / 'absent.json')
        with self.assertRaises(StoreMissingError):
            CommandCoordinator.from_store(supervisor, missing)
        self.assertEqual(factory.calls, 0)

    def test_initialization_refuses_existing_store(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        with self.assertRaises(StoreAlreadyExistsError):
            self.new_store().initialize_new()

    def test_store_must_be_open_before_recording(self):
        with self.assertRaises(StoreNotOpenError):
            self.new_store().record_before_transmission(self.record())

    def test_duplicate_intent_and_request_are_rejected_without_loss(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        with self.assertRaises(StoreCorruptError):
            store.record_before_transmission(self.record(intent_id='intent-1',
                                                         request_id='request-2'))
        with self.assertRaises(StoreUnresolvedError):
            store.record_before_transmission(self.record(intent_id='intent-2',
                                                         request_id='request-1'))
        ledger = store.load_ledger()
        self.assertEqual(len(ledger.snapshot()), 1)
        store.close()

    def test_scope_mismatch_fails_closed(self):
        store = self.new_store(scope='device-A')
        store.initialize_new()
        store.close()
        with self.assertRaises(StoreScopeError):
            self.new_store(scope='device-B').open()
        with self.assertRaises(StoreScopeError):
            self.new_store().open()
        with self.new_store(scope='device-A') as reopened:
            self.assertTrue(reopened.is_open)

    def test_corrupt_truncated_and_unsupported_json_fail_closed(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        cases = (
            (b'{not json', StoreCorruptError),
            (b'{"schema_version":1', StoreCorruptError),
        )
        for data, error in cases:
            with self.subTest(data=data):
                self.write_raw(data)
                with self.assertRaises(error):
                    self.new_store().open()
        self.write_raw(json.dumps({
            'schema_version': 99, 'kind': 'streamsr11-uncertainty-journal',
            'scope': None, 'written_wall': 1.0, 'ledger': {},
        }).encode())
        with self.assertRaises(UnsupportedStoreSchemaError):
            self.new_store().open()

    def test_invalid_ledger_and_duplicate_request_ids_fail_closed(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        raw = json.loads(self.path.read_text())
        raw['ledger']['intents'] = [
            {'intent_id': 'a', 'kind': 'playback_write',
             'state': 'transmission_possible', 'description': 'x',
             'request_id': 'dup', 'created_wall': 1.0,
             'attempted_wall': 1.0, 'attempt_count': 1, 'generation': 1,
             'durable': True},
            {'intent_id': 'b', 'kind': 'playback_write',
             'state': 'transmission_possible', 'description': 'y',
             'request_id': 'dup', 'created_wall': 1.0,
             'attempted_wall': 1.0, 'attempt_count': 1, 'generation': 1,
             'durable': True},
        ]
        self.write_raw(json.dumps(raw).encode())
        with self.assertRaises(StoreCorruptError):
            self.new_store().open()

    def test_permissions_are_restricted(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        os.chmod(self.path, 0o644)
        with self.assertRaises(StorePermissionError):
            self.new_store().open()
        os.chmod(self.path, 0o600)
        os.chmod(self.directory, 0o755)
        try:
            with self.assertRaises(StorePermissionError):
                self.new_store().open()
        finally:
            os.chmod(self.directory, 0o700)

    def test_symlinked_journal_is_rejected(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        link = self.directory / 'linked.json'
        os.symlink(self.path, link)
        with self.assertRaises(StorePermissionError):
            DurableUncertaintyStore(link, scope='test-device').open()

    def test_orphan_temp_file_is_ignored(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        store.close()
        orphan = self.directory / '.uncertainty.json.tmp-orphan'
        orphan.write_text('{"not":"committed"}')
        with self.new_store() as reopened:
            ledger = reopened.load_ledger()
            self.assertEqual(len(ledger.snapshot()), 1)
        self.assertTrue(orphan.exists())

    def test_lock_prevents_competing_store_and_releases(self):
        first = self.new_store()
        first.initialize_new()
        with self.assertRaises(StoreLockedError):
            self.new_store().open()
        first.close()
        second = self.new_store()
        second.open()
        second.close()

    def test_atomic_temp_creation_failure_leaves_old_document(self):
        store = self.new_store()
        store.initialize_new()
        before = self.path.read_bytes()
        with patch('streamsr11.persistence.tempfile.mkstemp',
                   side_effect=OSError('no temp')):
            with self.assertRaises(StoreWriteError):
                store.record_before_transmission(self.record())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(store.load_ledger().snapshot()), 0)
        store.close()

    def test_file_sync_failure_leaves_old_document(self):
        store = self.new_store()
        store.initialize_new()
        before = self.path.read_bytes()
        with patch('streamsr11.persistence.os.fsync',
                   side_effect=OSError('disk full')):
            with self.assertRaises(StoreWriteError):
                store.record_before_transmission(self.record())
        self.assertEqual(self.path.read_bytes(), before)
        store.close()

    def test_atomic_replace_failure_leaves_old_document(self):
        store = self.new_store()
        store.initialize_new()
        before = self.path.read_bytes()
        with patch('streamsr11.persistence.os.replace',
                   side_effect=OSError('replace failed')):
            with self.assertRaises(StoreWriteError):
                store.record_before_transmission(self.record())
        self.assertEqual(self.path.read_bytes(), before)
        store.close()

    def test_directory_sync_failure_is_reported_and_poisons_store(self):
        store = self.new_store()
        store.initialize_new()
        with patch.object(DurableUncertaintyStore, '_fsync_directory',
                          side_effect=OSError('directory sync failed')):
            with self.assertRaises(StoreDurabilityError):
                store.record_before_transmission(self.record())
        with self.assertRaises(StoreDurabilityError):
            store.record_before_transmission(self.record(intent_id='intent-2'))
        store.close()
        # The replacement may exist; reopening must fail closed as unresolved.
        with self.new_store() as reopened:
            ledger = reopened.load_ledger()
            self.assertEqual(ledger.snapshot()[0].intent_id, 'intent-1')

    def test_record_outcome_persistence_and_reconciliation_restore(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        ledger = store.load_ledger()
        uncertain = ledger.mark_uncertain('intent-1', 'connection closed')
        store.record_outcome(uncertain)
        reconciled = ledger.reconcile(
            'intent-1', ReconciliationDecision.EFFECT_OBSERVED,
            note='operator observed toggle',
        )
        store.record_outcome(reconciled)
        store.close()
        with self.new_store() as reopened:
            restored = reopened.load_ledger().get_intent('intent-1')
            self.assertEqual(restored.state, IntentState.RECONCILED)
            self.assertEqual(restored.reconciliation,
                             ReconciliationDecision.EFFECT_OBSERVED)
            self.assertEqual(restored.reconciliation_note,
                             'operator observed toggle')
            self.assertTrue(restored.durable)

    def test_competing_subprocess_cannot_open_store(self):
        store = self.new_store()
        store.initialize_new()
        code = '''
import sys
from streamsr11.persistence import DurableUncertaintyStore, StoreLockedError
try:
    DurableUncertaintyStore(sys.argv[1], scope="test-device").open()
except StoreLockedError:
    sys.exit(7)
sys.exit(0)
'''
        result = subprocess.run(
            [sys.executable, '-c', code, str(self.path)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 7, result.stderr)
        store.close()

    def test_subprocess_termination_releases_lock_and_preserves_presend_record(self):
        store = self.new_store()
        store.initialize_new()
        store.close()
        code = '''
import os, sys
from streamsr11.persistence import DurableUncertaintyStore
from streamsr11.uncertainty import CommandKind, TransmissionRecord
store = DurableUncertaintyStore(sys.argv[1], scope='test-device')
store.open()
store.record_before_transmission(TransmissionRecord(
    intent_id="crash-intent", kind=CommandKind.PLAYBACK_WRITE,
    description="toggle", generation=7, recorded_wall=1000.0,
    request_id="crash-request",
))
os._exit(0)
'''
        result = subprocess.run(
            [sys.executable, '-c', code, str(self.path)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        with self.new_store() as reopened:
            intent = reopened.load_ledger().get_intent('crash-intent')
            self.assertEqual(intent.state, IntentState.TRANSMISSION_POSSIBLE)
            self.assertEqual(intent.request_id, 'crash-request')
            self.assertEqual(intent.generation, 7)

    def test_presend_persistence_failure_prevents_transport_send(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior()])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        with patch.object(store, 'record_before_transmission',
                          side_effect=StoreWriteError('disk full')):
            outcome = coordinator.submit(ToggleIntent(request_id='r1'))
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertFalse(outcome.transmission_possible)
        self.assertEqual(factory.events, [])
        self.assertEqual(coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)
        coordinator.close()
        store.close()

    def test_failed_confirmation_persistence_blocks_new_writes(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior()])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        original_record_outcome = store.record_outcome

        def fail_resolved(intent, **kwargs):
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise UncertaintyPersistenceError('disk full')
            return original_record_outcome(intent, **kwargs)

        with patch.object(store, 'record_outcome', side_effect=fail_resolved):
            outcome = coordinator.submit(ToggleIntent(request_id='r1'))
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        self.assertTrue(outcome.device_confirmed)
        self.assertFalse(outcome.durable)
        self.assertIn('disk full', outcome.persistence_error)
        self.assertTrue(coordinator.ledger.has_blocking_uncertainty())
        rejected = coordinator.submit(ToggleIntent(request_id='r2'))
        self.assertEqual(rejected.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        # The next write must be blocked before connecting.
        self.assertEqual(factory.calls, 1)
        coordinator.close()
        store.close()
        with self.new_store() as reopened:
            restored = reopened.load_ledger().get_intent(outcome.intent_id)
            self.assertEqual(restored.state, IntentState.TRANSMISSION_POSSIBLE)

    def test_failed_reconciliation_persistence_does_not_unblock(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([
            Behavior(send_exception=OSError('connection lost')),
            Behavior(),
        ])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        uncertain = coordinator.submit(ToggleIntent(request_id='r1'))
        self.assertEqual(uncertain.state, CommandState.UNCERTAIN)
        original_record_outcome = store.record_outcome

        def fail_resolved(intent, **kwargs):
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise UncertaintyPersistenceError('disk full')
            return original_record_outcome(intent, **kwargs)

        with patch.object(store, 'record_outcome', side_effect=fail_resolved):
            reconciled = coordinator.reconcile(
                uncertain.intent_id, ReconciliationDecision.NO_EFFECT_OBSERVED,
                note='operator checked',
            )
        self.assertEqual(reconciled.state, CommandState.RECONCILED)
        self.assertFalse(reconciled.durable)
        self.assertTrue(coordinator.ledger.has_blocking_uncertainty())
        rejected = coordinator.submit(ToggleIntent(request_id='r2'))
        self.assertEqual(rejected.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        coordinator.close()
        store.close()

    def test_duplicate_request_survives_store_reopen(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior()])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        first = coordinator.submit(ToggleIntent(request_id='same-request'))
        self.assertEqual(first.state, CommandState.CONFIRMED)
        coordinator.close()
        store.close()

        reopened = self.new_store()
        reopened.open()
        second_factory = FakeFactory([])
        second_supervisor = ConnectionSupervisor(
            second_factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        second = CommandCoordinator.from_store(
            second_supervisor, reopened, clock=clock,
            wall_clock=FakeClock(1000.0),
        )
        with self.assertRaises(DuplicateIntentError):
            second.submit(ToggleIntent(request_id='same-request'))
        self.assertEqual(second_factory.calls, 0)
        second.close()

    def test_post_replace_durability_failure_keeps_confirmed_pending(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        ledger = store.load_ledger()
        confirmed = ledger.mark_confirmed('intent-1')
        with patch.object(DurableUncertaintyStore, '_fsync_directory',
                          side_effect=OSError('directory sync failed')):
            with self.assertRaises(StoreDurabilityError):
                store.record_outcome(confirmed)
        store.close()

        reopened = self.new_store()
        reopened.open()
        restored = reopened.load_ledger()
        intent = restored.get_intent('intent-1')
        self.assertEqual(intent.state, IntentState.CONFIRMED)
        self.assertFalse(intent.durable)
        self.assertTrue(restored.has_blocking_uncertainty())
        self.assertTrue(reopened.has_pending_commit)
        with self.assertRaises(StoreRecoveryRequiredError):
            reopened.startup_barrier()
        reopened.recover_pending_commit()
        recovered = reopened.load_ledger()
        self.assertTrue(recovered.get_intent('intent-1').durable)
        self.assertFalse(recovered.has_blocking_uncertainty())
        reopened.close()

    def test_second_stage_clear_failure_after_durable_outcome_is_conservative(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        ledger = store.load_ledger()
        confirmed = ledger.mark_confirmed('intent-1')
        calls = []
        def fail_second(directory):
            calls.append(directory)
            if len(calls) == 2:
                raise OSError('second-stage directory sync failed')
        with patch.object(DurableUncertaintyStore, '_fsync_directory',
                          side_effect=fail_second):
            with self.assertRaises(StoreDurabilityError):
                store.record_outcome(confirmed)
        store.close()
        with self.new_store() as reopened:
            restored = reopened.load_ledger().get_intent('intent-1')
            # If the second replacement is absent, the first staged write was
            # already durable. If it is present, recovery remains blocking.
            if reopened.has_pending_commit:
                self.assertTrue(reopened.load_ledger().has_blocking_uncertainty())
                reopened.recover_pending_commit()
            restored = reopened.load_ledger().get_intent('intent-1')
            self.assertEqual(restored.state, IntentState.CONFIRMED)
            self.assertTrue(restored.durable)

    def test_non_durable_confirmation_restore_stays_blocking(self):
        ledger = CommandUncertaintyLedger(clock=self.clock, wall_clock=self.wall)
        intent_id = ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'toggle')
        ledger.mark_attempted(intent_id, generation=1)
        ledger.mark_confirmed(intent_id)
        self.assertFalse(ledger.get_intent(intent_id).durable)
        self.assertTrue(ledger.has_blocking_uncertainty())
        restored = CommandUncertaintyLedger.restore_state(
            ledger.export_state(), clock=self.clock, wall_clock=self.wall,
        )
        self.assertFalse(restored.get_intent(intent_id).durable)
        self.assertTrue(restored.has_blocking_uncertainty())

    def test_store_rejects_mismatched_ledger_and_second_coordinator(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        clock = FakeClock()
        factory = FakeFactory([])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        with self.assertRaises(ValueError):
            CommandCoordinator(
                supervisor, ledger=CommandUncertaintyLedger(
                    clock=clock, wall_clock=FakeClock(1000.0),
                ),
                persistence=store, clock=clock, wall_clock=FakeClock(1000.0),
            )
        first = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        with self.assertRaises(StoreInUseError):
            CommandCoordinator.from_store(
                supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
            )
        first.close()
        store.close()

    def test_store_guard_blocks_second_presend_even_with_stale_ledger(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        with self.assertRaises(StoreUnresolvedError):
            store.record_before_transmission(self.record(
                intent_id='intent-2', request_id='request-2',
            ))
        store.close()

    def test_reconcile_after_restart_uses_authoritative_ledger(self):
        store = self.new_store()
        store.initialize_new()
        store.record_before_transmission(self.record())
        store.close()
        reopened = self.new_store()
        reopened.open()
        clock = FakeClock()
        supervisor = ConnectionSupervisor(
            FakeFactory([]), clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, reopened, clock=clock, wall_clock=FakeClock(1000.0),
        )
        outcome = coordinator.reconcile(
            'intent-1', ReconciliationDecision.NO_EFFECT_OBSERVED,
            note='operator checked after restart',
        )
        self.assertEqual(outcome.state, CommandState.RECONCILED)
        self.assertTrue(outcome.durable)
        self.assertFalse(coordinator.ledger.has_blocking_uncertainty())
        coordinator.close()
        reopened.close()
        with self.new_store() as check:
            restored = check.load_ledger().get_intent('intent-1')
            self.assertEqual(restored.state, IntentState.RECONCILED)
            self.assertTrue(restored.durable)

    def test_local_recovery_completes_confirmation_without_device_write(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior()])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        original = store.record_outcome

        def fail_resolved(intent, **kwargs):
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise UncertaintyPersistenceError('disk full')
            return original(intent, **kwargs)

        with patch.object(store, 'record_outcome', side_effect=fail_resolved):
            outcome = coordinator.submit(ToggleIntent(request_id='recover-me'))
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        self.assertFalse(outcome.durable)
        self.assertTrue(coordinator.ledger.has_blocking_uncertainty())
        calls = factory.calls
        recovered = coordinator.recover_persistence(outcome.intent_id)
        self.assertTrue(recovered.durable)
        self.assertFalse(coordinator.ledger.has_blocking_uncertainty())
        self.assertEqual(factory.calls, calls)
        coordinator.close()
        store.close()

    def test_connection_failure_request_id_survives_restart(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior(factory_exception=ConnectionRefusedError('no'))])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        first = coordinator.submit(ToggleIntent(request_id='reserved'))
        self.assertEqual(first.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        coordinator.close()
        store.close()

        reopened = self.new_store()
        reopened.open()
        second_factory = FakeFactory([])
        second_supervisor = ConnectionSupervisor(
            second_factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        second = CommandCoordinator.from_store(
            second_supervisor, reopened, clock=clock, wall_clock=FakeClock(1000.0),
        )
        with self.assertRaises(DuplicateIntentError):
            second.submit(ToggleIntent(request_id='reserved'))
        self.assertEqual(second_factory.calls, 0)
        second.close()

    def test_stale_revision_is_rejected(self):
        store = self.new_store()
        store.initialize_new()
        old_revision = store.revision
        store.startup_barrier()
        ledger = CommandUncertaintyLedger(clock=self.clock, wall_clock=self.wall)
        intent_id = ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'toggle')
        intent = ledger.get_intent(intent_id)
        with self.assertRaises(StoreRevisionConflictError):
            store.record_outcome(intent, expected_revision=old_revision)
        store.close()

    def test_coordinator_close_is_idempotent_and_prevents_use(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        supervisor = ConnectionSupervisor(
            FakeFactory([]), clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        with self.assertRaises(StoreInUseError):
            store.close()
        coordinator.close()
        coordinator.close()
        with self.assertRaises(RuntimeError):
            coordinator.submit(ToggleIntent())
        store.close()

    def test_startup_barrier_failure_prevents_coordinator(self):
        store = self.new_store()
        store.initialize_new()
        clock = FakeClock()
        supervisor = ConnectionSupervisor(
            FakeFactory([]), clock=clock, initial_backoff=0, max_attempts=1,
        )
        with patch.object(DurableUncertaintyStore, '_fsync_directory',
                          side_effect=OSError('barrier failed')):
            with self.assertRaises(StoreDurabilityError):
                CommandCoordinator.from_store(
                    supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
                )
        store.close()

    def _store_at(self, name):
        return DurableUncertaintyStore(self.directory / name, scope='test-device')

    def _confirmed_in_store(self, store):
        store.initialize_new()
        store.record_before_transmission(self.record())
        ledger = store.load_ledger()
        return ledger.mark_confirmed('intent-1')

    def test_stage1_outcome_write_boundaries_are_conservative_after_restart(self):
        cases = (
            ('temp', 'tempfile.mkstemp', OSError('temp failed'), False),
            ('file-fsync', 'os.fsync', OSError('file sync failed'), False),
            ('replace', 'os.replace', OSError('replace failed'), False),
            ('dir-fsync', 'streamsr11.persistence.DurableUncertaintyStore._fsync_directory',
             OSError('directory sync failed'), True),
        )
        for label, target, error, pending_expected in cases:
            with self.subTest(label=label):
                store = self._store_at(f'stage1-{label}.json')
                confirmed = self._confirmed_in_store(store)
                with patch(target, side_effect=error):
                    with self.assertRaises(StoreWriteError):
                        store.record_outcome(confirmed)
                store.close()
                reopened = self._store_at(f'stage1-{label}.json')
                reopened.open()
                restored = reopened.load_ledger()
                if pending_expected:
                    self.assertTrue(reopened.has_pending_commit)
                    self.assertEqual(restored.get_intent('intent-1').state,
                                     IntentState.CONFIRMED)
                    self.assertFalse(restored.get_intent('intent-1').durable)
                    self.assertTrue(restored.has_blocking_uncertainty())
                    with self.assertRaises(StoreRecoveryRequiredError):
                        reopened.startup_barrier()
                    reopened.recover_pending_commit()
                    self.assertFalse(reopened.has_pending_commit)
                    self.assertFalse(reopened.load_ledger().has_blocking_uncertainty())
                else:
                    self.assertFalse(reopened.has_pending_commit)
                    self.assertEqual(restored.get_intent('intent-1').state,
                                     IntentState.TRANSMISSION_POSSIBLE)
                    self.assertTrue(restored.has_blocking_uncertainty())
                    reopened.startup_barrier()
                    self.assertTrue(reopened.load_ledger().has_blocking_uncertainty())
                reopened.close()

    def test_stage2_final_marker_boundaries_and_restart(self):
        def second_mkstemp(*a, **k):
            second_mkstemp.calls += 1
            if second_mkstemp.calls == 2:
                raise OSError('second temp failed')
            return original_mkstemp(*a, **k)

        def second_file_fsync(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                second_file_fsync.file_calls += 1
                if second_file_fsync.file_calls == 2:
                    raise OSError('second file sync failed')
            return original_fsync(fd)

        def second_replace(*a, **k):
            second_replace.calls += 1
            if second_replace.calls == 2:
                raise OSError('second replace failed')
            return original_replace(*a, **k)

        def second_dir_fsync(directory):
            second_dir_fsync.calls += 1
            if second_dir_fsync.calls == 2:
                raise OSError('second directory sync failed')
            return original_dir_fsync(directory)

        original_mkstemp = tempfile.mkstemp
        original_fsync = os.fsync
        original_replace = os.replace
        original_dir_fsync = DurableUncertaintyStore._fsync_directory
        second_mkstemp.calls = 0
        second_file_fsync.file_calls = 0
        second_replace.calls = 0
        second_dir_fsync.calls = 0
        cases = (
            ('temp', second_mkstemp, 'second temp failed'),
            ('file-fsync', second_file_fsync, 'second file sync failed'),
            ('replace', second_replace, 'second replace failed'),
        )
        for label, side_effect, _message in cases:
            with self.subTest(label=label):
                # Reset per-case counters.
                for func in (second_mkstemp, second_file_fsync, second_replace, second_dir_fsync):
                    if hasattr(func, 'calls'):
                        func.calls = 0
                    if hasattr(func, 'file_calls'):
                        func.file_calls = 0
                store = self._store_at(f'stage2-{label}.json')
                confirmed = self._confirmed_in_store(store)
                target = {
                    'temp': 'streamsr11.persistence.tempfile.mkstemp',
                    'file-fsync': 'streamsr11.persistence.os.fsync',
                    'replace': 'streamsr11.persistence.os.replace',
                }[label]
                with patch(target, side_effect=side_effect):
                    with self.assertRaises(StoreWriteError):
                        store.record_outcome(confirmed)
                store.close()
                reopened = self._store_at(f'stage2-{label}.json')
                reopened.open()
                self.assertTrue(reopened.has_pending_commit)
                restored = reopened.load_ledger()
                self.assertFalse(restored.get_intent('intent-1').durable)
                self.assertTrue(restored.has_blocking_uncertainty())
                with self.assertRaises(StoreRecoveryRequiredError):
                    reopened.startup_barrier()
                reopened.recover_pending_commit()
                self.assertFalse(reopened.has_pending_commit)
                self.assertFalse(reopened.load_ledger().has_blocking_uncertainty())
                reopened.close()

        # Failure after the final replacement but before directory sync is a
        # cleanup failure: the first staged write (confirmed + marker) was
        # already durable, so reopening may safely show the confirmed outcome.
        with self.subTest(label='dir-fsync-after-replace'):
            second_dir_fsync.calls = 0
            store = self._store_at('stage2-dir-after-replace.json')
            confirmed = self._confirmed_in_store(store)
            with patch.object(DurableUncertaintyStore, '_fsync_directory',
                              side_effect=second_dir_fsync):
                with self.assertRaises(StoreDurabilityError):
                    store.record_outcome(confirmed)
            store.close()
            reopened = self._store_at('stage2-dir-after-replace.json')
            reopened.open()
            restored = reopened.load_ledger()
            self.assertEqual(restored.get_intent('intent-1').state,
                             IntentState.CONFIRMED)
            self.assertTrue(restored.get_intent('intent-1').durable)
            self.assertFalse(restored.has_blocking_uncertainty())
            reopened.startup_barrier()
            self.assertFalse(reopened.load_ledger().has_blocking_uncertainty())
            reopened.close()

    def test_reconciled_durability_pending_restores_and_recovers(self):
        store = self._store_at('reconciled-pending.json')
        store.initialize_new()
        store.record_before_transmission(self.record())
        ledger = store.load_ledger()
        uncertain = ledger.mark_uncertain('intent-1', 'connection closed')
        store.record_outcome(uncertain)
        reconciled = ledger.reconcile(
            'intent-1', ReconciliationDecision.NO_EFFECT_OBSERVED,
            note='operator checked',
        )
        original_mkstemp = tempfile.mkstemp
        calls = {'n': 0}
        def second_mkstemp(*a, **k):
            calls['n'] += 1
            if calls['n'] == 2:
                raise OSError('second temp failed')
            return original_mkstemp(*a, **k)
        with patch('streamsr11.persistence.tempfile.mkstemp', side_effect=second_mkstemp):
            with self.assertRaises(StoreWriteError):
                store.record_outcome(reconciled)
        store.close()
        reopened = self._store_at('reconciled-pending.json')
        reopened.open()
        restored = reopened.load_ledger()
        self.assertEqual(restored.get_intent('intent-1').state,
                         IntentState.RECONCILED)
        self.assertFalse(restored.get_intent('intent-1').durable)
        self.assertTrue(restored.has_blocking_uncertainty())
        reopened.recover_pending_commit()
        recovered = reopened.load_ledger()
        self.assertTrue(recovered.get_intent('intent-1').durable)
        self.assertFalse(recovered.has_blocking_uncertainty())
        reopened.close()

    def test_startup_barrier_failure_before_replacement(self):
        store = self._store_at('barrier-before.json')
        store.initialize_new()
        with patch('streamsr11.persistence.tempfile.mkstemp',
                   side_effect=OSError('barrier temp failed')):
            with self.assertRaises(StoreWriteError):
                store.startup_barrier()
        self.assertFalse(store.startup_barrier_verified)
        store.close()

    def test_local_recovery_then_duplicate_request_after_restart(self):
        store = self._store_at('recovery-duplicate.json')
        store.initialize_new()
        clock = FakeClock()
        factory = FakeFactory([Behavior()])
        supervisor = ConnectionSupervisor(
            factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        coordinator = CommandCoordinator.from_store(
            supervisor, store, clock=clock, wall_clock=FakeClock(1000.0),
        )
        original_record_outcome = store.record_outcome

        def fail_resolved(intent, **kwargs):
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise UncertaintyPersistenceError('disk full')
            return original_record_outcome(intent, **kwargs)

        with patch.object(store, 'record_outcome', side_effect=fail_resolved):
            outcome = coordinator.submit(ToggleIntent(request_id='recovered'))
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        calls = factory.calls
        recovered = coordinator.recover_persistence(outcome.intent_id)
        self.assertTrue(recovered.durable)
        self.assertEqual(factory.calls, calls)
        coordinator.close()
        store.close()

        reopened = self._store_at('recovery-duplicate.json')
        reopened.open()
        second_factory = FakeFactory([])
        second_supervisor = ConnectionSupervisor(
            second_factory, clock=clock, initial_backoff=0, max_attempts=1,
        )
        second = CommandCoordinator.from_store(
            second_supervisor, reopened, clock=clock, wall_clock=FakeClock(1000.0),
        )
        with self.assertRaises(DuplicateIntentError):
            second.submit(ToggleIntent(request_id='recovered'))
        self.assertEqual(second_factory.calls, 0)
        second.close()


if __name__ == '__main__':
    unittest.main()
