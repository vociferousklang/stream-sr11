"""Journal contention, lost connections and the current-song queue path.

Everything runs against a pretend SR11 on loopback or injected fakes.
"""
import errno
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.test_attached import PLAYING, send_frame
from tests.test_cached_library import _snapshot
from tests.support import initialize_journal
from tests import test_queue
from streamsr11.cached_library import CachedLibrary
from streamsr11.connection import ConnectionSupervisor, local_session_factory
from streamsr11.library_engine import MusicLibrary
from streamsr11.lifecycle import CloseReason
from streamsr11.live_controller import LivePlaybackController
from streamsr11.local import LocalSession, detect_silent_loss
from streamsr11.persistence import DurableUncertaintyStore, StoreLockedError
from streamsr11.protocol import FrameDecoder
from streamsr11.queue import PlaybackQueue, QueueStore
from streamsr11.service import (
    DeviceConfig, ServiceConfig, ServiceJournalBusy, ServiceUnavailable,
    StreamSR11Service,
)


class FakeSR11:
    """Answers status, storage and play/pause; can hang up; allows reconnects."""

    def __init__(self, song=None):
        self.song = song or PLAYING['song']
        self.state = 0
        self.commands = []
        self.connections = 0
        self.open_now = 0
        self.max_open = 0
        self._stop = threading.Event()
        self._hang_up = threading.Event()
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(4)
        self.server.settimeout(0.05)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def hang_up(self):
        self._hang_up.set()

    def close(self):
        self._stop.set()
        self.thread.join(5)
        self.server.close()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            self.connections += 1
            self.open_now += 1
            self.max_open = max(self.max_open, self.open_now)
            with conn:
                try:
                    self._talk(conn)
                except OSError:
                    pass
            self.open_now -= 1
            self._hang_up.clear()

    def _status(self):
        return json.dumps({
            'work_mode': 'LOCAL', 'song': self.song, 'state': self.state,
        }).encode()

    def _talk(self, conn):
        decoder = FrameDecoder()
        conn.settimeout(0.02)
        progress = 1000
        ticks = 0
        while not (self._stop.is_set() or self._hang_up.is_set()):
            try:
                data = conn.recv(4096)
            except socket.timeout:
                ticks += 1
                if self.state == 0 and self.commands and ticks % 3 == 0:
                    progress += 60
                    send_frame(conn, 'a103', f'{progress:08x}'.encode())
                continue
            if not data:
                return
            for frame in decoder.feed(data):
                if frame.command == '0599':
                    send_frame(conn, 'a599', b'0301')
                    continue
                self.commands.append(frame.command)
                if frame.command == '0202':
                    send_frame(conn, 'a202', self._status())
                elif frame.command == '0408':
                    send_frame(conn, 'a408', b'0001' + json.dumps([{
                        'fileName': 'udisk1', 'filePath': '/tmp/udisk1',
                        'isDir': True,
                    }]).encode())
                elif frame.command == '0201':
                    self.state ^= 1
                    send_frame(
                        conn, 'a202', json.dumps({'state': self.state}).encode(),
                    )


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class LiveCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.journal = initialize_journal(self.directory)
        self.device = FakeSR11()
        self.addCleanup(self.device.close)
        settle = mock.patch(
            'streamsr11.live_controller.RECONNECT_SETTLE_SECONDS', 0.01,
        )
        settle.start()
        self.addCleanup(settle.stop)

    def config(self):
        return ServiceConfig(
            device=DeviceConfig('127.0.0.1', port=self.device.port),
            journal_path=self.journal, scope='test',
            observation_duration=60.0,
        )

    def start_service(self):
        service = StreamSR11Service(
            self.config(), session_factory=local_session_factory(
                '127.0.0.1', timeout=1.0, port=self.device.port,
            ),
        )
        service.start()
        self.addCleanup(service.shutdown)
        self.assertTrue(wait_for(lambda: service.status().observation_active))
        return service

    def hold_journal(self):
        store = DurableUncertaintyStore(self.journal, scope='test')
        store.open()
        self.addCleanup(store.close)
        return store


class JournalContentionTests(LiveCase):
    def test_command_waits_for_a_short_journal_read(self):
        service = self.start_service()
        store = self.hold_journal()
        threading.Timer(0.2, store.close).start()
        result = service.pause(request_id='waits')
        self.assertEqual(result.state.value, 'confirmed')
        self.assertTrue(result.observation_restored)
        self.assertEqual(self.device.commands.count('0201'), 1)

    def test_refused_command_is_clean_and_keeps_following(self):
        service = self.start_service()
        store = self.hold_journal()
        with mock.patch('streamsr11.shared_session.WRITER_LOCK_TIMEOUT', 0.05):
            with self.assertRaises(ServiceJournalBusy):
                service.pause(request_id='refused')
        store.close()
        self.assertNotIn('0201', self.device.commands)
        self.assertFalse(service._connection_write_uncertain)
        self.assertFalse(service.status().observation_suspended)
        before = service.now_playing().progress_ms or 0
        self.assertTrue(wait_for(
            lambda: (service.now_playing().progress_ms or 0) > before,
        ))
        self.assertEqual(
            service.pause(request_id='again').state.value, 'confirmed',
        )

    def test_lock_wait_uses_real_time_with_a_frozen_clock(self):
        self.hold_journal()
        waiting = DurableUncertaintyStore(
            self.journal, scope='test', clock=lambda: 0.0,
            lock_timeout=0.05, lock_poll=0.01,
        )
        with self.assertRaises(StoreLockedError):
            waiting.open()


class LostConnectionTests(LiveCase):
    def test_closed_connection_is_reported_and_blocks_commands(self):
        service = self.start_service()
        self.device.hang_up()
        self.assertTrue(wait_for(lambda: not service.status().connected))
        status = service.status()
        self.assertEqual(status.state.value, 'running')
        self.assertFalse(status.observation_active)
        now = service.now_playing()
        self.assertFalse(now.connected)
        self.assertEqual(now.track_freshness, 'stale')
        with self.assertRaises(ServiceUnavailable):
            service.pause(request_id='after-loss')
        self.assertNotIn('0201', self.device.commands)
        self.assertEqual(self.device.connections, 1)  # never reconnects itself

    def test_connect_after_loss_opens_one_new_session(self):
        controller = LivePlaybackController(self.config)
        controller.start()
        self.addCleanup(controller.shutdown)
        self.device.hang_up()
        self.assertTrue(wait_for(lambda: not controller.status().connected))
        self.assertTrue(controller.start().connected)
        self.assertEqual(self.device.connections, 2)
        self.assertEqual(self.device.max_open, 1)
        self.assertEqual(
            controller.pause(request_id='new-session').state.value, 'confirmed',
        )

    def test_connect_while_connected_keeps_the_session(self):
        controller = LivePlaybackController(self.config)
        controller.start()
        self.addCleanup(controller.shutdown)
        controller.start()
        self.assertEqual(self.device.connections, 1)

    def test_failed_reconnect_leaves_the_service_stopped(self):
        controller = LivePlaybackController(self.config)
        controller.start()
        self.device.hang_up()
        self.assertTrue(wait_for(lambda: not controller.status().connected))
        self.device.close()
        with self.assertRaises(Exception):
            controller.start()
        self.assertEqual(controller.status().state.value, 'stopped')

    def test_system_timeout_is_a_loss_but_an_ordinary_wait_is_not(self):
        session = LocalSession('127.0.0.1', timeout=1.0)
        session.sock = mock.Mock()
        session.sock.recv.side_effect = TimeoutError(
            errno.ETIMEDOUT, 'Operation timed out',
        )
        with self.assertRaisesRegex(ConnectionError, 'stopped responding'):
            session._receive(time.monotonic() + 1)
        session.sock.recv.side_effect = socket.timeout('timed out')
        with self.assertRaises(socket.timeout):
            session._receive(time.monotonic() + 1)

    def test_silent_loss_detection_is_enabled(self):
        sock = socket.socket()
        self.addCleanup(sock.close)
        detect_silent_loss(sock)
        self.assertNotEqual(
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0,
        )
        broken = mock.Mock()
        broken.setsockopt.side_effect = OSError('unsupported')
        detect_silent_loss(broken)

    def test_mark_lost_keeps_ownership_until_release(self):
        supervisor = ConnectionSupervisor(local_session_factory(
            '127.0.0.1', timeout=1.0, port=self.device.port,
        ), max_attempts=1)
        supervisor.connect()
        state = supervisor.mark_lost(CloseReason.EOF)
        self.assertFalse(state.connected)
        self.assertEqual(state.close_reason, CloseReason.EOF)
        self.assertFalse(supervisor.connect().connected)
        self.assertEqual(self.device.connections, 1)
        supervisor.release()


class CurrentSongQueueTests(LiveCase):
    """Play Album from the song the SR11 is already playing, end to end."""

    def play_from_current(self, *, state, stale):
        library = MusicLibrary(self.directory / 'catalogue.sqlite')
        library.import_catalogue(_snapshot(test_queue.ALBUMS))
        library.close()
        cached = CachedLibrary(
            self.directory / 'catalogue.sqlite', profile_key='mac-profile',
            artwork_db_path=self.directory / 'artwork.sqlite',
            artwork_dir=self.directory / 'artwork',
        )
        self.addCleanup(cached.close)
        album = next(
            item for item in cached.albums(limit=10)['items']
            if item['name'] == 'Album A'
        )
        track = cached.album(album['id'])['tracks'][1]
        self.device.song = {
            'id': track['device_track_id'], 'pos_id': 1,
            'song_name': track['title'],
        }
        self.device.state = state
        service = self.start_service()
        if stale:
            service._observation_store._track_observed_at -= 60
            self.assertEqual(service.now_playing().track_freshness, 'stale')
        queue = PlaybackQueue(
            library=cached, controller=service,
            store=QueueStore(self.directory / 'queue.sqlite').open(),
        )
        self.addCleanup(queue.close)
        return queue.play_album(
            album['id'], start_device_track_id=track['device_track_id'],
        )

    def test_playing_song_is_kept_without_a_write(self):
        result = self.play_from_current(state=0, stale=True)
        self.assertTrue(result['active'])
        self.assertEqual(result['current']['title'], 'A2')
        self.assertNotIn('0100', self.device.commands)
        self.assertNotIn('0201', self.device.commands)

    def check_paused_song_resumes(self, *, stale):
        result = self.play_from_current(state=1, stale=stale)
        self.assertTrue(result['active'])
        self.assertEqual(result['message'], 'queue armed; device resumed')
        self.assertEqual(self.device.state, 0)
        self.assertNotIn('0100', self.device.commands)
        self.assertEqual(self.device.commands.count('0201'), 1)

    def test_paused_song_resumes_once(self):
        self.check_paused_song_resumes(stale=False)

    def test_paused_song_resumes_once_after_a_long_pause(self):
        self.check_paused_song_resumes(stale=True)


class FinishedQueueTests(unittest.TestCase):
    def setUp(self):
        self.case = test_queue.QueueTests(
            'test_play_album_starts_at_first_with_album_context',
        )
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.now = [0.0]
        queue = self.case.queue
        queue.play_album(
            self.case.album_b,
            start_device_track_id=self.case.tracks_b[-1]['device_track_id'],
        )
        queue._monotonic = lambda: self.now[0]

    def run_quiet(self, *, state, progress, seconds=30):
        """One fresh report, then the silence the SR11 leaves after it."""
        queue, device = self.case.queue, self.case.controller
        device.state, device.progress_ms, device.duration_ms = (
            state, progress, 6000,
        )
        queue._poll()
        report = device.now_playing()
        device.now_playing = lambda: SimpleNamespace(**{
            **report.__dict__, 'track_freshness': 'stale',
        })
        for _ in range(seconds):
            self.now[0] += 1
            queue._poll()
        return queue.snapshot()

    def test_queue_finishes_after_the_device_goes_quiet(self):
        result = self.run_quiet(state=1, progress=6000)
        self.assertTrue(result['completed'])
        self.assertFalse(result['active'])
        self.assertEqual(self.case.controller.pause_calls, 0)

    def test_pause_in_the_middle_or_unknown_position_is_not_the_end(self):
        for progress in (3000, None):
            with self.subTest(progress=progress):
                result = self.run_quiet(state=1, progress=progress)
                self.assertFalse(result['completed'])
                self.assertTrue(result['active'])


if __name__ == '__main__':
    unittest.main()
