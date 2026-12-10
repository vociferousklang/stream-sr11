import json
import socket
import threading
import unittest
from dataclasses import dataclass, field
from typing import Optional

from streamsr11.connection import ConnectionSupervisor, local_session_factory
from streamsr11.coordinator import (
    CommandCoordinator,
    CommandState,
    DuplicateIntentError,
    NextIntent,
    PreviousIntent,
    SeekIntent,
    SelectTrackIntent,
    ToggleIntent,
)
from streamsr11.library import BrowseContext
from streamsr11.protocol import Frame, FrameDecoder
from streamsr11.uncertainty import (
    CommandUncertaintyLedger,
    IntentState,
    ReconciliationDecision,
    UncertaintyPersistence,
    UncertaintyPersistenceError,
)


IDENTITY = 'a599000c0301'
STATUS = {
    'work_mode': 'LOCAL',
    'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track'},
    'state': 0,
}
SELECTION_RESULT = {
    'context': 'all_songs',
    'reported_song': {'id': 1, 'pos_id': 1, 'song_name': 'Track'},
    'confirmation_state': 0,
    'progress_ms': [0, 1000],
}
TOGGLE_RESULT = {
    'action': 'toggle',
    'observed': {
        'status': {'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track'}, 'state': 1},
        'progress_ms': 1000,
    },
}


class FakeClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


@dataclass
class Behavior:
    result: dict = field(default_factory=lambda: dict(TOGGLE_RESULT))
    status_result: dict = field(default_factory=lambda: dict(STATUS))
    factory_exception: Optional[BaseException] = None
    pre_method_exception: Optional[BaseException] = None
    send_exception: Optional[BaseException] = None
    confirmation_exception: Optional[BaseException] = None
    before_hook_event: Optional[threading.Event] = None
    before_hook_release: Optional[threading.Event] = None
    after_send_event: Optional[threading.Event] = None
    after_send_release: Optional[threading.Event] = None


class FakeSession:
    def __init__(self, factory, behavior):
        self.factory = factory
        self.behavior = behavior
        self.identity = IDENTITY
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

    def _run(self, command, result, method):
        self.factory.method_calls.append(command)
        self.factory.named_calls.append(method)
        b = self.behavior
        if b.pre_method_exception is not None:
            raise b.pre_method_exception
        if b.before_hook_event is not None:
            b.before_hook_event.set()
            b.before_hook_release.wait(3)
        if self.write_observer is not None:
            self.write_observer('before_send', Frame(command, b'0000'))
        if b.send_exception is not None:
            raise b.send_exception
        self.factory.events.append(('sent', command))
        if self.write_observer is not None:
            self.write_observer('after_send', Frame(command, b'0000'))
        if b.after_send_event is not None:
            b.after_send_event.set()
            b.after_send_release.wait(3)
        if b.confirmation_exception is not None:
            raise b.confirmation_exception
        return b.result

    def play_all(self, position, expected_title, **kwargs):
        return self._run('0100', self.behavior.result, 'play_all')

    def play_artist(self, artist, position, expected_title, **kwargs):
        return self._run('0100', self.behavior.result, 'play_artist')

    def play_album(self, album, position, expected_title, **kwargs):
        return self._run('0100', self.behavior.result, 'play_album')

    def play_genre(self, genre, position, expected_title, **kwargs):
        return self._run('0100', self.behavior.result, 'play_genre')

    def toggle(self):
        return self._run('0201', self.behavior.result, 'toggle')

    def next_track(self):
        return self._run('0201', self.behavior.result, 'next_track')

    def previous_track(self):
        return self._run('0201', self.behavior.result, 'previous_track')

    def seek(self, position_ms, **kwargs):
        self.factory.seek_kwargs = kwargs
        return self._run('0103', self.behavior.result, 'seek')

    def status(self):
        if self.behavior.pre_method_exception is not None:
            raise self.behavior.pre_method_exception
        return self.behavior.status_result


class FakeFactory:
    def __init__(self, behaviors):
        self.behaviors = list(behaviors)
        self.calls = 0
        self.entered = 0
        self.exited = 0
        self.live = []
        self.method_calls = []
        self.named_calls = []
        self.events = []

    def __call__(self):
        if not self.behaviors:
            raise AssertionError('unexpected connection')
        behavior = self.behaviors.pop(0)
        self.calls += 1
        if behavior.factory_exception is not None:
            raise behavior.factory_exception
        return FakeSession(self, behavior)


class RecordingPersistence(UncertaintyPersistence):
    def __init__(self, *, fail_before=False):
        self.fail_before = fail_before
        self.records = []
        self.outcomes = []
        self.events = []

    def record_before_transmission(self, record, *, expected_revision=None):
        self.events.append(('record_before', record.intent_id))
        if self.fail_before:
            raise UncertaintyPersistenceError('durable store unavailable')
        self.records.append(record)

    def record_outcome(self, intent, *, expected_revision=None):
        self.outcomes.append(intent)


class CoordinatorTests(unittest.TestCase):
    def make(self, behaviors, *, persistence=None, on_state=None):
        self.clock = FakeClock()
        self.wall = FakeClock(1000.0)
        self.factory = FakeFactory(behaviors)
        self.supervisor = ConnectionSupervisor(
            self.factory, clock=self.clock, initial_backoff=0, max_attempts=1,
        )
        counter = iter(range(1, 200))
        self.ids = lambda: f'intent-{next(counter)}'
        self.persistence = persistence or RecordingPersistence()
        self.coordinator = CommandCoordinator(
            self.supervisor, clock=self.clock, wall_clock=self.wall,
            id_factory=self.ids, persistence=self.persistence,
            on_state=on_state,
        )
        return self.coordinator

    def test_successful_selection_confirms_and_updates_observation(self):
        states = []
        coordinator = self.make([Behavior(result=dict(SELECTION_RESULT))],
                                on_state=lambda outcome: states.append(outcome.state))
        outcome = coordinator.submit(SelectTrackIntent(
            context=BrowseContext.ALL_SONGS, position=1, expected_title='Track',
        ))
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        self.assertTrue(outcome.transmission_possible)
        self.assertEqual(outcome.result['reported_song']['id'], 1)
        self.assertEqual(self.factory.method_calls, ['0100'])
        self.assertEqual(self.factory.entered, 1)
        self.assertEqual(self.factory.exited, 1)
        self.assertEqual(self.persistence.records[0].intent_id, outcome.intent_id)
        self.assertEqual(self.persistence.outcomes[-1].state, IntentState.CONFIRMED)
        self.assertEqual(coordinator.ledger.snapshot()[0].state, IntentState.CONFIRMED)
        self.assertEqual(self.factory.live, [])
        observation = coordinator.observation.snapshot()
        self.assertEqual(observation.track_id, 1)
        self.assertEqual(observation.state, 0)
        self.assertFalse(observation.connected)
        self.assertEqual(observation.track_freshness.value, 'stale')
        for state in (CommandState.VALIDATION_PENDING,
                      CommandState.TRANSMISSION_POSSIBLE,
                      CommandState.AWAITING_CONFIRMATION,
                      CommandState.CONFIRMED):
            self.assertIn(state, states)

    def test_successful_controls_use_one_command_write(self):
        for intent, command in (
            (ToggleIntent(), '0201'),
            (NextIntent(), '0201'),
            (PreviousIntent(), '0201'),
            (SeekIntent(45000), '0103'),
        ):
            with self.subTest(intent=type(intent).__name__):
                coordinator = self.make([Behavior(result=dict(TOGGLE_RESULT))])
                outcome = coordinator.submit(intent)
                self.assertEqual(outcome.state, CommandState.CONFIRMED)
                self.assertEqual(self.factory.method_calls, [command])

    def test_seek_passes_the_expected_track_only_when_given(self):
        for intent, kwargs in (
            (SeekIntent(45000), {}),
            (SeekIntent(45000, expected_track_id=7), {'expected_track_id': 7}),
        ):
            with self.subTest(kwargs=kwargs):
                self.make([Behavior(result=dict(TOGGLE_RESULT))]).submit(intent)
                self.assertEqual(self.factory.seek_kwargs, kwargs)

    def test_all_selection_contexts_dispatch_to_the_matching_method(self):
        for context, name, method in (
            (BrowseContext.ALL_SONGS, None, 'play_all'),
            (BrowseContext.ARTIST_TRACKS, 'Artist', 'play_artist'),
            (BrowseContext.ALBUM_TRACKS, 'Album', 'play_album'),
            (BrowseContext.GENRE_TRACKS, 'Genre', 'play_genre'),
        ):
            with self.subTest(context=context.value):
                coordinator = self.make([Behavior(result=dict(SELECTION_RESULT))])
                outcome = coordinator.submit(SelectTrackIntent(
                    context=context, context_name=name, position=1,
                    expected_title='Track',
                ))
                self.assertEqual(outcome.state, CommandState.CONFIRMED)
                self.assertEqual(self.factory.named_calls, [method])
                self.assertEqual(self.factory.method_calls, ['0100'])

    def test_verified_album_name_is_passed_to_album_selection_only(self):
        seen = []

        class Session:
            def play_album(self, *args, **kwargs):
                seen.append(kwargs)

            def play_all(self, *args, **kwargs):
                seen.append(kwargs)

        coordinator = self.make([])
        album = SelectTrackIntent(
            context=BrowseContext.ALBUM_TRACKS, context_name='Album', position=1,
            expected_title='Track', expected_id=2, expected_total=3, fast=True,
            context_name_verified=True,
        )
        coordinator._invoke(Session(), album)
        coordinator._invoke(Session(), SelectTrackIntent(
            context=BrowseContext.ALL_SONGS, position=1, expected_title='Track',
        ))
        self.assertTrue(seen[0]['context_name_verified'])
        self.assertNotIn('context_name_verified', seen[1])

    def test_verified_album_name_needs_fast_album_selection_with_total(self):
        valid = dict(
            context=BrowseContext.ALBUM_TRACKS, context_name='Album', position=1,
            expected_title='Track', expected_id=2, expected_total=3, fast=True,
            context_name_verified=True,
        )
        for bad in ({'fast': False}, {'expected_total': None},
                    {'context': BrowseContext.GENRE_TRACKS},
                    {'context_name_verified': 1}):
            with self.subTest(**bad):
                outcome = self.make([]).submit(SelectTrackIntent(**{**valid, **bad}))
                self.assertEqual(outcome.state,
                                 CommandState.REJECTED_BEFORE_TRANSMISSION)
                self.assertEqual(self.factory.calls, 0)

    def test_validation_rejection_never_connects(self):
        coordinator = self.make([])
        outcome = coordinator.submit(SelectTrackIntent(
            context=BrowseContext.ALL_SONGS, position=1, expected_title='Track',
            fast=True,
        ))
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertFalse(outcome.transmission_possible)
        self.assertEqual(self.factory.calls, 0)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)

    def test_local_validation_rejection_before_write(self):
        coordinator = self.make([Behavior(pre_method_exception=ValueError('bad status'))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertFalse(outcome.transmission_possible)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)
        self.assertEqual(self.factory.events, [])

    def test_connection_failure_before_transmission_is_definite(self):
        coordinator = self.make([Behavior(factory_exception=ConnectionRefusedError('no'))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertFalse(outcome.transmission_possible)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)
        self.assertEqual(self.factory.method_calls, [])

    def test_duplicate_request_id_never_writes_twice(self):
        coordinator = self.make([Behavior()])
        first = coordinator.submit(ToggleIntent(request_id='same'))
        self.assertEqual(first.state, CommandState.CONFIRMED)
        with self.assertRaises(DuplicateIntentError):
            coordinator.submit(ToggleIntent(request_id='same'))
        self.assertEqual(self.factory.calls, 1)
        self.assertEqual(len(coordinator.ledger.snapshot()), 1)

    def test_concurrent_submission_is_rejected_without_second_connection(self):
        entered = threading.Event()
        release = threading.Event()
        behavior = Behavior(
            result=dict(TOGGLE_RESULT), before_hook_event=entered,
            before_hook_release=release,
        )
        coordinator = self.make([behavior])
        result = []
        thread = threading.Thread(target=lambda: result.append(coordinator.submit(ToggleIntent())))
        thread.start()
        self.assertTrue(entered.wait(2))
        from streamsr11.coordinator import CoordinatorBusy
        with self.assertRaises(CoordinatorBusy):
            coordinator.submit(NextIntent())
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0].state, CommandState.CONFIRMED)
        self.assertEqual(self.factory.calls, 1)

    def test_send_failure_after_boundary_is_uncertain_and_blocks_replay(self):
        coordinator = self.make([Behavior(send_exception=OSError('partial send'))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.UNCERTAIN)
        self.assertTrue(outcome.transmission_possible)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.UNCERTAIN)
        self.assertEqual(self.factory.live, [])
        calls = self.factory.calls
        rejected = coordinator.submit(NextIntent())
        self.assertEqual(rejected.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertEqual(self.factory.calls, calls)
        self.assertIn('uncertain', rejected.reason)

    def test_confirmation_timeout_is_uncertain(self):
        coordinator = self.make([Behavior(confirmation_exception=TimeoutError('timeout'))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.UNCERTAIN)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.UNCERTAIN)

    def test_unexpected_closure_after_send_is_uncertain(self):
        coordinator = self.make([Behavior(confirmation_exception=ConnectionError('closed'))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.UNCERTAIN)
        self.assertTrue(outcome.transmission_possible)

    def test_cancellation_before_transmission_is_definite(self):
        entered = threading.Event()
        release = threading.Event()
        behavior = Behavior(
            result=dict(TOGGLE_RESULT), before_hook_event=entered,
            before_hook_release=release,
        )
        coordinator = self.make([behavior])
        result = []
        thread = threading.Thread(target=lambda: result.append(coordinator.submit(ToggleIntent())))
        thread.start()
        self.assertTrue(entered.wait(2))
        coordinator.cancel()
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0].state, CommandState.CANCELLED_BEFORE_TRANSMISSION)
        self.assertEqual(self.factory.events, [])
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)

    def test_cancellation_after_transmission_preserves_uncertainty(self):
        sent = threading.Event()
        release = threading.Event()
        behavior = Behavior(
            result=dict(TOGGLE_RESULT), after_send_event=sent,
            after_send_release=release,
            confirmation_exception=ConnectionError('closed after send'),
        )
        coordinator = self.make([behavior])
        result = []
        thread = threading.Thread(target=lambda: result.append(coordinator.submit(ToggleIntent())))
        thread.start()
        self.assertTrue(sent.wait(2))
        coordinator.cancel()
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0].state, CommandState.UNCERTAIN)
        self.assertEqual(self.coordinator.ledger.snapshot()[0].state,
                         IntentState.UNCERTAIN)

    def test_explicit_reconciliation_allows_a_new_intent(self):
        coordinator = self.make([
            Behavior(send_exception=OSError('connection lost')),
            Behavior(result=dict(TOGGLE_RESULT)),
        ])
        uncertain = coordinator.submit(ToggleIntent())
        self.assertEqual(uncertain.state, CommandState.UNCERTAIN)
        reconciled = coordinator.reconcile(
            uncertain.intent_id, ReconciliationDecision.NO_EFFECT_OBSERVED,
            note='operator confirmed no change',
        )
        self.assertEqual(reconciled.state, CommandState.RECONCILED)
        self.assertEqual(coordinator.ledger.snapshot()[0].state,
                         IntentState.RECONCILED)
        next_outcome = coordinator.submit(NextIntent())
        self.assertEqual(next_outcome.state, CommandState.CONFIRMED)
        self.assertEqual(self.factory.calls, 2)

    def test_restored_uncertainty_blocks_a_new_coordinator(self):
        coordinator = self.make([Behavior(send_exception=OSError('connection lost'))])
        uncertain = coordinator.submit(ToggleIntent())
        self.assertEqual(uncertain.state, CommandState.UNCERTAIN)
        payload = coordinator.ledger.export_state()

        restored_ledger = CommandUncertaintyLedger.restore_state(
            payload, clock=self.clock, wall_clock=self.wall,
        )
        factory = FakeFactory([])
        supervisor = ConnectionSupervisor(factory, clock=self.clock,
                                          initial_backoff=0, max_attempts=1)
        restored = CommandCoordinator(
            supervisor, ledger=restored_ledger, clock=self.clock,
            wall_clock=self.wall, id_factory=self.ids,
        )
        outcome = restored.submit(NextIntent())
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertEqual(factory.calls, 0)
        self.assertEqual(restored.ledger.snapshot()[0].state, IntentState.UNCERTAIN)

    def test_read_only_refresh_is_available_while_uncertain(self):
        coordinator = self.make([
            Behavior(send_exception=OSError('connection lost')),
            Behavior(status_result=dict(STATUS)),
        ])
        uncertain = coordinator.submit(ToggleIntent())
        self.assertEqual(uncertain.state, CommandState.UNCERTAIN)
        status = coordinator.refresh_status()
        self.assertEqual(status['song']['id'], 1)
        self.assertEqual(self.factory.calls, 2)
        self.assertEqual(coordinator.observation.snapshot().track_id, 1)
        self.assertFalse(coordinator.observation.snapshot().connected)
        self.assertEqual(coordinator.ledger.snapshot()[0].state, IntentState.UNCERTAIN)

    def test_persistence_failure_before_send_prevents_transmission(self):
        persistence = RecordingPersistence(fail_before=True)
        coordinator = self.make([Behavior()], persistence=persistence)
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertFalse(outcome.transmission_possible)
        self.assertIn('durable', outcome.reason)
        self.assertIn('durable', outcome.persistence_error)
        self.assertEqual(self.factory.events, [])
        self.assertEqual(coordinator.ledger.snapshot()[0].state,
                         IntentState.REJECTED_BEFORE_SEND)

    def test_persistence_record_precedes_transport_send(self):
        coordinator = self.make([Behavior()])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        self.assertEqual(self.persistence.events[0][0], 'record_before')
        self.assertEqual(self.factory.events, [('sent', '0201')])

    def test_observation_from_control_is_stale_but_not_stopped(self):
        coordinator = self.make([Behavior(result=dict(TOGGLE_RESULT))])
        outcome = coordinator.submit(ToggleIntent())
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        observation = coordinator.observation.snapshot()
        self.assertEqual(observation.state, 1)
        self.assertEqual(observation.track_id, 1)
        self.assertEqual(observation.state_freshness.value, 'stale')
        self.assertFalse(observation.connected)

    def test_no_replay_after_uncertainty(self):
        coordinator = self.make([Behavior(send_exception=OSError('partial send'))])
        first = coordinator.submit(ToggleIntent())
        self.assertEqual(first.state, CommandState.UNCERTAIN)
        calls = self.factory.calls
        for intent in (ToggleIntent(), NextIntent(), PreviousIntent(), SeekIntent(1)):
            with self.subTest(intent=type(intent).__name__):
                outcome = coordinator.submit(intent)
                self.assertEqual(outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION)
        self.assertEqual(self.factory.calls, calls)

    def test_loopback_real_local_session_toggle_preserves_boundary_and_confirmation(self):
        status = {
            'work_mode': 'LOCAL',
            'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track'},
            'state': 0,
        }
        played = dict(status, state=1)
        errors = []
        commands = []
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            server.settimeout(3)

            def serve():
                try:
                    with server.accept()[0] as conn:
                        conn.settimeout(3)
                        decoder = FrameDecoder()
                        pending = []

                        def next_frame():
                            while not pending:
                                data = conn.recv(4096)
                                if not data:
                                    raise AssertionError('early EOF')
                                pending.extend(decoder.feed(data))
                            return pending.pop(0)

                        identity = next_frame()
                        commands.append(identity.command)
                        conn.sendall(Frame('a599', b'0301').encode())
                        status_request = next_frame()
                        commands.append(status_request.command)
                        conn.sendall(Frame('a202', json.dumps(status).encode()).encode())
                        write = next_frame()
                        commands.append(write.command)
                        conn.sendall(Frame('a202', json.dumps(played).encode()).encode())
                        while conn.recv(4096):
                            pass
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                clock = FakeClock()
                supervisor = ConnectionSupervisor(
                    local_session_factory(
                        '127.0.0.1', timeout=2, port=server.getsockname()[1],
                    ),
                    clock=clock, initial_backoff=0, max_attempts=1,
                )
                coordinator = CommandCoordinator(
                    supervisor, clock=clock, wall_clock=FakeClock(1000.0),
                    persistence=RecordingPersistence(),
                )
                outcome = coordinator.submit(ToggleIntent())
            finally:
                thread.join(4)
                self.assertFalse(thread.is_alive())
                if errors:
                    raise errors[0]
        self.assertEqual(outcome.state, CommandState.CONFIRMED)
        self.assertEqual(commands, ['0599', '0202', '0201'])
        self.assertEqual(coordinator.ledger.snapshot()[0].state, IntentState.CONFIRMED)
        self.assertEqual(coordinator.observation.snapshot().state, 1)
        self.assertFalse(coordinator.observation.snapshot().connected)


if __name__ == '__main__':
    unittest.main()
