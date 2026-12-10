import json
import pathlib
import socket
import unittest
from unittest.mock import patch

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy
from streamsr11.library import BrowseContext, PaginationDiagnostics, PaginationResult, Track
from streamsr11.local import LocalSession, parse_status
from streamsr11.playback import PlaybackState
from streamsr11.protocol import Frame, ProtocolError

FIX = json.loads((pathlib.Path(__file__).parent/'fixtures/playback.json').read_text())
CAPTURE = {}
for x in FIX['frames']:
    CAPTURE.setdefault(x['packet'], Frame(x['command'], x['payload'].encode()))


def full_status(packet=251, state=0):
    data = json.loads(CAPTURE[packet].payload)
    data['state'] = state
    return Frame('a202', json.dumps(data).encode())


def artist_listing(*tracks):
    return PaginationResult(
        context=BrowseContext.ARTIST_TRACKS,
        rows=tuple(tracks),
        reported_total=len(tracks),
        retrieved_count=len(tracks),
        pages=1,
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def angelo_listing():
    return artist_listing(
        Track(1674, "Willow's Garden", 'Marlow Fenderquist'),
        Track(1679, 'Willow', 'Marlow Fenderquist'),
    )


class PlaybackTests(unittest.TestCase):
    # Reuse the loopback harness without inheriting/duplicating its test cases.
    exchange = legacy.LocalTests.exchange
    identity = legacy.LocalTests.identity

    def run_control(self, expected, responses, action, *, baseline=None):
        steps = self.identity() + [(Frame('0202', b''), baseline or [full_status()]),
                                  (expected, responses)]
        return self.exchange(steps, action)

    def test_toggle_pause_and_resume_same_wire_bytes(self):
        for before, request, response, effect in [(0,309,311,'paused'),(1,313,314,'playing')]:
            with self.subTest(effect=effect):
                result = self.run_control(CAPTURE[request], [CAPTURE[response]], lambda s:s.toggle(),
                                          baseline=[full_status(state=before)])
                self.assertEqual(result['effect'], effect)
                self.assertEqual(result['observed']['status']['song']['song_name'], 'Willow')
                self.assertEqual(result['sent_ascii'], '0201000c0000')

    def test_next_waits_through_transition_states(self):
        result = self.run_control(CAPTURE[362], [CAPTURE[n] for n in (363,365,367)], lambda s:s.next_track())
        self.assertEqual(result['effect'], 'track_changed')
        self.assertEqual(result['observed']['status']['song']['song_name'], 'Lighthouse')
        self.assertEqual([e['status']['state'] for e in result['events']], [2,1,0])

    def test_previous_single_press_observes_restart(self):
        result = self.run_control(CAPTURE[421], [CAPTURE[423]], lambda s:s.previous_track(),
                                  baseline=[full_status(363), Frame('a103', b'00006590')])
        self.assertEqual(result['effect'], 'progress_reset')
        self.assertEqual(result['observed']['status']['song']['song_name'], 'Lighthouse')

    def test_previous_near_start_changes_track(self):
        result = self.run_control(CAPTURE[425], [CAPTURE[n] for n in (427,429,431)],
                                  lambda s:s.previous_track(), baseline=[full_status(363)])
        self.assertEqual(result['effect'], 'track_changed')
        self.assertEqual(result['observed']['status']['song']['song_name'], 'Willow')

    def test_seek_ignores_old_progress(self):
        result = self.run_control(CAPTURE[599], [CAPTURE[n] for n in (600,603,605)],
                                  lambda s:s.seek(44919), baseline=[full_status(507)])
        self.assertEqual(result['effect'], 'seek_position_observed')
        self.assertEqual(result['observed']['progress_ms'], 44919)
        self.assertEqual([e['progress_ms'] for e in result['events']], [37982,44919])

    def test_seek_back_matches_official_app_capture(self):
        # SR11-only.pcapng (FiiO Control, 5 Dec): 39000 ms -> 35982 ms.
        result = self.run_control(
            Frame('0103', b'00008c8e'),
            [Frame('a103', b'00008c8e'), Frame('a103', b'00009076')],
            lambda s:s.seek(35982, expected_track_id=self.current_id()),
            baseline=[full_status(507), Frame('a103', b'00009858')])
        self.assertEqual(result['effect'], 'seek_position_observed')
        self.assertEqual(result['observed']['progress_ms'], 35982)

    @staticmethod
    def current_id():
        return parse_status(full_status(507).payload)['song']['id']

    def test_seek_for_another_song_sends_no_write(self):
        with self.assertRaisesRegex(ValueError, 'song changed'):
            self.exchange(self.identity()+[(Frame('0202',b''),[full_status(507)])],
                          lambda s:s.seek(45000, expected_track_id=self.current_id()+1))

    def test_expected_track_id_is_validated_before_status(self):
        s=LocalSession('127.0.0.1')
        for value in (-1, True, '5'):
            with self.subTest(value=value), patch.object(s,'status') as status, self.assertRaises(ValueError):
                s.seek(45000, expected_track_id=value)
            status.assert_not_called()
        with patch.object(s,'status') as status, self.assertRaises(ValueError):
            s.control('next', expected_track_id=1)
        status.assert_not_called()

    def test_empty_or_partial_status_cannot_authorize_write(self):
        for payload in (b'', b'{"state":0}', b'{"song":{"id":1},"work_mode":"AIRPLAY","state":0}'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.exchange(self.identity()+[(Frame('0202',b''),[Frame('a202',payload)])],lambda s:s.toggle())

    def test_transitional_state_cannot_authorize_toggle(self):
        with self.assertRaises(ValueError):
            self.exchange(self.identity()+[(Frame('0202',b''),[full_status(state=2)])],lambda s:s.toggle())

    def test_paused_skip_seek_not_yet_supported(self):
        for action in ('next','previous','seek'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.exchange(self.identity()+[(Frame('0202',b''),[full_status(state=1)])],
                              lambda s:s.control(action,position_ms=45000 if action=='seek' else None))

    def test_seek_outside_duration_sends_no_write(self):
        with self.assertRaises(ValueError):
            self.exchange(self.identity()+[(Frame('0202',b''),[full_status()])],lambda s:s.seek(147000))

    def test_invalid_seek_rejected_before_status(self):
        s=LocalSession('127.0.0.1')
        for value in (-1, True, 0x100000000, 1.5, '45000'):
            with self.subTest(value=value), patch.object(s,'status') as status, self.assertRaises(ValueError):
                s.seek(value)
            status.assert_not_called()

    def test_timeout_never_retries_and_blocks_another_write(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), patch.object(s,'_send') as send, patch.object(s,'_receive',side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):s.toggle()
            self.assertTrue(s.command_attempted)
            self.assertTrue(s.control_uncertain)
            with self.assertRaises(RuntimeError):s.toggle()
            self.assertEqual(send.call_count,1)

    def test_send_failure_is_uncertain_without_retry(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), patch.object(s,'_send',side_effect=OSError('connection lost')) as send:
            with self.assertRaises(OSError):s.next_track()
            self.assertTrue(s.command_attempted);self.assertTrue(s.control_uncertain)
            self.assertEqual(send.call_count,1)

    def test_state_merge_reset_and_snapshot_independence(self):
        state=PlaybackState();state.update_status(parse_status(full_status().payload))
        state.update_progress(26000);state.update_status({'state':1})
        snapshot=state.snapshot();self.assertEqual(snapshot['status']['song']['id'],1679)
        snapshot['status']['song']['id']=0
        self.assertEqual(state.snapshot()['status']['song']['id'],1679)
        state.update_status(parse_status(CAPTURE[363].payload))
        self.assertIsNone(state.progress_ms)
        self.assertEqual(state.snapshot()['playback'],'unknown')

    def test_notifications_during_other_request_update_state(self):
        steps=self.identity()+[(Frame('0408',b'0000mnt/'),[CAPTURE[251],CAPTURE[311],Frame('a408',b'0000[]')])]
        def action(s):
            s.storage()
            self.assertEqual(s.playback.snapshot()['playback'],'paused')
            self.assertEqual(s.playback.snapshot()['status']['song']['id'],1679)
        self.exchange(steps,action)

    def test_watch_quiet_period_returns_without_writes(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        with patch.object(s,'_receive',side_effect=socket.timeout), patch('streamsr11.local.time.monotonic',side_effect=[0,0,1,1]), patch.object(s,'_send') as send:
            self.assertEqual(s.watch(1)['events'],[])
            send.assert_not_called()

    def test_malformed_notification_rejected(self):
        s=LocalSession('127.0.0.1')
        with self.assertRaises(ProtocolError):s._observe(Frame('a103',b'nope'))

    def test_selection_position_16_matches_capture(self):
        helper=legacy.LocalTests()
        steps=self.identity()+helper.ready_steps()+helper.track_steps()+[
            (CAPTURE[665],[CAPTURE[667],CAPTURE[671],Frame('a103',b'00000000'),Frame('a103',b'000003e8')])]
        result=self.exchange(steps,lambda s:s.play('Marlow Fenderquist',16,"Clara Winter's Theme"))
        self.assertEqual(result['reported_song']['id'],1351)
        self.assertEqual(result['position'],16)

    # --- session-wide write-uncertainty regressions ---

    def test_successful_control_clears_write_uncertainty(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=[CAPTURE[311]]):
            result=s.toggle()
        self.assertEqual(result['effect'],'paused')
        self.assertFalse(s.write_uncertain)
        self.assertFalse(s.control_uncertain)
        self.assertEqual(send.call_count,1)

    def test_successful_play_clears_write_uncertainty(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        with patch.object(s,'ensure_ready',return_value={}), \
             patch.object(s,'artist_tracks',return_value=angelo_listing()), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=[full_status(),Frame('a103',b'00000000'),Frame('a103',b'000003e8')]):
            result=s.play('Marlow Fenderquist',1,'Willow')
        self.assertEqual(result['progress_ms'],[0,1000])
        self.assertFalse(s.write_uncertain)
        self.assertEqual(send.call_count,1)

    def test_ambiguous_play_blocks_later_writes(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        with patch.object(s,'ensure_ready',return_value={}), \
             patch.object(s,'artist_tracks',return_value=angelo_listing()), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):
                s.play('Marlow Fenderquist',1,'Willow')
            self.assertTrue(s.selection_attempted)
            self.assertTrue(s.write_uncertain)
            self.assertEqual(send.call_count,1)
            with self.assertRaises(RuntimeError):
                s.toggle()
            with self.assertRaises(RuntimeError):
                s.play('Marlow Fenderquist',1,'Willow')
            self.assertEqual(send.call_count,1)

    def test_partial_selection_send_blocks_later_writes(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        with patch.object(s,'ensure_ready',return_value={}), \
             patch.object(s,'artist_tracks',return_value=angelo_listing()), \
             patch.object(s,'_send',side_effect=OSError('partial send')):
            with self.assertRaises(OSError):
                s.play('Marlow Fenderquist',1,'Willow')
            self.assertTrue(s.selection_attempted)
            self.assertTrue(s.write_uncertain)
            with self.assertRaises(RuntimeError):
                s.toggle()

    def test_unrelated_notifications_do_not_clear_control_uncertainty(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=[Frame('a103',b'000003e8'),Frame('a202',b'{"state":0}'),TimeoutError('timed out')]):
            with self.assertRaises(TimeoutError):
                s.toggle()
            self.assertTrue(s.write_uncertain)
            with self.assertRaises(RuntimeError):
                s.toggle()
            self.assertEqual(send.call_count,1)

    def test_unrelated_notifications_do_not_clear_play_uncertainty(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        unrelated=Frame('a202',json.dumps({'song':{'id':1,'pos_id':1,'song_name':'Other','song_artist_name':'Marlow Fenderquist'}}).encode())
        with patch.object(s,'ensure_ready',return_value={}), \
             patch.object(s,'artist_tracks',return_value=angelo_listing()), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=[unrelated,Frame('a103',b'000003e8'),TimeoutError('timed out')]):
            with self.assertRaises(TimeoutError):
                s.play('Marlow Fenderquist',1,'Willow')
            self.assertTrue(s.write_uncertain)
            with self.assertRaises(RuntimeError):
                s.toggle()
            self.assertEqual(send.call_count,1)

    def test_toggle_state_change_for_different_song_does_not_clear(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        other=Frame('a202',json.dumps({'song':{'id':1,'pos_id':1,'song_name':'Other','song_artist_name':'X'},'state':1}).encode())
        calls=[]
        def receive(_deadline):
            if not calls:
                calls.append(1)
                s._observe(other)
                return other
            raise TimeoutError('timed out')
        with patch.object(s,'status',return_value=baseline), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=receive):
            with self.assertRaises(TimeoutError):
                s.toggle()
            self.assertTrue(s.write_uncertain)
            with self.assertRaises(RuntimeError):
                s.toggle()
            self.assertEqual(send.call_count,1)

    def test_control_exception_leaves_uncertain(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), \
             patch.object(s,'_send') as send, \
             patch.object(s,'_receive',side_effect=ConnectionError('closed')):
            with self.assertRaises(ConnectionError):
                s.toggle()
            self.assertTrue(s.write_uncertain)
            with self.assertRaises(RuntimeError):
                s.toggle()
            self.assertEqual(send.call_count,1)

    def test_rejected_preflight_does_not_set_uncertainty(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status(state=1).payload);s.playback.update_status(baseline)
        with patch.object(s,'status',return_value=baseline), patch.object(s,'_send') as send:
            with self.assertRaises(ValueError):
                s.next_track()
        self.assertFalse(s.write_uncertain)
        send.assert_not_called()
        with self.assertRaises(ValueError):
            s.play('Marlow Fenderquist',0x10000,'Other')
        self.assertFalse(s.write_uncertain)


    def test_write_observer_brackets_control_send(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        events=[]
        s.write_observer=lambda phase, frame: events.append((phase, frame.command))
        with patch.object(s,'status',return_value=baseline),              patch.object(s,'_send') as send,              patch.object(s,'_receive',side_effect=[CAPTURE[311]]):
            result=s.toggle()
        self.assertEqual(result['effect'],'paused')
        self.assertEqual(events,[('before_send','0201'),('after_send','0201')])
        self.assertEqual(send.call_count,1)

    def test_write_observer_brackets_selection_send(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        events=[]
        s.write_observer=lambda phase, frame: events.append((phase, frame.command))
        with patch.object(s,'ensure_ready',return_value={}),              patch.object(s,'artist_tracks',return_value=angelo_listing()),              patch.object(s,'_send') as send,              patch.object(s,'_receive',side_effect=[full_status(),Frame('a103',b'00000000'),Frame('a103',b'000003e8')]):
            result=s.play('Marlow Fenderquist',1,'Willow')
        self.assertEqual(result['progress_ms'],[0,1000])
        self.assertEqual(events,[('before_send','0100'),('after_send','0100')])
        self.assertEqual(send.call_count,1)

    def test_write_observer_failure_before_boundary_prevents_send(self):
        s=LocalSession('127.0.0.1');s.identified=True;s.identity='a599000c0301';s.session_token=object()
        baseline=parse_status(full_status().payload);s.playback.update_status(baseline)
        def observer(phase, frame):
            raise RuntimeError('persistence unavailable')
        s.write_observer=observer
        with patch.object(s,'status',return_value=baseline), patch.object(s,'_send') as send:
            with self.assertRaises(RuntimeError):
                s.toggle()
        send.assert_not_called()
        self.assertFalse(s.command_attempted)
        self.assertFalse(s.write_uncertain)


if __name__ == '__main__':
    unittest.main()
