"""Offline tests for serialized-reader shared-session commands.

Simulated sessions cover deterministic state/error paths. One real TCP loopback
test proves that observation and one playback write use the same connection and
that no second connection is opened.
"""
import dataclasses
import json
import socket
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_attached import Loopback, PLAYING, send_frame
from tests.support import initialize_journal
from streamsr11.connection import ConnectionSupervisor, local_session_factory
from streamsr11.coordinator import (
    CommandState,
    DuplicateIntentError,
    SeekIntent,
    ToggleIntent,
)
from streamsr11.persistence import DurableUncertaintyStore
from streamsr11.protocol import Frame, FrameDecoder
from streamsr11.shared_session import (
    SharedSessionBlocked,
    SharedSessionBusy,
    SharedSessionCancelled,
    SharedSessionCommand,
    SharedSessionError,
)
from streamsr11.uncertainty import IntentState, UncertaintyPersistenceError


TRACK2 = {
    'work_mode': 'LOCAL',
    'song': {'id': 2, 'pos_id': 2, 'song_name': 'Track 2'},
    'state': 0,
}
PAUSED = {
    'work_mode': 'LOCAL',
    'song': {'id': 1, 'pos_id': 1, 'song_name': 'Track 1'},
    'state': 1,
}


class SharedFakeSession:
    def __init__(self, factory):
        self.factory = factory
        self.identity = 'a599000c0301'
        self.identified = True
        self.write_observer = None
        self.frame_observer = None
        self.closed = False
        self.status_calls = 0
        self.toggle_calls = 0

    def __enter__(self):
        self.factory.entered += 1
        self.factory.live.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.factory.exited += 1
        self.closed = True
        if self in self.factory.live:
            self.factory.live.remove(self)
        return False

    def _route_status(self, status):
        observer = self.frame_observer
        if observer is not None:
            observer('a202', status, None)

    def status(self):
        self.status_calls += 1
        if self.factory.command_status_exception is not None and self.status_calls >= 2:
            raise self.factory.command_status_exception
        index = min(self.status_calls - 1, len(self.factory.statuses) - 1)
        status = dict(self.factory.statuses[index])
        self._route_status(status)
        return status

    def observe_events(self, *, deadline, cancel, on_event, read_slice):
        self.factory.observe_calls += 1
        if self.factory.observe_exception is not None:
            raise self.factory.observe_exception
        if self.factory.observe_ignore_cancel:
            self.factory.observe_release.wait(3)
            return {'events': [], 'cancelled': False}
        while not cancel():
            if time.monotonic() >= deadline:
                return {'events': [], 'cancelled': False}
            progress = self.factory.next_progress()
            if progress is not None and on_event is not None:
                on_event({'command': 'a103', 'progress_ms': progress})
            time.sleep(0.01)
        return {'events': [], 'cancelled': True}

    def toggle(self, *, require_playing=False, require_paused=False):
        self.toggle_calls += 1
        self.factory.toggle_calls += 1
        if self.factory.before_toggle_event is not None:
            self.factory.before_toggle_event.set()
            self.factory.before_toggle_release.wait(3)
        status = self.status()
        song = status.get('song') if isinstance(status, dict) else None
        state = status.get('state') if isinstance(status, dict) else None
        if (status.get('work_mode') != 'LOCAL'
                or not isinstance(song, dict)
                or type(song.get('id')) is not int
                or type(state) is not int):
            raise ValueError('Full LOCAL song status required before playback control')
        if require_playing and state != 0:
            raise ValueError('Playing state required for this toggle')
        if require_paused and state != 1:
            raise ValueError('Paused state required for this toggle')
        observer = self.write_observer
        if observer is not None:
            observer('before_send', Frame('0201', b'0000'))
        self.factory.writes.append('0201000c0000')
        if self.factory.send_exception is not None:
            raise self.factory.send_exception
        if observer is not None:
            observer('after_send', Frame('0201', b'0000'))
        effect_index = min(self.toggle_calls - 1, len(self.factory.effect_states) - 1)
        effect_state = self.factory.effect_states[effect_index]
        if effect_state == 1:
            effect = {'work_mode': 'LOCAL', 'song': song, 'state': 1}
            action_effect = 'paused'
        else:
            effect = {'work_mode': 'LOCAL', 'song': song, 'state': 0}
            action_effect = 'playing'
        if self.frame_observer is not None:
            self.frame_observer('a202', effect, None)
            self.frame_observer('a103', None, 0)
        return {
            'action': 'toggle',
            'sent_ascii': '0201000c0000',
            'effect': action_effect,
            'before': {'status': status},
            'observed': {'status': effect, 'progress_ms': 0},
        }


class SharedFakeFactory:
    def __init__(self, *, statuses=None, effect_state=1, effect_states=None,
                 send_exception=None, observe_exception=None,
                 observe_ignore_cancel=False, command_status_exception=None):
        self.statuses = list(statuses or [PLAYING, PLAYING])
        self.effect_states = list(effect_states or [effect_state])
        self.command_status_exception = command_status_exception
        self.send_exception = send_exception
        self.observe_exception = observe_exception
        self.observe_ignore_cancel = observe_ignore_cancel
        self.observe_release = threading.Event()
        self.before_toggle_event = None
        self.before_toggle_release = threading.Event()
        self.entered = 0
        self.exited = 0
        self.live = []
        self.observe_calls = 0
        self.toggle_calls = 0
        self.writes = []
        self._progress = 0

    def next_progress(self):
        self._progress += 1000
        return self._progress

    def __call__(self):
        return SharedFakeSession(self)


def build(directory, *, factory=None, **kwargs):
    journal = initialize_journal(directory)
    factory = factory or SharedFakeFactory()
    supervisor = ConnectionSupervisor(
        factory, clock=time.monotonic, max_attempts=1, initial_backoff=0,
    )
    shared = SharedSessionCommand(
        supervisor, journal_path=journal, scope='test',
        suspend_timeout=1.0, read_slice=0.01, **kwargs,
    )
    return shared, factory, journal


def start_and_wait(shared, factory):
    shared.start_observation(duration=30.0)
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if factory.observe_calls and shared.observation_store.connected:
            return
        time.sleep(0.01)
    raise AssertionError('observation did not start')


class SharedSessionTests(unittest.TestCase):
    def test_suspension_keeps_socket_lease_and_generation(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            session = shared._session
            generation = shared.snapshot().generation
            report = shared.suspend_observation()

            self.assertFalse(report.unexpected_closure)
            self.assertTrue(session.is_open)
            self.assertIs(shared._session, session)
            self.assertEqual(shared.snapshot().generation, generation)
            self.assertTrue(shared.snapshot().suspended)
            self.assertFalse(shared.snapshot().reader_active)
            self.assertTrue(shared.snapshot().connected)
            self.assertTrue(shared.snapshot().attached)
            self.assertEqual(factory.exited, 0)
            shared.close()

    def test_pause_on_the_same_session_without_identity_reconnect(self):
        with tempfile_directory() as directory:
            shared, factory, journal = build(directory)
            start_and_wait(shared, factory)
            session = shared._session
            generation = shared.snapshot().generation
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='shared-pause'))

            self.assertEqual(outcome.state, CommandState.CONFIRMED)
            self.assertTrue(outcome.device_confirmed)
            self.assertEqual(outcome.generation, generation)
            self.assertEqual(factory.entered, 1)
            self.assertEqual(factory.toggle_calls, 1)
            self.assertEqual(factory.writes, ['0201000c0000'])
            self.assertIs(shared._session, session)
            self.assertTrue(shared.snapshot().suspended)
            self.assertEqual(shared.observation_store.snapshot().track_id, 1)
            self.assertEqual(shared.observation_store.snapshot().state, 1)

            shared.resume_observation(duration=30.0)
            self.assertTrue(shared.snapshot().reader_active)
            self.assertEqual(factory.observe_calls, 2)
            self.assertIs(shared._session, session)
            self.assertEqual(shared.snapshot().generation, generation)
            shared.close()

            store = DurableUncertaintyStore(journal, scope='test')
            store.open()
            try:
                ledger = store.load_ledger()
                intent = ledger.get_intent(outcome.intent_id)
                self.assertEqual(intent.state, IntentState.CONFIRMED)
                self.assertTrue(intent.durable)
            finally:
                store.close()

    def test_fresh_status_uses_new_track_and_routes_notifications(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(statuses=[PLAYING, TRACK2])
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='fresh-track'))

            self.assertEqual(outcome.state, CommandState.CONFIRMED)
            self.assertEqual(factory.toggle_calls, 1)
            self.assertEqual(factory.writes, ['0201000c0000'])
            snapshot = shared.observation_store.snapshot()
            self.assertEqual(snapshot.track_id, 2)
            self.assertEqual(snapshot.state, 1)
            shared.close()

    def test_empty_or_state_only_status_rejects_before_write(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(statuses=[PLAYING, {'work_mode': 'LOCAL'}])
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='empty-status'))

            self.assertEqual(
                outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])
            self.assertEqual(factory.toggle_calls, 1)
            shared.close()

    def test_state_only_status_rejects_before_write(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(statuses=[PLAYING, {'state': 0}])
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='state-only'))
            self.assertEqual(
                outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_fresh_paused_status_rejects_despite_observed_playing(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(statuses=[PLAYING, PAUSED])
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(
                ToggleIntent(request_id='stale-playing', require_playing=True),
            )
            self.assertEqual(
                outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_competing_command_is_rejected_while_one_is_active(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory()
            entered = threading.Event()
            release = threading.Event()
            factory.before_toggle_event = entered
            factory.before_toggle_release = release
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            result = []

            def run():
                result.append(shared.command(ToggleIntent(request_id='first')))

            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(entered.wait(1.0))
            with self.assertRaises(SharedSessionBusy):
                shared.command(ToggleIntent(request_id='second'))
            release.set()
            thread.join(3.0)
            shared.close()
            self.assertFalse(thread.is_alive())
            self.assertEqual(result[0].state, CommandState.CONFIRMED)
            self.assertEqual(factory.writes, ['0201000c0000'])

    def test_duplicate_request_is_rejected_without_a_second_write(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            first = shared.command(ToggleIntent(request_id='same'))
            with self.assertRaises(DuplicateIntentError):
                shared.command(ToggleIntent(request_id='same'))
            shared.close()
            self.assertEqual(first.state, CommandState.CONFIRMED)
            self.assertEqual(factory.writes, ['0201000c0000'])

    def test_cancellation_before_command_leaves_session_suspended(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(SharedSessionCancelled):
                shared.command(ToggleIntent(request_id='cancelled'), cancel=cancel)
            self.assertTrue(shared.snapshot().suspended)
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_persistence_failure_rejects_before_write(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            with patch.object(
                DurableUncertaintyStore, 'record_before_transmission',
                side_effect=UncertaintyPersistenceError('disk full'),
            ):
                outcome = shared.command(ToggleIntent(request_id='persist-fail'))
            self.assertEqual(
                outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_transport_failure_after_write_is_uncertain_and_blocks_writes(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(
                send_exception=ConnectionError('transport lost'),
            )
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='uncertain'))
            self.assertEqual(outcome.state, CommandState.UNCERTAIN)
            self.assertTrue(outcome.transmission_possible)
            self.assertEqual(factory.writes, ['0201000c0000'])
            with self.assertRaises(SharedSessionBlocked):
                shared.command(ToggleIntent(request_id='later'))
            shared.close()

    def test_suspension_failure_aborts_without_write(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(observe_ignore_cancel=True)
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            with self.assertRaises(SharedSessionError):
                shared.suspend_observation(timeout=0.03)
            self.assertEqual(factory.writes, [])
            factory.observe_release.set()
            shared.close()

    def test_resume_from_paused_and_explicit_observation_restoration(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(
                statuses=[PAUSED, PAUSED], effect_states=[0],
            )
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            session = shared._session
            generation = shared.snapshot().generation
            shared.suspend_observation()
            outcome = shared.command(
                ToggleIntent(request_id='resume-restore', require_paused=True),
            )
            self.assertEqual(outcome.state, CommandState.CONFIRMED)
            self.assertEqual(outcome.generation, generation)
            self.assertEqual(factory.writes, ['0201000c0000'])
            self.assertTrue(shared.snapshot().suspended)
            self.assertFalse(shared.snapshot().reader_active)
            self.assertIs(shared._session, session)

            shared.resume_observation(duration=30.0)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if (shared.snapshot().reader_active
                        and shared.observation_store.snapshot().progress_ms):
                    break
                time.sleep(0.01)
            self.assertTrue(shared.snapshot().reader_active)
            self.assertGreater(shared.observation_store.snapshot().progress_ms, 0)
            self.assertEqual(shared.observation_store.snapshot().state, 0)
            self.assertEqual(shared.snapshot().generation, generation)
            self.assertIs(shared._session, session)
            self.assertEqual(factory.entered, 1)
            shared.close()
            self.assertFalse(shared.observation_store.connected)
            self.assertFalse(shared.snapshot().connected)

    def test_same_session_pause_then_resume(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(
                statuses=[PLAYING, PLAYING, PAUSED],
                effect_states=[1, 0],
            )
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            generation = shared.snapshot().generation
            shared.suspend_observation()
            pause = shared.command(
                ToggleIntent(request_id='pause', require_playing=True),
            )
            resume = shared.command(
                ToggleIntent(request_id='resume', require_paused=True),
            )
            self.assertEqual(pause.state, CommandState.CONFIRMED)
            self.assertEqual(resume.state, CommandState.CONFIRMED)
            self.assertEqual(pause.generation, generation)
            self.assertEqual(resume.generation, generation)
            self.assertEqual(factory.writes, [
                '0201000c0000', '0201000c0000',
            ])
            self.assertEqual(factory.toggle_calls, 2)
            self.assertTrue(shared.snapshot().suspended)
            shared.close()

    def test_cancellation_during_command_prevents_write(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory()
            entered = threading.Event()
            release = threading.Event()
            factory.before_toggle_event = entered
            factory.before_toggle_release = release
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            cancel = threading.Event()
            result = []

            def run():
                result.append(shared.command(
                    ToggleIntent(request_id='cancel-during'), cancel=cancel,
                ))

            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(entered.wait(1.0))
            cancel.set()
            time.sleep(0.1)
            release.set()
            thread.join(3.0)
            shared.close()
            self.assertFalse(thread.is_alive())
            self.assertEqual(
                result[0].state, CommandState.CANCELLED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])

    def test_unusable_session_status_rejects_before_write(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(
                command_status_exception=ConnectionError('session gone'),
            )
            shared, factory, _ = build(directory, factory=factory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            outcome = shared.command(ToggleIntent(request_id='unusable'))
            self.assertEqual(
                outcome.state, CommandState.REJECTED_BEFORE_TRANSMISSION,
            )
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_close_releases_the_one_session_and_is_idempotent(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            shared.close()
            self.assertTrue(shared.snapshot().closed)
            self.assertFalse(shared.snapshot().connected)
            self.assertFalse(shared.snapshot().attached)
            self.assertEqual(factory.exited, 1)
            self.assertEqual(factory.live, [])
            shared.close()

    def test_observation_window_renews_without_a_command(self):
        # Stage 12: a connected app must keep following the device after the
        # bounded observation window ends, without writing anything.
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            shared.start_observation(duration=0.05)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and shared.observation_renewals < 3:
                time.sleep(0.01)
            self.assertGreaterEqual(shared.observation_renewals, 3)
            self.assertTrue(shared.snapshot().reader_active)
            self.assertEqual(factory.toggle_calls, 0)
            self.assertEqual(factory.writes, [])
            self.assertEqual(factory.entered, 1)
            before = factory.observe_calls
            time.sleep(0.15)
            self.assertGreater(factory.observe_calls, before)
            report = shared.suspend_observation()
            self.assertFalse(report.unexpected_closure)
            self.assertFalse(shared.snapshot().reader_active)
            renewals = shared.observation_renewals
            time.sleep(0.15)
            self.assertEqual(shared.observation_renewals, renewals)
            shared.close()

    def test_resumed_observation_also_renews(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            shared.suspend_observation()
            shared.resume_observation(duration=0.05)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and shared.observation_renewals < 2:
                time.sleep(0.01)
            self.assertGreaterEqual(shared.observation_renewals, 2)
            self.assertTrue(shared.snapshot().reader_active)
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_unexpected_closure_is_not_renewed(self):
        with tempfile_directory() as directory:
            factory = SharedFakeFactory(observe_exception=ConnectionResetError('gone'))
            shared, factory, _ = build(directory, factory=factory)
            shared.start_observation(duration=0.05)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and shared.snapshot().reader_active:
                time.sleep(0.01)
            time.sleep(0.1)
            self.assertFalse(shared.snapshot().reader_active)
            self.assertEqual(factory.observe_calls, 1)
            self.assertEqual(shared.observation_renewals, 0)
            shared.close()

    def test_changed_generation_stops_renewal(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            shared.start_observation(duration=0.05)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and not factory.observe_calls:
                time.sleep(0.01)
            real = shared.supervisor.snapshot()
            with patch.object(
                shared.supervisor, 'snapshot',
                return_value=dataclasses.replace(real, generation=real.generation + 1),
            ):
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and shared.snapshot().reader_active:
                    time.sleep(0.01)
                self.assertFalse(shared._reader_thread.is_alive())
            self.assertEqual(factory.writes, [])
            shared.close()

    def test_command_requires_explicit_suspension(self):
        with tempfile_directory() as directory:
            shared, factory, _ = build(directory)
            start_and_wait(shared, factory)
            with self.assertRaises(SharedSessionError):
                shared.command(ToggleIntent(request_id='not-suspended'))
            self.assertEqual(factory.writes, [])
            shared.close()


class tempfile_directory:
    """Small local helper to avoid importing tempfile in every test."""

    def __enter__(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        return self._tmp.name

    def __exit__(self, exc_type, exc, tb):
        self._tmp.cleanup()
        return False


class SharedLoopbackTests(unittest.TestCase):
    def test_one_connection_one_write_and_explicit_resume(self):
        writes = []

        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []

            def next_message():
                while not pending:
                    data = conn.recv(4096)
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
            send_frame(conn, 'a103', b'000003e8')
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
                    send_frame(
                        conn, 'a202',
                        json.dumps({'state': 1}).encode(),
                    )
                    send_frame(conn, 'a103', b'00000000')

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=1.0, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                shared = SharedSessionCommand(
                    supervisor, journal_path=journal, scope='test',
                    read_slice=0.01, suspend_timeout=1.0,
                )
                shared.start_observation(duration=30.0)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if shared.observation_store.connected:
                        break
                    time.sleep(0.01)
                time.sleep(0.1)
                session = shared._session
                generation = shared.snapshot().generation
                shared.suspend_observation()
                outcome = shared.command(ToggleIntent(request_id='loopback-pause'))
                self.assertEqual(outcome.state, CommandState.CONFIRMED)
                self.assertEqual(outcome.generation, generation)
                self.assertEqual(writes, ['0201000c0000'])
                self.assertEqual(loopback.commands.count('0599'), 1)
                self.assertEqual(loopback.commands.count('0202'), 2)
                self.assertEqual(loopback.commands.count('0201'), 1)
                self.assertIs(shared._session, session)
                shared.resume_observation(duration=30.0)
                time.sleep(0.1)
                shared.close()

        self.assertEqual(loopback.commands.count('0599'), 1)
        self.assertEqual(loopback.commands.count('0201'), 1)

    def test_partial_frame_and_unsolicited_progress_survive_transfer(self):
        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []

            def next_message():
                while not pending:
                    data = conn.recv(4096)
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

            partial = Frame('a103', b'000004d2').encode()  # 1234 ms
            conn.sendall(partial[:5])
            frame = next_message()
            assert frame is not None and frame.command == '0202'
            commands.append(frame.command)
            conn.sendall(partial[5:])
            send_frame(conn, 'a202', json.dumps(PLAYING).encode())
            send_frame(conn, 'a103', b'000008ae')  # 2222 ms while command is active

            frame = next_message()
            assert frame is not None and frame.command == '0201'
            commands.append(frame.command)
            send_frame(conn, 'a202', json.dumps({'state': 1}).encode())
            while conn.recv(4096):
                pass

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=1.0, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                shared = SharedSessionCommand(
                    supervisor, journal_path=journal, scope='test',
                    read_slice=0.01, suspend_timeout=1.0,
                )
                shared.start_observation(duration=30.0)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if shared.observation_store.connected:
                        break
                    time.sleep(0.01)
                time.sleep(0.1)
                shared.suspend_observation()
                outcome = shared.command(ToggleIntent(request_id='partial-frame'))
                self.assertEqual(outcome.state, CommandState.CONFIRMED)
                self.assertEqual(
                    shared.observation_store.snapshot().progress_ms, 2222,
                )
                self.assertEqual(
                    shared._session.local_session.decoder.buffered_bytes, 0,
                )
                shared.close()

        self.assertEqual(loopback.commands.count('0201'), 1)


    def test_loopback_resume_then_restore_observation_same_socket(self):
        writes = []

        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []

            def next_message():
                while not pending:
                    data = conn.recv(4096)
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
            send_frame(conn, 'a202', json.dumps(PAUSED).encode())
            send_frame(conn, 'a103', b'00000000')
            conn.settimeout(0.05)
            progress = 0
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
                    send_frame(conn, 'a202', json.dumps(PAUSED).encode())
                elif frame.command == '0201':
                    writes.append(frame.encode().decode())
                    send_frame(conn, 'a202', json.dumps({'state': 0}).encode())
                    progress = 1000
                    send_frame(conn, 'a103', b'000003e8')

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=1.0, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                shared = SharedSessionCommand(
                    supervisor, journal_path=journal, scope='test',
                    read_slice=0.01, suspend_timeout=1.0,
                )
                shared.start_observation(duration=30.0)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if shared.observation_store.connected:
                        break
                    time.sleep(0.01)
                time.sleep(0.1)
                generation = shared.snapshot().generation
                session = shared._session
                shared.suspend_observation()
                outcome = shared.command(
                    ToggleIntent(
                        request_id='loopback-resume-restore',
                        require_paused=True,
                    ),
                )
                self.assertEqual(outcome.state, CommandState.CONFIRMED)
                self.assertEqual(outcome.generation, generation)
                self.assertEqual(writes, ['0201000c0000'])
                self.assertEqual(loopback.commands.count('0599'), 1)
                self.assertEqual(loopback.commands.count('0202'), 2)
                self.assertEqual(loopback.commands.count('0201'), 1)

                shared.resume_observation(duration=30.0)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if (shared.snapshot().reader_active
                            and shared.observation_store.snapshot().progress_ms):
                        break
                    time.sleep(0.01)
                self.assertTrue(shared.snapshot().reader_active)
                self.assertEqual(shared.observation_store.snapshot().state, 0)
                self.assertGreater(shared.observation_store.snapshot().progress_ms, 0)
                self.assertEqual(shared.snapshot().generation, generation)
                self.assertIs(shared._session, session)
                shared.close()

        self.assertEqual(loopback.commands.count('0599'), 1)
        self.assertEqual(loopback.commands.count('0201'), 1)


class SharedLoopbackSeekTests(unittest.TestCase):
    def test_seeks_both_ways_and_song_change_refusal_on_one_socket(self):
        """Follows the official app's capture: one old tick, then the target."""
        song = dict(PLAYING['song'], song_duration_time=240000)
        status = json.dumps(dict(PLAYING, song=song)).encode()
        writes = []

        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []
            progress = 39000
            conn.settimeout(0.05)
            while True:
                while not pending:
                    try:
                        data = conn.recv(4096)
                    except socket.timeout:
                        if commands:
                            progress += 1000
                            send_frame(conn, 'a103', f'{progress:08x}'.encode())
                        continue
                    if not data:
                        return
                    pending.extend(decoder.feed(data))
                frame = pending.pop(0)
                commands.append(frame.command)
                if frame.command == '0599':
                    send_frame(conn, 'a599', b'0301')
                elif frame.command == '0202':
                    send_frame(conn, 'a202', status)
                elif frame.command == '0103':
                    writes.append(frame.encode().decode())
                    send_frame(conn, 'a103', f'{progress + 1000:08x}'.encode())
                    progress = int(frame.payload, 16)
                    send_frame(conn, 'a103', f'{progress:08x}'.encode())

        with Loopback(handler) as loopback, tempfile_directory() as directory:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=1.0, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            shared = SharedSessionCommand(
                supervisor, journal_path=initialize_journal(directory),
                scope='test', read_slice=0.01, suspend_timeout=1.0,
            )
            self.addCleanup(shared.close)

            def seek(position, track_id, request_id):
                shared.suspend_observation()
                outcome = shared.command(SeekIntent(
                    position, request_id=request_id, expected_track_id=track_id,
                ))
                after = shared.observation_store.snapshot().progress_ms
                shared.resume_observation(duration=30.0)
                return outcome, after

            shared.start_observation(duration=30.0)
            deadline = time.monotonic() + 2.0
            while (not shared.observation_store.connected
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            generation = shared.snapshot().generation

            back, after_back = seek(20482, 1, 'seek-back')
            refused, _ = seek(90001, 2, 'seek-other-song')
            forward, after_forward = seek(120919, 1, 'seek-forward')

            self.assertEqual(back.state, CommandState.CONFIRMED)
            self.assertEqual(after_back, 20482)
            self.assertEqual(refused.state,
                             CommandState.REJECTED_BEFORE_TRANSMISSION)
            self.assertEqual(forward.state, CommandState.CONFIRMED)
            self.assertEqual(after_forward, 120919)
            self.assertEqual(writes, [
                f'01030010{20482:08x}', f'01030010{120919:08x}',
            ])
            self.assertEqual(shared.snapshot().generation, generation)
            shared.close()

        self.assertEqual(loopback.commands.count('0599'), 1)


if __name__ == '__main__':
    unittest.main()


class SharedLoopbackRenewalTests(unittest.TestCase):
    def test_loopback_observation_renews_on_one_socket_without_writes(self):
        def handler(conn, commands):
            decoder = FrameDecoder()
            pending = []

            def next_message():
                while not pending:
                    try:
                        data = conn.recv(4096)
                    except ConnectionResetError:
                        # The client may close with unread progress frames
                        # still queued, which resets instead of a clean EOF.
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
            conn.settimeout(0.02)
            progress = 0
            while True:
                try:
                    frame = next_message()
                except socket.timeout:
                    progress += 1000
                    try:
                        send_frame(conn, 'a103', f'{progress:08x}'.encode())
                    except OSError:
                        break
                    continue
                if frame is None:
                    break
                commands.append(frame.command)

        with Loopback(handler) as loopback:
            supervisor = ConnectionSupervisor(
                local_session_factory('127.0.0.1', timeout=1.0, port=loopback.port),
                clock=time.monotonic, max_attempts=1, initial_backoff=0,
            )
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                journal = initialize_journal(directory)
                shared = SharedSessionCommand(
                    supervisor, journal_path=journal, scope='test',
                    read_slice=0.01, suspend_timeout=1.0,
                )
                shared.start_observation(duration=0.1)
                deadline = time.monotonic() + 3.0
                while (time.monotonic() < deadline
                       and shared.observation_renewals < 3):
                    time.sleep(0.01)
                self.assertGreaterEqual(shared.observation_renewals, 3)
                self.assertTrue(shared.snapshot().reader_active)
                first = shared.observation_store.snapshot().progress_ms
                time.sleep(0.2)
                later = shared.observation_store.snapshot().progress_ms
                self.assertGreater(later, first)
                shared.close()

        # Loopback raises if a second connection is attempted.
        self.assertEqual(loopback.errors, [])
        self.assertNotIn('0201', loopback.commands)
        self.assertNotIn('0100', loopback.commands)
        self.assertEqual(loopback.commands[:2], ['0599', '0202'])
