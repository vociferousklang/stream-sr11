"""Offline tests for the transport-independent Stream SR11 application service."""
from dataclasses import replace
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_attached import Loopback, PLAYING, send_frame
from tests.support import initialize_journal
from streamsr11.connection import ConnectionSupervisor, local_session_factory
from streamsr11.coordinator import (
    CommandCoordinator,
    CommandOutcome,
    CommandState,
    DuplicateIntentError,
    NextIntent,
    PreviousIntent,
    SeekIntent,
    SelectTrackIntent,
    ToggleIntent,
)
from streamsr11.library import (
    BrowseContext,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from streamsr11.observation import PlaybackObservationStore
from streamsr11.persistence import DurableUncertaintyStore, StoreLockedError
from streamsr11.protocol import FrameDecoder
from streamsr11.uncertainty import CommandKind, TransmissionRecord
from streamsr11.service import (
    DeviceConfig,
    DuplicateRequestError,
    EventTimeout,
    LibraryKind,
    LibraryRequest,
    ObservationPolicy,
    SelectionRequest,
    ServiceBusy,
    ServiceConfig,
    ServiceJournalBusy,
    ServiceNotRunning,
    ServiceOwnershipError,
    ServiceUnavailable,
    ServiceUncertaintyBlocked,
    SubscriptionClosed,
    StreamSR11Service,
)
from streamsr11.shared_session import (
    SharedSessionBlocked,
    SharedSessionSnapshot,
)


class FakeLibrarySession:
    def __init__(self, result_factory):
        self.result_factory = result_factory
        self.calls = []

    def _result(self, kind, **kwargs):
        self.calls.append((kind, kwargs))
        return self.result_factory(kind, kwargs)

    def all_songs(self, **kwargs):
        return self._result(LibraryKind.ALL_SONGS, **kwargs)

    def artist_list(self, **kwargs):
        return self._result(LibraryKind.ARTISTS, **kwargs)

    def albums(self, **kwargs):
        return self._result(LibraryKind.ALBUMS, **kwargs)

    def genres(self, **kwargs):
        return self._result(LibraryKind.GENRES, **kwargs)

    def artist_tracks(self, name, **kwargs):
        return self._result(LibraryKind.ARTIST_TRACKS, name=name, **kwargs)

    def album_tracks(self, name, **kwargs):
        return self._result(LibraryKind.ALBUM_TRACKS, name=name, **kwargs)

    def genre_tracks(self, name, **kwargs):
        return self._result(LibraryKind.GENRE_TRACKS, name=name, **kwargs)


class FakeShared:
    def __init__(self, *, observation_store=None, result_factory=None):
        self.observation_store = observation_store or PlaybackObservationStore()
        self._snapshot = SharedSessionSnapshot(
            generation=1, suspended=False, connected=True,
            attached=True, reader_active=True, closed=False,
        )
        self.commands = []
        self.suspend_calls = 0
        self.resume_calls = 0
        self.read_calls = 0
        self.closed = False
        self.command_exception = None
        self.outcome_factory = None
        self.resume_exception = None
        self.before_command_event = None
        self.before_command_release = threading.Event()
        self.library_session = FakeLibrarySession(
            result_factory or self._default_library_result,
        )

    def _default_library_result(self, kind, kwargs):
        rows = (Track(1, 'Track 1', 'Artist'),)
        return PaginationResult(
            context=BrowseContext.ALL_SONGS,
            rows=rows,
            reported_total=1,
            retrieved_count=1,
            pages=1,
            complete=True,
            reason=None,
            diagnostics=PaginationDiagnostics(page_sizes=(1,), offsets=(0,)),
        )

    def snapshot(self):
        return self._snapshot

    def start_observation(self, *, duration, on_event=None):
        self._snapshot = replace(
            self._snapshot, connected=True, attached=True,
            reader_active=True, suspended=False, closed=False,
        )
        if on_event is not None:
            on_event({'command': 'a103', 'progress_ms': 1000})
        return threading.Event()

    def suspend_observation(self, *, timeout=None):
        self.suspend_calls += 1
        self._snapshot = replace(
            self._snapshot, reader_active=False, suspended=True,
        )
        return None

    def resume_observation(self, *, duration, on_event=None):
        if self.resume_exception is not None:
            raise self.resume_exception
        self.resume_calls += 1
        self._snapshot = replace(
            self._snapshot, reader_active=True, suspended=False,
        )
        if on_event is not None:
            on_event({'command': 'a103', 'progress_ms': 2000})
        return threading.Event()

    def command(self, intent, *, cancel=None):
        self.commands.append(intent)
        if self.before_command_event is not None:
            self.before_command_event.set()
            self.before_command_release.wait(3)
        if self.command_exception is not None:
            raise self.command_exception
        if self.outcome_factory is not None:
            return self.outcome_factory(intent)
        return CommandOutcome(
            intent_id='intent-1',
            request_id=intent.request_id,
            kind=None,
            state=CommandState.CONFIRMED,
            transmission_possible=True,
            generation=1,
            started_at=0.0,
            finished_at=0.1,
            result={'effect': 'paused'},
            device_confirmed=True,
            durable=True,
        )

    def read_only(self, operation, *, cancel=None):
        self.read_calls += 1
        if cancel is not None and cancel.is_set():
            raise AssertionError('read should have been cancelled before call')
        return operation(self.library_session)

    def close(self, *, timeout=None):
        self.closed = True
        self._snapshot = replace(
            self._snapshot, connected=False, attached=False,
            reader_active=False, suspended=False, closed=True,
        )


def make_service(directory, *, shared=None, policy=ObservationPolicy.RESTORE_AFTER_SAFE_OUTCOME,
                 event_buffer=16):
    journal = initialize_journal(directory)
    shared = shared or FakeShared()
    config = ServiceConfig(
        device=DeviceConfig('127.0.0.1', port=12100, profile='test'),
        journal_path=journal,
        scope='test',
        observation_duration=60.0,
        observation_policy=policy,
        event_buffer=event_buffer,
        suspend_timeout=1.0,
    )
    return StreamSR11Service(config, shared_session=shared), shared, journal


class ServiceTests(unittest.TestCase):
    def test_startup_shutdown_and_single_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            status = service.status()
            self.assertEqual(status.state.value, 'running')
            self.assertTrue(status.connected)
            self.assertTrue(status.observation_active)
            self.assertFalse(status.busy)

            with tempfile.TemporaryDirectory() as other_directory:
                other, _, _ = make_service(other_directory)
                with self.assertRaises(ServiceOwnershipError):
                    other.start()

            service.shutdown()
            self.assertEqual(service.status().state.value, 'stopped')
            self.assertTrue(shared.closed)

    def test_semantic_pause_and_play_use_fresh_state_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            pause = service.pause(request_id='pause-service')
            play = service.play(request_id='play-service')

            self.assertEqual(pause.state, CommandState.CONFIRMED)
            self.assertEqual(play.state, CommandState.CONFIRMED)
            self.assertTrue(pause.observation_restored)
            self.assertTrue(play.observation_restored)
            self.assertEqual([c.request_id for c in shared.commands],
                             ['pause-service', 'play-service'])
            self.assertIsInstance(shared.commands[0], ToggleIntent)
            self.assertTrue(shared.commands[0].require_playing)
            self.assertIsInstance(shared.commands[1], ToggleIntent)
            self.assertTrue(shared.commands[1].require_paused)
            self.assertGreaterEqual(shared.suspend_calls, 2)
            self.assertGreaterEqual(shared.resume_calls, 2)

    def test_commands_map_to_typed_intents(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            service.next_track(request_id='next-service')
            service.previous_track(request_id='previous-service')
            service.seek(45000, request_id='seek-service',
                         expected_track_id=7)
            service.select_track(SelectionRequest(
                context=BrowseContext.ALL_SONGS,
                position=1,
                expected_title='Track 2',
                expected_id=2,
                fast=True,
                request_id='select-service',
            ))
            self.assertIsInstance(shared.commands[0], NextIntent)
            self.assertIsInstance(shared.commands[1], PreviousIntent)
            self.assertIsInstance(shared.commands[2], SeekIntent)
            self.assertEqual(shared.commands[2].position_ms, 45000)
            self.assertEqual(shared.commands[2].expected_track_id, 7)
            self.assertIsInstance(shared.commands[3], SelectTrackIntent)
            self.assertTrue(shared.commands[3].fast)
            self.assertFalse(shared.commands[3].context_name_verified)
            service.select_track(SelectionRequest(
                context=BrowseContext.ALBUM_TRACKS, context_name='Album',
                position=1, expected_title='Track 2', expected_id=2,
                expected_total=3, fast=True, context_name_verified=True,
                request_id='select-verified-service',
            ))
            self.assertTrue(shared.commands[4].context_name_verified)

    def test_competing_command_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            entered = threading.Event()
            release = threading.Event()
            shared.before_command_event = entered
            shared.before_command_release = release
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            result = []

            def run():
                result.append(service.pause(request_id='first'))

            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(entered.wait(1.0))
            with self.assertRaises(ServiceBusy):
                service.play(request_id='second')
            release.set()
            thread.join(3.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result[0].state, CommandState.CONFIRMED)
            self.assertEqual(len(shared.commands), 1)

    def test_rejected_fresh_precondition_restores_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.outcome_factory = lambda intent: CommandOutcome(
                intent_id='rejected-intent',
                request_id=intent.request_id,
                kind=None,
                state=CommandState.REJECTED_BEFORE_TRANSMISSION,
                transmission_possible=False,
                generation=1,
                started_at=0.0,
                finished_at=0.1,
                reason='Playing state required for this toggle',
                device_confirmed=False,
                durable=True,
            )
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            result = service.pause(request_id='stale-precondition')
            self.assertEqual(
                result.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertFalse(result.transmission_possible)
            self.assertTrue(result.observation_restored)
            self.assertEqual(shared.resume_calls, 1)

    def test_journal_lock_reports_busy_and_explicit_unavailability(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                status = service.status()
                self.assertFalse(status.journal_available)
                self.assertIsNotNone(status.last_error)
                report = service.uncertainty()
                self.assertFalse(report.available)
                self.assertIn('StoreLockedError', report.error)
            finally:
                store.close()
            self.assertIsInstance(
                service._translate(StoreLockedError('locked')),
                ServiceJournalBusy,
            )

    def test_unchanged_journal_is_read_once_and_every_change_is_seen(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            first = service.status()
            opened = []
            original = DurableUncertaintyStore.open

            def counting(store):
                opened.append(store)
                return original(store)

            with patch.object(DurableUncertaintyStore, 'open', counting):
                for _ in range(5):
                    self.assertEqual(service.status(), first)
                    self.assertTrue(service.uncertainty().available)
            self.assertEqual(opened, [])

            with DurableUncertaintyStore(journal, scope='test') as store:
                store.startup_barrier()
                store.record_before_transmission(TransmissionRecord(
                    intent_id='sent', kind=CommandKind.PLAYBACK_WRITE,
                    description='toggle', generation=1, recorded_wall=1.0,
                    request_id='sent',
                ))
                # A command still owns the journal: never an old answer.
                self.assertFalse(service.uncertainty().available)
            self.assertTrue(service.status().blocking_uncertainty)
            self.assertEqual(
                [item.request_id for item in service.uncertainty().blocking],
                ['sent'],
            )
            os.chmod(journal, 0o644)
            self.assertFalse(service.status().journal_available)

    def test_duplicate_request_is_translated_and_observation_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.command_exception = DuplicateIntentError('already submitted')
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            with self.assertRaises(DuplicateRequestError):
                service.pause(request_id='duplicate')
            self.assertTrue(service.status().observation_suspended is False)
            self.assertGreaterEqual(shared.resume_calls, 1)

    def test_uncertain_outcome_is_not_automatically_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.outcome_factory = lambda intent: CommandOutcome(
                intent_id='uncertain-intent',
                request_id=intent.request_id,
                kind=None,
                state=CommandState.UNCERTAIN,
                transmission_possible=True,
                generation=1,
                started_at=0.0,
                finished_at=0.1,
                reason='confirmation failed',
                device_confirmed=False,
                durable=True,
            )
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            result = service.pause(request_id='uncertain')
            self.assertEqual(result.state, CommandState.UNCERTAIN)
            self.assertFalse(result.observation_restored)
            self.assertTrue(service.status().observation_suspended)
            self.assertEqual(shared.resume_calls, 0)

    def test_uncertainty_blocked_and_connection_loss_before_transmission(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            shared.command_exception = SharedSessionBlocked('blocked')
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            with self.assertRaises(ServiceUncertaintyBlocked):
                service.pause(request_id='blocked')
            self.assertFalse(service.status().observation_suspended)

            shared.command_exception = ConnectionError('connection lost')
            with self.assertRaises(ServiceUnavailable):
                service.pause(request_id='lost')

    def test_event_subscription_bounded_and_closable(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, _ = make_service(directory, event_buffer=1)
            subscription = service.subscribe(max_buffer=1)
            service.start()
            self.addCleanup(service.shutdown)
            self.assertGreaterEqual(subscription.dropped, 1)
            event = subscription.next(timeout=1.0)
            self.assertIn(event.kind.value, ('service', 'connection'))
            subscription.close()
            with self.assertRaises(SubscriptionClosed):
                subscription.next(timeout=0.1)

    def test_slow_consumer_drops_oldest_event(self):
        with tempfile.TemporaryDirectory() as directory:
            service, _, _ = make_service(directory, event_buffer=1)
            subscription = service.subscribe(max_buffer=1)
            service.start()
            self.addCleanup(service.shutdown)
            for index in range(5):
                service._publish(service_event_kind(), {'index': index})
            self.assertGreaterEqual(subscription.dropped, 4)
            event = subscription.next(timeout=1.0)
            self.assertIn('index', event.data)
            subscription.close()

    def test_command_outcome_lookup_reads_journal_without_device_contact(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, journal = make_service(directory)
            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                store.record_before_transmission(TransmissionRecord(
                    intent_id='intent-lookup',
                    kind=CommandKind.PLAYBACK_WRITE,
                    description='toggle',
                    generation=1,
                    recorded_wall=1000.0,
                    request_id='lookup-1',
                ))
                ledger = store.load_ledger()
                confirmed = ledger.mark_confirmed('intent-lookup')
                confirmed = ledger.mark_durable('intent-lookup')
                store.record_outcome(confirmed)
            finally:
                store.close()

            outcome = service.command_outcome('lookup-1')
            self.assertIsNotNone(outcome)
            self.assertEqual(outcome.request_id, 'lookup-1')
            self.assertEqual(outcome.intent_id, 'intent-lookup')
            self.assertEqual(outcome.description, 'toggle')
            self.assertEqual(outcome.state, CommandState.CONFIRMED)
            self.assertTrue(outcome.transmission_possible)
            self.assertTrue(outcome.device_confirmed)
            self.assertTrue(outcome.durable)
            self.assertFalse(outcome.pending_commit)
            self.assertIsNone(service.command_outcome('unknown-request'))
            self.assertEqual(shared.commands, [])
            with self.assertRaises(ValueError):
                service.command_outcome('')

    def test_command_outcome_and_status_survive_slow_event_buffer(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory, event_buffer=1)
            subscription = service.subscribe(max_buffer=1)
            service.start()
            self.addCleanup(service.shutdown)
            result = service.pause(request_id='slow-events')
            self.assertEqual(result.state, CommandState.CONFIRMED)
            self.assertIs(service.last_command, result)
            status = service.status()
            self.assertEqual(status.state.value, 'running')
            self.assertTrue(status.connected)
            self.assertFalse(status.blocking_uncertainty)
            self.assertGreaterEqual(subscription.dropped, 1)
            uncertainty = service.uncertainty()
            self.assertTrue(uncertainty.available)
            self.assertEqual(uncertainty.blocking, ())
            subscription.close()

    def test_event_sequence_and_connection_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory, event_buffer=64)
            subscription = service.subscribe(max_buffer=64)
            service.start()
            self.addCleanup(service.shutdown)
            service.pause(request_id='event-order')
            events = []
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    events.append(subscription.next(timeout=0.05))
                except EventTimeout:
                    break
            sequences = [event.sequence for event in events]
            self.assertEqual(sequences, sorted(sequences))
            kinds = [event.kind.value for event in events]
            self.assertIn('service', kinds)
            self.assertIn('connection', kinds)
            self.assertIn('command', kinds)
            command_events = [e for e in events if e.kind.value == 'command']
            self.assertTrue(command_events)
            self.assertEqual(command_events[-1].data['state'], 'confirmed')
            subscription.close()

    def test_library_retrieval_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            service.start()
            self.addCleanup(service.shutdown)
            result = service.library_all_songs()
            self.assertTrue(result.complete)
            self.assertEqual(result.retrieved_count, 1)
            self.assertTrue(result.observation_restored)
            self.assertGreaterEqual(shared.read_calls, 1)

            cancel = threading.Event()
            cancel.set()
            cancelled = service.library(
                LibraryRequest(LibraryKind.ALL_SONGS), cancel=cancel,
            )
            self.assertTrue(cancelled.cancelled)
            self.assertFalse(cancelled.complete)
            self.assertEqual(cancelled.retrieved_count, 0)

    def test_library_busy_while_command_active(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = FakeShared()
            entered = threading.Event()
            release = threading.Event()
            shared.before_command_event = entered
            shared.before_command_release = release
            service, shared, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            thread = threading.Thread(
                target=lambda: service.pause(request_id='busy-command'),
            )
            thread.start()
            self.assertTrue(entered.wait(1.0))
            with self.assertRaises(ServiceBusy):
                service.library_all_songs()
            release.set()
            thread.join(3.0)

    def test_observation_freshness_is_not_promoted_by_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            clock_value = [0.0]
            store = PlaybackObservationStore(clock=lambda: clock_value[0])
            shared = FakeShared(observation_store=store)
            service, _, _ = make_service(directory, shared=shared)
            service.start()
            self.addCleanup(service.shutdown)
            store.mark_connected(1, now=0.0)
            store.observe_status({
                'work_mode': 'LOCAL',
                'state': 0,
                'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track 1'},
            }, now=0.0, generation=1)
            clock_value[0] = 6.0
            store.observe_progress(1000, now=6.0, generation=1)
            now_playing = service.now_playing()
            self.assertEqual(now_playing.track_freshness, 'stale')
            self.assertEqual(now_playing.state_freshness, 'stale')
            self.assertEqual(now_playing.progress_freshness, 'fresh')

    def test_not_running_and_shutdown_release(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            with self.assertRaises(ServiceNotRunning):
                service.pause(request_id='not-running')
            service.start()
            service.shutdown()
            self.assertEqual(service.status().state.value, 'stopped')
            self.assertTrue(shared.closed)


PRIOR = {
    'work_mode': 'LOCAL',
    'state': 0,
    'song': {
        'id': 700000017, 'pos_id': 1, 'song_name': 'Prior',
        'song_artist_name': 'Artist', 'song_duration_time': 200000,
    },
}
TARGET_FULL = {
    'work_mode': 'LOCAL',
    'state': 2,
    'song': {
        'id': 643, 'pos_id': 2, 'song_name': '"8260"',
        'song_artist_name': 'Max Orwin', 'song_duration_time': 344000,
    },
}
ALBUM_ROWS = [
    {'id': 640 + index, 'title': ('"8260"' if index == 0 else f'Track {index}'),
     'artist': 'Max Orwin'}
    for index in range(8)
]
ALL_ROWS = [
    {'id': 642, 'title': 'Other', 'artist': 'Artist'},
    {'id': 643, 'title': '"8260"', 'artist': 'Max Orwin'},
    {'id': 644, 'title': 'Track 3', 'artist': 'Max Orwin'},
    {'id': 645, 'title': 'Track 4', 'artist': 'Max Orwin'},
    {'id': 646, 'title': 'Track 5', 'artist': 'Max Orwin'},
    {'id': 647, 'title': 'Track 6', 'artist': 'Max Orwin'},
]


class ServiceIntegrationLoopbackTests(unittest.TestCase):
    def test_complete_public_service_workflow_one_connection(self):
        commands = []
        writes = []
        progress = [1000]

        def handler(conn, _commands):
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

            def send(command, payload=b''):
                try:
                    send_frame(conn, command, payload)
                except OSError:
                    return False
                return True

            frame = next_message()
            assert frame is not None and frame.command == '0599'
            commands.append(frame.encode().decode())
            if not send('a599', b'0301'):
                return
            frame = next_message()
            assert frame is not None and frame.command == '0202'
            commands.append(frame.encode().decode())
            if not send('a202', json.dumps(PRIOR).encode()):
                return
            if not send('a103', b'000003e8'):
                return
            conn.settimeout(0.05)
            while True:
                try:
                    frame = next_message()
                except socket.timeout:
                    progress[0] += 1000
                    if not send('a103', f'{progress[0]:08x}'.encode()):
                        return
                    continue
                if frame is None:
                    return
                raw = frame.encode().decode()
                commands.append(raw)
                if frame.command == '0413':
                    offset = int(frame.payload[:4], 16)
                    rows = ALBUM_ROWS[offset:offset + 6]
                    if not send(
                        'a413',
                        f'{len(ALBUM_ROWS):04x}'.encode() + json.dumps(rows).encode(),
                    ):
                        return
                elif frame.command == '0408':
                    if not send(
                        'a408',
                        b'0001' + json.dumps([{
                            'fileName': 'udisk1',
                            'filePath': '/tmp/udisk1',
                            'isDir': True,
                        }]).encode(),
                    ):
                        return
                elif frame.command == '0202':
                    if not send('a202', json.dumps(PRIOR).encode()):
                        return
                elif frame.command == '0401':
                    if not send(
                        'a401',
                        b'0ba3' + json.dumps(ALL_ROWS).encode(),
                    ):
                        return
                elif frame.command == '0100':
                    writes.append(raw)
                    if not send('a202', json.dumps(TARGET_FULL).encode()):
                        return
                    if not send('a202', json.dumps({'state': 1}).encode()):
                        return
                    if not send('a202', json.dumps({'state': 0}).encode()):
                        return
                    if not send('a103', b'00000000'):
                        return
                    if not send('a103', b'000003e8'):
                        return

        with Loopback(handler) as loopback:
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                config = ServiceConfig(
                    device=DeviceConfig('127.0.0.1', port=loopback.port),
                    journal_path=journal,
                    scope='test',
                    observation_duration=30.0,
                    event_buffer=256,
                )
                service = StreamSR11Service(
                    config,
                    session_factory=local_session_factory(
                        '127.0.0.1', timeout=1.0, port=loopback.port,
                    ),
                )
                subscription = service.subscribe(max_buffer=256)
                service.start()
                self.addCleanup(service.shutdown)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if service.status().observation_active:
                        break
                    time.sleep(0.01)
                time.sleep(0.1)
                initial = service.now_playing()
                generation = service.status().generation
                self.assertEqual(initial.track_id, 700000017)

                library = service.library_album_tracks('8260')
                self.assertTrue(library.complete)
                self.assertEqual(library.retrieved_count, 8)
                self.assertEqual(library.pages, 2)
                self.assertTrue(library.observation_restored)
                self.assertIn(643, {row.id for row in library.rows})

                result = service.select_track(SelectionRequest(
                    context=BrowseContext.ALL_SONGS,
                    position=1,
                    expected_title='"8260"',
                    expected_id=643,
                    expected_total=2979,
                    fast=True,
                    fallback_to_full=False,
                    reject_current_track=True,
                    request_id='service-loopback-8260',
                ))
                self.assertEqual(result.state, CommandState.CONFIRMED)
                self.assertTrue(result.device_confirmed)
                self.assertTrue(result.durable)
                self.assertTrue(result.observation_restored)
                self.assertEqual(result.generation, generation)

                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if (service.now_playing().track_id == 643
                            and service.now_playing().progress_ms):
                        break
                    time.sleep(0.01)
                final = service.now_playing()
                self.assertEqual(final.track_id, 643)
                self.assertEqual(final.state, 0)
                self.assertGreater(final.progress_ms, 0)
                self.assertTrue(service.status().observation_active)
                self.assertFalse(service.status().observation_suspended)

                events = []
                deadline = time.monotonic() + 0.3
                while time.monotonic() < deadline:
                    try:
                        events.append(subscription.next(timeout=0.05))
                    except EventTimeout:
                        break
                kinds = [event.kind.value for event in events]
                self.assertIn('command', kinds)
                self.assertIn('playback', kinds)
                self.assertEqual(
                    [e.sequence for e in events], sorted(e.sequence for e in events),
                )
                self.assertTrue(any(
                    e.kind.value == 'command'
                    and e.data.get('state') == 'confirmed'
                    for e in events
                ))
                subscription.close()
                service.shutdown()
                self.assertEqual(service.status().state.value, 'stopped')

                store = DurableUncertaintyStore(journal, scope='test')
                store.open()
                try:
                    ledger = store.load_ledger()
                    intent = next(
                        i for i in ledger.snapshot()
                        if i.request_id == 'service-loopback-8260'
                    )
                    self.assertEqual(intent.state.value, 'confirmed')
                    self.assertTrue(intent.durable)
                    self.assertFalse(store.has_pending_commit)
                    self.assertFalse(ledger.has_blocking_uncertainty())
                    contact = []

                    def forbidden():
                        contact.append(1)
                        raise AssertionError('duplicate check contacted device')

                    dup = CommandCoordinator.from_store(
                        ConnectionSupervisor(
                            forbidden, max_attempts=1, initial_backoff=0,
                        ),
                        store,
                        observation=PlaybackObservationStore(),
                    )
                    try:
                        with self.assertRaises(DuplicateIntentError):
                            dup.submit(ToggleIntent(request_id='service-loopback-8260'))
                        self.assertEqual(contact, [])
                    finally:
                        dup.close()
                finally:
                    store.close()
                reopened = DurableUncertaintyStore(journal, scope='test')
                reopened.open()
                try:
                    self.assertGreater(reopened.revision, 0)
                finally:
                    reopened.close()

        self.assertEqual(commands.count('0599000c0000'), 1)
        self.assertEqual(commands.count('040800100000mnt/'), 1)
        self.assertEqual(commands.count('0413001000008260'), 1)
        self.assertEqual(commands.count('0413001000068260'), 1)
        self.assertEqual(commands.count('0401000c0000'), 1)
        self.assertEqual(sum(1 for c in commands if c.startswith('0201')), 0)
        self.assertEqual(writes, ['0100001000010001'])
        self.assertIn('040800100000mnt/', commands)
        self.assertIn('0413001000008260', commands)
        self.assertIn('0413001000068260', commands)
        self.assertIn('0401000c0000', commands)
        page_index = commands.index('0401000c0000')
        self.assertIn('02020008', commands[page_index + 1:])
        self.assertLess(page_index, commands.index('0100001000010001'))


class ServiceLoopbackTests(unittest.TestCase):
    def test_service_pause_restores_observation_on_one_connection(self):
        writes = []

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
                    send_frame(conn, 'a202', json.dumps({'state': 1}).encode())

        with Loopback(handler) as loopback:
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                config = ServiceConfig(
                    device=DeviceConfig('127.0.0.1', port=loopback.port),
                    journal_path=journal,
                    scope='test',
                    observation_duration=30.0,
                    event_buffer=16,
                )
                service = StreamSR11Service(
                    config,
                    session_factory=local_session_factory(
                        '127.0.0.1', timeout=1.0, port=loopback.port,
                    ),
                )
                service.start()
                self.addCleanup(service.shutdown)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if service.status().observation_active:
                        break
                    time.sleep(0.01)
                time.sleep(0.1)
                result = service.pause(request_id='service-loopback')
                self.assertEqual(result.state, CommandState.CONFIRMED)
                self.assertTrue(result.observation_restored)
                self.assertEqual(writes, ['0201000c0000'])
                self.assertEqual(loopback.commands.count('0599'), 1)
                self.assertEqual(loopback.commands.count('0201'), 1)
                self.assertEqual(service.now_playing().state, 1)
                self.assertFalse(service.status().observation_suspended)
                service.shutdown()

        self.assertEqual(loopback.commands.count('0599'), 1)
        self.assertEqual(loopback.commands.count('0201'), 1)


    def test_library_read_borrows_same_connection_without_write(self):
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
                if frame.command == '0401':
                    payload = b'0001' + json.dumps([
                        {'id': 1, 'title': 'Track 1', 'artist': 'Artist'},
                    ]).encode()
                    send_frame(conn, 'a401', payload)
                elif frame.command == '0202':
                    send_frame(conn, 'a202', json.dumps(PLAYING).encode())

        with Loopback(handler) as loopback:
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                config = ServiceConfig(
                    device=DeviceConfig('127.0.0.1', port=loopback.port),
                    journal_path=journal,
                    scope='test',
                    observation_duration=30.0,
                    event_buffer=16,
                )
                service = StreamSR11Service(
                    config,
                    session_factory=local_session_factory(
                        '127.0.0.1', timeout=1.0, port=loopback.port,
                    ),
                )
                service.start()
                self.addCleanup(service.shutdown)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if service.status().observation_active:
                        break
                    time.sleep(0.01)
                result = service.library_all_songs()
                self.assertTrue(result.complete)
                self.assertEqual(result.retrieved_count, 1)
                self.assertTrue(result.observation_restored)
                self.assertEqual(loopback.commands.count('0599'), 1)
                self.assertEqual(loopback.commands.count('0401'), 1)
                self.assertEqual(loopback.commands.count('0201'), 0)
                service.shutdown()

        self.assertEqual(loopback.commands.count('0599'), 1)
        self.assertEqual(loopback.commands.count('0201'), 0)


class WarmStorageSession:
    def __init__(self, result=None, error=None):
        self.result = result or {
            "ready": True,
            "readiness_path": "cold-settings-initialised",
            "settings_skipped": False,
            "checks_after_settings": 2,
            "total_seconds": 0.25,
        }
        self.error = error
        self.calls = []

    def ensure_ready(self, *, readiness_timeout=20.0, poll_interval=0.5):
        self.calls.append({
            "readiness_timeout": readiness_timeout,
            "poll_interval": poll_interval,
        })
        if self.error is not None:
            raise self.error
        return dict(self.result)


class WarmStorageTests(unittest.TestCase):
    def test_warm_storage_restores_observation_without_command(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            session = WarmStorageSession()
            shared.library_session = session
            service.start()
            result = service.warm_storage(readiness_timeout=7.0)
            self.assertTrue(result["ready"])
            self.assertEqual(result["readiness_path"], "cold-settings-initialised")
            self.assertTrue(result["observation_restored"])
            self.assertEqual(shared.suspend_calls, 1)
            self.assertEqual(shared.resume_calls, 1)
            self.assertEqual(shared.read_calls, 1)
            self.assertEqual(shared.commands, [])
            self.assertEqual(session.calls[0]["readiness_timeout"], 7.0)
            service.shutdown()

    def test_warm_storage_requires_running_service(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            shared.library_session = WarmStorageSession()
            with self.assertRaises(ServiceNotRunning):
                service.warm_storage()

    def test_warm_storage_unavailable_when_disconnected(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            shared.library_session = WarmStorageSession()
            service.start()
            shared._snapshot = replace(
                shared._snapshot, connected=False, attached=False,
            )
            with self.assertRaises(ServiceUnavailable):
                service.warm_storage()
            service.shutdown()

    def test_warm_storage_failure_restores_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            shared.library_session = WarmStorageSession(
                error=TimeoutError("udisk1 not available"),
            )
            service.start()
            with self.assertRaises(ServiceUnavailable):
                service.warm_storage()
            self.assertEqual(shared.suspend_calls, 1)
            self.assertEqual(shared.resume_calls, 1)
            self.assertEqual(shared.commands, [])
            service.shutdown()

    def test_warm_storage_rejects_invalid_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            service, shared, _ = make_service(directory)
            shared.library_session = WarmStorageSession()
            service.start()
            with self.assertRaises(ValueError):
                service.warm_storage(readiness_timeout=0)
            service.shutdown()


def service_event_kind():
    from streamsr11.service import EventKind
    return EventKind.SERVICE


if __name__ == '__main__':
    unittest.main()
