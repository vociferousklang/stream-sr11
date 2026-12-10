import json
import pathlib
import socket
import threading
import unittest
from unittest.mock import patch
from streamsr11.local import LocalSession, parse_page, parse_status, progress_ms
from streamsr11.protocol import Frame, FrameDecoder, ProtocolError
from streamsr11.discovery import ANNOUNCEMENT

FIX = json.loads((pathlib.Path(__file__).parent/'fixtures/device-responses.json').read_text())
ARTIST = 'Marlow Fenderquist'
EMPTY = Frame('a408', b'0000[]')
USB = Frame('a408', b'0001[{"id":1,"fileName":"udisk1","filePath":"/tmp/udisk1","isDir":true}]')
ROOT = Frame('0408', b'0000mnt/')
SETTINGS = Frame('0501', b'')
SETTINGS_REPLY = Frame('a501', b'{"currentVolume":100,"gaplessPlay":true,"usbAudio":2}')

class LocalTests(unittest.TestCase):
    def exchange(self, steps, action):
        errors = []
        with socket.socket() as server:
            server.bind(('127.0.0.1',0)); server.listen(1); server.settimeout(3)
            def serve():
                try:
                    with server.accept()[0] as conn:
                        conn.settimeout(3); decoder=FrameDecoder()
                        for expected, responses in steps:
                            frames=[]
                            while not frames:
                                data=conn.recv(4096)
                                if not data: raise AssertionError('Early EOF')
                                frames.extend(decoder.feed(data))
                            self.assertEqual(frames,[expected])
                            wire=b''.join(r.encode() for r in responses)
                            conn.sendall(wire[:3]); conn.sendall(wire[3:])
                        self.assertEqual(conn.recv(4096),b'')
                except BaseException as exc: errors.append(exc)
            thread=threading.Thread(target=serve);thread.start()
            try:
                with LocalSession('127.0.0.1',port=server.getsockname()[1],timeout=2) as session:
                    return action(session)
            finally:
                thread.join(4)
                self.assertFalse(thread.is_alive())
                if errors: raise errors[0]

    def identity(self):
        return [(Frame('0599',b'0000'),[Frame('a599',b'0301')])]

    def ready_steps(self, before=EMPTY, after=USB):
        return [(ROOT,[before]), (SETTINGS,[SETTINGS_REPLY]), (ROOT,[after])]

    def test_ready_immediate(self):
        result=self.exchange(self.identity()+self.ready_steps(),lambda s:s.ensure_ready())
        self.assertTrue(result['ready'])
        self.assertEqual(result['initial_storage'],[])
        self.assertEqual(result['checks_after_settings'],1)
        self.assertEqual(result['storage'][0]['filePath'],'/tmp/udisk1')
        self.assertFalse(result['settings_skipped'])
        self.assertEqual(result['readiness_path'],'cold-settings-initialised')
        self.assertIsNotNone(result['settings'])

    def test_ready_warm_storage_skips_settings(self):
        result=self.exchange(self.identity()+[(ROOT,[USB])],lambda s:s.ensure_ready())
        self.assertTrue(result['ready'])
        self.assertTrue(result['settings_skipped'])
        self.assertEqual(result['readiness_path'],'warm-root-visible')
        self.assertIsNone(result['settings'])
        self.assertEqual(result['checks_after_settings'],0)
        self.assertEqual(result['initial_storage'][0]['filePath'],'/tmp/udisk1')
        self.assertEqual(result['storage'][0]['filePath'],'/tmp/udisk1')

    def test_ready_warm_does_not_call_settings(self):
        session=LocalSession('127.0.0.1')
        entries=[{'fileName':'udisk1','filePath':'/tmp/udisk1','isDir':True}]
        with patch.object(session,'storage',return_value=entries), patch.object(session,'settings') as settings:
            result=session.ensure_ready()
        settings.assert_not_called()
        self.assertTrue(result['settings_skipped'])

    def test_ready_delayed(self):
        steps=self.identity()+self.ready_steps(after=EMPTY)+[(ROOT,[USB])]
        result=self.exchange(steps,lambda s:s.ensure_ready(poll_interval=0.01))
        self.assertEqual(result['checks_after_settings'],2)
        self.assertFalse(result['settings_skipped'])
        self.assertEqual(result['readiness_path'],'cold-settings-initialised')

    def test_ready_unrecognised_storage_fails_closed(self):
        other=Frame('a408',b'0001[{"fileName":"other","filePath":"/tmp/other","isDir":true}]')
        with self.assertRaises(ProtocolError):
            self.exchange(self.identity()+[(ROOT,[other])],lambda s:s.ensure_ready())

    def test_ready_malformed_storage_fails_closed(self):
        with self.assertRaises(ProtocolError):
            self.exchange(self.identity()+[(ROOT,[Frame('a408',b'zzzz[]')])],lambda s:s.ensure_ready())

    def test_ready_storage_total_mismatch_fails_closed(self):
        bad=Frame('a408',b'0002[{"fileName":"udisk1","filePath":"/tmp/udisk1","isDir":true}]')
        with self.assertRaises(ProtocolError):
            self.exchange(self.identity()+[(ROOT,[bad])],lambda s:s.ensure_ready())

    def test_ready_cold_settings_timeout_fails_closed(self):
        session=LocalSession('127.0.0.1')
        with patch.object(session,'storage',return_value=[]), \
             patch.object(session,'settings',side_effect=TimeoutError('timed out')), \
             patch.object(session,'artist_tracks') as tracks, \
             patch.object(session,'_send') as send:
            with self.assertRaises(TimeoutError):
                session.play(ARTIST,1,'Willow',readiness_timeout=1)
        tracks.assert_not_called()
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)

    def test_ready_warm_play_skips_settings_and_selects(self):
        status=json.loads(json.dumps(FIX['status']));status['state']=0
        status=Frame('a202',json.dumps(status).encode())
        steps=self.identity()+[(ROOT,[USB])]+self.track_steps()+[
            (Frame('0100',b'00010002'+ARTIST.encode()),[status,Frame('a103',b'00000000'),Frame('a103',b'000003e8')])]
        result=self.exchange(steps,lambda s:s.play(ARTIST,1,'Willow'))
        self.assertTrue(result['readiness']['settings_skipped'])
        self.assertEqual(result['readiness']['readiness_path'],'warm-root-visible')
        self.assertEqual(result['progress_ms'],[0,1000])
        self.assertEqual(result['reported_song']['id'],1679)

    def test_ready_warm_play_unrecognised_storage_blocks(self):
        other=Frame('a408',b'0001[{"fileName":"other","filePath":"/tmp/other","isDir":true}]')
        with self.assertRaises(ProtocolError):
            self.exchange(self.identity()+[(ROOT,[other])],lambda s:s.play(ARTIST,1,'Willow'))

    def test_storage_unavailable_blocks_play(self):
        session=LocalSession('127.0.0.1')
        with patch.object(session,'storage',return_value=[]), patch.object(session,'settings',return_value={'usbAudio':2}), patch.object(session,'_send') as send, patch.object(session,'artist_tracks') as tracks:
            with self.assertRaises(TimeoutError):
                session.play(ARTIST,1,'Willow',readiness_timeout=0.02)
            send.assert_not_called()
            tracks.assert_not_called()
            self.assertFalse(session.selection_attempted)

    def test_bad_storage_blocks_play(self):
        steps=self.identity()+[(ROOT,[Frame('a408',b'0000[{}]')])]
        with self.assertRaises(ProtocolError):
            self.exchange(steps,lambda s:s.play(ARTIST,1,'Willow'))

    def test_bad_settings_blocks_play(self):
        steps=self.identity()+[(ROOT,[EMPTY]),(SETTINGS,[Frame('a501',b'[]')])]
        with self.assertRaises(ProtocolError):
            self.exchange(steps,lambda s:s.play(ARTIST,1,'Willow'))

    def test_storage_read_only(self):
        self.assertEqual(self.exchange(self.identity()+[(ROOT,[EMPTY])],lambda s:s.storage()),[])

    def test_settings(self):
        self.assertEqual(self.exchange(self.identity()+[(SETTINGS,[SETTINGS_REPLY])],lambda s:s.settings())['currentVolume'],100)

    def track_steps(self):
        return [(Frame('0412',f'{i*6:04x}'.encode()+ARTIST.encode()),[Frame('a412',p.encode())]) for i,p in enumerate(FIX['tracks'])]

    def test_tracks_all_pages(self):
        rows=self.exchange(self.identity()+self.track_steps(),lambda s:s.tracks(ARTIST))
        self.assertEqual(len(rows),25);self.assertEqual(rows[1]['title'],'Willow')

    def test_play_checked_and_progress(self):
        status=json.loads(json.dumps(FIX['status']));status['state']=0
        status=Frame('a202',json.dumps(status).encode())
        steps=self.identity()+self.ready_steps()+self.track_steps()+[(Frame('0100',b'00010002'+ARTIST.encode()),[status,Frame('a103',b'00000000'),Frame('a103',b'000003e8')])]
        result=self.exchange(steps,lambda s:s.play(ARTIST,1,'Willow'))
        self.assertEqual(result['progress_ms'],[0,1000])
        self.assertEqual(result['reported_song']['id'],1679)

    def test_wrong_title_no_write(self):
        with self.assertRaises(ValueError):
            self.exchange(self.identity()+self.ready_steps()+self.track_steps(),lambda s:s.play(ARTIST,1,'Other'))

    def test_position_outside_four_hex_range_no_write(self):
        session=LocalSession('127.0.0.1')
        for position in (-1,0x10000,True,1.5,'2'):
            with self.subTest(position=position), \
                 patch.object(session,'ensure_ready') as ready, \
                 patch.object(session,'artist_tracks') as tracks, \
                 patch.object(session,'_send') as send:
                with self.assertRaises(ValueError):
                    session.play(ARTIST,position,'Lighthouse')
                ready.assert_not_called();tracks.assert_not_called();send.assert_not_called()
                self.assertFalse(session.selection_attempted)
                self.assertFalse(session.write_uncertain)

    def test_status(self):
        steps=self.identity()+[(Frame('0202',b''),[Frame('a202',json.dumps(FIX['status']).encode())])]
        self.assertEqual(self.exchange(steps,lambda s:s.status())['song']['id'],1679)

    def test_artists(self):
        _,rows=parse_page(FIX['first_artist_page'].encode())
        steps=self.identity()+[(Frame('0402',b'0000'),[Frame('a402',b'0007'+json.dumps(rows).encode())]),(Frame('0402',b'0006'),[Frame('a402',b'0007[{"name":"Other","count":1}]')])]
        self.assertEqual(len(self.exchange(steps,lambda s:s.artists())),7)

    def test_inconsistent_page(self):
        steps=self.identity()+[(Frame('0402',b'0000'),[Frame('a402',b'0007[]')])]
        with self.assertRaises(ProtocolError): self.exchange(steps,lambda s:s.artists())

    def test_page_error(self):
        for p in (b'zzzz[]',b'0001{}',b'0001[1]'):
            with self.assertRaises(ProtocolError): parse_page(p)

    def test_progress(self):
        self.assertEqual(progress_ms(b'000003e8'),1000)
        with self.assertRaises(ProtocolError): progress_ms(b'bad')

    def test_empty_status(self): self.assertEqual(parse_status(b''),{})
    def test_announcement(self): self.assertEqual(ANNOUNCEMENT,b'SR11')
