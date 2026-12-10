"""Offline tests for the captured extended playback-selection layer.

All exchanges are loopback fakes or patched sessions. No device is contacted.
"""
import json
import socket
import threading
import unittest
from unittest.mock import patch

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy

from streamsr11.library import (
    Album, BrowseContext, Genre, PaginationDiagnostics, PaginationResult, Track,
)
from streamsr11.local import LocalSession
from streamsr11.protocol import Frame, ProtocolError

ROOT = Frame('0408', b'0000mnt/')
USB = Frame('a408', b'0001[{"id":1,"fileName":"udisk1","filePath":"/tmp/udisk1","isDir":true}]')
WARM = [(ROOT, [USB])]


def page(reply, total, rows):
    return Frame(reply, f'{total:04x}'.encode() + json.dumps(rows, ensure_ascii=False).encode())


def track_rows(start, count, prefix='Track'):
    return [
        {'id': 1000 + start + i, 'title': f'{prefix} {start + i}', 'artist': 'Artist'}
        for i in range(count)
    ]


def listing_steps(command, reply, total, data, suffix=b''):
    steps = []
    for offset in range(0, total, 6):
        steps.append((
            Frame(command, f'{offset:04x}'.encode() + suffix),
            [page(reply, total, data[offset:offset + 6])],
        ))
    if not steps:
        steps.append((Frame(command, b'0000' + suffix), [page(reply, 0, [])]))
    return steps


def selection_frame(position, selector, suffix=''):
    return Frame('0100', f'{position:04x}'.encode() + selector.encode() + suffix.encode())


def song_status(track_id, pos_id, title, *, state=2, artist='Artist', album='Album'):
    song = {
        'id': track_id,
        'pos_id': pos_id,
        'song_name': title,
        'song_artist_name': artist,
        'song_album_name': album,
        'song_duration_time': 100000,
    }
    return Frame('a202', json.dumps({'song': song, 'state': state, 'work_mode': 'LOCAL'}).encode())


def confirmation(track_id, pos_id, title, *, artist='Artist', album='Album'):
    return [
        song_status(track_id, pos_id, title, artist=artist, album=album),
        Frame('a202', b'{"state":1}'),
        Frame('a202', b'{"state":0}'),
        Frame('a103', b'00000000'),
        Frame('a103', b'000003e8'),
    ]


def complete_listing(context, data):
    return PaginationResult(
        context=context,
        rows=tuple(data),
        reported_total=len(data),
        retrieved_count=len(data),
        pages=1,
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def incomplete_listing(context, data=(), reason='timeout'):
    return PaginationResult(
        context=context,
        rows=tuple(data),
        reported_total=len(data) + 6,
        retrieved_count=len(data),
        pages=1,
        complete=False,
        reason=reason,
        diagnostics=PaginationDiagnostics(stopped_reason=reason),
    )


class SparseListing:
    """Minimal complete listing used to exercise the four-hex position limit."""

    context = BrowseContext.ALL_SONGS
    reported_total = 0x10000
    pages = 1

    def __init__(self, length, last):
        self.length = length
        self.last = last

    @property
    def complete(self):
        return True

    @property
    def rows(self):
        return self

    def __len__(self):
        return self.length

    def __getitem__(self, index):
        if index == self.length - 1:
            return self.last
        raise IndexError(index)


class SelectionTests(unittest.TestCase):
    exchange = legacy.LocalTests.exchange
    identity = legacy.LocalTests.identity

    @staticmethod
    def identified_session():
        session = LocalSession('127.0.0.1')
        session.identified = True
        session.identity = 'a599000c0301'
        session.session_token = object()
        return session

    def run_steps(self, steps, action):
        return self.exchange(self.identity() + steps, action)

    # --- exact captured wire encodings ---

    def test_play_all_exact_frame_and_confirmation(self):
        data = track_rows(0, 3)
        steps = WARM + listing_steps('0401', 'a401', 3, data) + [
            (selection_frame(0, '0001'), confirmation(1000, 1, 'Track 0')),
        ]
        result = self.run_steps(steps, lambda s: s.play_all(0, 'Track 0', page_delay=0))
        self.assertEqual(result['context'], 'all_songs')
        self.assertEqual(result['selector'], '0001')
        self.assertEqual(result['suffix'], '')
        self.assertEqual(result['sent_ascii'], '0100001000000001')
        self.assertEqual(result['pos_id'], 1)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertEqual(result['reported_song']['id'], 1000)
        self.assertEqual(result['observed_states'], [2, 1, 0])

    def test_play_artist_exact_frame_position_18(self):
        artist = 'Marlow Fenderquist'
        data = track_rows(0, 20)
        steps = WARM + listing_steps('0412', 'a412', 20, data, artist.encode()) + [
            (selection_frame(18, '0002', artist), confirmation(1018, 19, 'Track 18')),
        ]
        result = self.run_steps(
            steps, lambda s: s.play_artist(artist, 18, 'Track 18', page_delay=0)
        )
        self.assertEqual(result['context'], 'artist_tracks')
        self.assertEqual(result['selector'], '0002')
        self.assertEqual(result['suffix'], artist)
        self.assertEqual(
            result['sent_ascii'],
            Frame('0100', b'00120002' + artist.encode()).encode().decode(),
        )
        self.assertEqual(result['pos_id'], 19)

    def test_play_album_exact_frame_position_2(self):
        album = '8260'
        data = track_rows(0, 8)
        steps = WARM + listing_steps(
            '0403', 'a403', 1, [{'name': album, 'count': 8}]
        ) + listing_steps('0413', 'a413', 8, data, album.encode()) + [
            (selection_frame(2, '0003', album), confirmation(1002, 3, 'Track 2')),
        ]
        result = self.run_steps(steps, lambda s: s.play_album(album, 2, 'Track 2', page_delay=0))
        self.assertEqual(result['context'], 'album_tracks')
        self.assertEqual(result['selector'], '0003')
        self.assertEqual(result['suffix'], album)
        self.assertEqual(result['sent_ascii'], '01000014000200038260')
        self.assertEqual(result['pos_id'], 3)

    def test_play_genre_exact_frame_position_16(self):
        genre = 'Jazz'
        data = track_rows(0, 20)
        steps = WARM + listing_steps(
            '0404', 'a404', 1, [{'name': genre, 'count': 20}]
        ) + listing_steps('0414', 'a414', 20, data, genre.encode()) + [
            (selection_frame(16, '000a', genre), confirmation(1016, 17, 'Track 16')),
        ]
        result = self.run_steps(steps, lambda s: s.play_genre(genre, 16, 'Track 16', page_delay=0))
        self.assertEqual(result['context'], 'genre_tracks')
        self.assertEqual(result['selector'], '000a')
        self.assertEqual(result['suffix'], genre)
        self.assertEqual(
            result['sent_ascii'],
            Frame('0100', b'0010000aJazz').encode().decode(),
        )
        self.assertEqual(result['pos_id'], 17)

    def test_all_observed_positions(self):
        data = track_rows(0, 443)
        for position in (0, 2, 5, 16, 18, 342, 442):
            with self.subTest(position=position):
                steps = WARM + listing_steps('0401', 'a401', 443, data) + [
                    (selection_frame(position, '0001'),
                     confirmation(1000 + position, position + 1, f'Track {position}')),
                ]
                result = self.run_steps(
                    steps,
                    lambda s, p=position: s.play_all(p, f'Track {p}', page_delay=0),
                )
                self.assertEqual(result['position'], position)
                self.assertEqual(result['pos_id'], position + 1)
                self.assertEqual(
                    result['sent_ascii'],
                    Frame('0100', f'{position:04x}0001'.encode()).encode().decode(),
                )

    def test_position_65535_payload_and_pos_id(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        track = Track(4242, 'Last', 'Artist')
        listing = SparseListing(0x10000, track)
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=confirmation(4242, 0x10000, 'Last')):
            result = session._select('0001', '', listing, 0xffff, 'Last')
        self.assertEqual(send.call_args.args[0], Frame('0100', b'ffff0001'))
        self.assertEqual(result['pos_id'], 0x10000)
        self.assertFalse(session.write_uncertain)

    def test_position_validation_boundaries(self):
        self.assertEqual(LocalSession._validate_position(0), 0)
        self.assertEqual(LocalSession._validate_position(0xffff), 0xffff)
        for value in (-1, 0x10000, True, 1.5, '2', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                LocalSession._validate_position(value)

    def test_position_outside_fresh_listing_rejected_before_write(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1, 'One', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_artist('Artist', 1, 'One')
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    # --- completeness and identity validation ---

    def test_incomplete_listing_rejected_before_write(self):
        session = self.identified_session()
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'all_songs',
                          return_value=incomplete_listing(BrowseContext.ALL_SONGS)), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_all(0, 'Track 0')
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_incomplete_album_track_listing_rejected(self):
        session = self.identified_session()
        albums = complete_listing(BrowseContext.ALBUM, [Album('A', 1)])
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'albums', return_value=albums), \
             patch.object(session, 'album_tracks',
                          return_value=incomplete_listing(BrowseContext.ALBUM_TRACKS)), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_album('A', 0, 'Track 0')
        send.assert_not_called()

    def test_wrong_title_rejected_before_write(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1679, 'Willow', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_artist('Artist', 0, 'Other')
        send.assert_not_called()

    def test_wrong_expected_id_rejected_before_write(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1679, 'Willow', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_artist('Artist', 0, 'Willow', expected_id=999)
        send.assert_not_called()

    def test_matching_expected_id_allows_selection(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1679, 'Willow', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=confirmation(1679, 1, 'Willow')):
            result = session.play_artist('Artist', 0, 'Willow', expected_id=1679)
        self.assertEqual(result['expected_id'], 1679)
        self.assertEqual(send.call_count, 1)

    # --- ambiguous contexts ---

    def test_duplicate_album_name_rejected(self):
        session = self.identified_session()
        albums = complete_listing(
            BrowseContext.ALBUM, [Album('Same', 1), Album('Same', 2)]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'albums', return_value=albums), \
             patch.object(session, 'album_tracks') as tracks, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_album('Same', 0, 'Track 0')
        tracks.assert_not_called()
        send.assert_not_called()

    def test_duplicate_genre_name_rejected(self):
        session = self.identified_session()
        genres = complete_listing(
            BrowseContext.GENRE, [Genre('Jazz', 443), Genre('Jazz', 1)]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'genres', return_value=genres), \
             patch.object(session, 'genre_tracks') as tracks, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_genre('Jazz', 0, 'Track 0')
        tracks.assert_not_called()
        send.assert_not_called()

    def test_missing_album_name_rejected(self):
        session = self.identified_session()
        albums = complete_listing(BrowseContext.ALBUM, [Album('Other', 1)])
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'albums', return_value=albums), \
             patch.object(session, 'album_tracks') as tracks, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_album('Missing', 0, 'Track 0')
        tracks.assert_not_called()
        send.assert_not_called()

    # --- response metadata: truncation and Unicode ---

    def test_truncated_artist_response_is_informational(self):
        session = self.identified_session()
        artist = 'Abe Colley & The Jazz Lantengers'
        title = '’Round About Twilight'
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(2606, title, artist)]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive',
                          side_effect=confirmation(
                              2606, 1, title,
                              artist='Abe Colley and The Jazz Lante',
                          )):
            result = session.play_artist(artist, 0, title)
        self.assertEqual(result['reported_song']['song_artist_name'],
                         'Abe Colley and The Jazz Lante')
        self.assertEqual(result['track'].title, title)

    def test_truncated_album_response_is_informational(self):
        session = self.identified_session()
        album = 'Windmillkeeper {25th Anniversary Blu-ray}'
        title = 'Dusty Gate'
        albums = complete_listing(BrowseContext.ALBUM, [Album(album, 1)])
        listing = complete_listing(
            BrowseContext.ALBUM_TRACKS, [Track(1006, title, 'Stonemeadow', album=album)]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'albums', return_value=albums), \
             patch.object(session, 'album_tracks', return_value=listing), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive',
                          side_effect=confirmation(
                              1006, 1, title,
                              artist='Stonemeadow',
                              album='Windmillkeeper {25th Annivers',
                          )):
            result = session.play_album(album, 0, title)
        self.assertEqual(result['reported_song']['song_album_name'],
                         'Windmillkeeper {25th Annivers')

    def test_unicode_response_title_is_preserved(self):
        session = self.identified_session()
        title = '’Round About Twilight'
        listing = complete_listing(
            BrowseContext.GENRE_TRACKS, [Track(2606, title, 'Abe Colley')]
        )
        genres = complete_listing(BrowseContext.GENRE, [Genre('Jazz', 1)])
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'genres', return_value=genres), \
             patch.object(session, 'genre_tracks', return_value=listing), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive',
                          side_effect=confirmation(2606, 1, title)):
            result = session.play_genre('Jazz', 0, title)
        self.assertEqual(result['reported_song']['song_name'], title)

    def test_non_ascii_requests_rejected_before_readiness(self):
        session = self.identified_session()
        for call in (
            lambda: session.play_artist('Fjörd', 0, 'X'),
            lambda: session.play_album('Bend\u2010Able Keepsakes', 0, 'X'),
            lambda: session.play_album('ジャズ', 0, 'X'),
            lambda: session.play_genre('ジャズ', 0, 'X'),
        ):
            with self.subTest(call=call), \
                 patch.object(session, 'ensure_ready') as ready, \
                 patch.object(session, '_send') as send:
                with self.assertRaises(ValueError):
                    call()
                ready.assert_not_called()
                send.assert_not_called()

    def test_non_ascii_artist_browse_does_not_weaken_selection_guard(self):
        # UTF-8 artist browse is capture-backed, but playback selection
        # suffixes remain ASCII-only and must fail before readiness or write.
        session = self.identified_session()
        with patch.object(session, 'ensure_ready') as ready, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_artist('Fjörd', 0, 'X')
            ready.assert_not_called()
            send.assert_not_called()

    def test_non_ascii_genre_browse_does_not_weaken_selection_guard(self):
        # UTF-8 genre browse is capture-backed, but playback selection
        # suffixes remain ASCII-only and must fail before readiness or write.
        session = self.identified_session()
        with patch.object(session, 'ensure_ready') as ready, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_genre('Джаз', 0, 'X')
            ready.assert_not_called()
            send.assert_not_called()

    # --- mismatched confirmation and write uncertainty ---

    def _select_with_responses(self, listing, position, title, responses):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive', side_effect=responses):
            with self.assertRaises((TimeoutError, ProtocolError)):
                session._select('0002', 'Artist', listing, position, title)
        self.assertEqual(send.call_count, 1)
        self.assertTrue(session.selection_attempted)
        self.assertTrue(session.write_uncertain)
        return session

    def test_wrong_device_id_does_not_confirm(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(999, 1, 'Track 0', state=0), Frame('a103', b'00000000'),
             Frame('a103', b'000003e8'), TimeoutError('timed out')],
        )

    def test_wrong_pos_id_does_not_confirm(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 2, 'Track 0', state=0), Frame('a103', b'00000000'),
             Frame('a103', b'000003e8'), TimeoutError('timed out')],
        )

    def test_wrong_song_title_does_not_confirm(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Other', state=0), Frame('a103', b'00000000'),
             Frame('a103', b'000003e8'), TimeoutError('timed out')],
        )

    def test_non_advancing_progress_does_not_confirm(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=0), Frame('a103', b'000003e8'),
             Frame('a103', b'000003e8'), TimeoutError('timed out')],
        )

    def test_unknown_playback_state_fails_closed(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=9)],
        )

    def test_partial_send_is_uncertain_and_blocks_retry(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'artist_tracks', return_value=listing), \
             patch.object(session, '_send', side_effect=OSError('partial send')) as send:
            with self.assertRaises(OSError):
                session.play_artist('Artist', 0, 'Track 0')
            self.assertTrue(session.selection_attempted)
            self.assertTrue(session.write_uncertain)
            with self.assertRaises(RuntimeError):
                session.play_artist('Artist', 0, 'Track 0')
            with self.assertRaises(RuntimeError):
                session.toggle()
            self.assertEqual(send.call_count, 1)

    def test_timeout_is_uncertain_and_blocks_retry(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.GENRE_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        genres = complete_listing(BrowseContext.GENRE, [Genre('Jazz', 1)])
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'genres', return_value=genres), \
             patch.object(session, 'genre_tracks', return_value=listing), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive', side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):
                session.play_genre('Jazz', 0, 'Track 0')
            self.assertTrue(session.selection_attempted)
            self.assertTrue(session.write_uncertain)
            with self.assertRaises(RuntimeError):
                session.play_genre('Jazz', 0, 'Track 0')
            self.assertEqual(send.call_count, 1)

    def test_successful_selection_clears_write_uncertainty(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'all_songs', return_value=listing), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=confirmation(1000, 1, 'Track 0')):
            result = session.play_all(0, 'Track 0')
        self.assertFalse(session.write_uncertain)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(result['progress_ms'], [0, 1000])

    # --- hardened confirmation: state, stale and conflicting evidence ---

    def test_progress_before_matching_status_is_ignored(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [Frame('a103', b'00000000'), Frame('a103', b'000003e8'),
             TimeoutError('timed out')],
        )

    def test_matching_status_requires_state_zero(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=1),
             Frame('a103', b'00000000'), Frame('a103', b'000003e8'),
             TimeoutError('timed out')],
        )

    def test_state_two_requires_state_zero(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=2),
             Frame('a103', b'00000000'), Frame('a103', b'000003e8'),
             TimeoutError('timed out')],
        )

    def test_state_zero_after_paused_status_confirms(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_drain_available'), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive', side_effect=[
                 song_status(1000, 1, 'Track 0', state=1),
                 Frame('a202', b'{"state":0}'),
                 Frame('a103', b'00000000'),
                 Frame('a103', b'000003e8'),
             ]):
            result = session._select('0002', 'Artist', listing, 0, 'Track 0')
        self.assertEqual(result['confirmation_state'], 0)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertFalse(session.write_uncertain)
        self.assertEqual(send.call_count, 1)

    def test_conflicting_track_identity_resets_evidence(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=0),
             Frame('a103', b'00000000'),
             song_status(999, 1, 'Other', state=0),
             Frame('a103', b'000003e8'), Frame('a103', b'000007d0'),
             TimeoutError('timed out')],
        )

    def test_conflicting_track_then_new_match_confirms(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_drain_available'), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive', side_effect=[
                 song_status(1000, 1, 'Track 0', state=0),
                 Frame('a103', b'00000000'),
                 song_status(999, 1, 'Other', state=0),
                 song_status(1000, 1, 'Track 0', state=0),
                 Frame('a103', b'00000000'),
                 Frame('a103', b'000003e8'),
             ]):
            result = session._select('0002', 'Artist', listing, 0, 'Track 0')
        self.assertEqual(result['reported_song']['id'], 1000)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertFalse(session.write_uncertain)

    def test_repeated_matching_status_preserves_progress(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_drain_available'), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive', side_effect=[
                 song_status(1000, 1, 'Track 0', state=0),
                 Frame('a103', b'00000000'),
                 song_status(1000, 1, 'Track 0', state=0),
                 Frame('a103', b'000003e8'),
             ]):
            result = session._select('0002', 'Artist', listing, 0, 'Track 0')
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertFalse(session.write_uncertain)

    def test_non_playing_state_invalidates_progress(self):
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        self._select_with_responses(
            listing, 0, 'Track 0',
            [song_status(1000, 1, 'Track 0', state=0),
             Frame('a103', b'00000000'),
             Frame('a202', b'{"state":1}'),
             Frame('a103', b'000003e8'),
             TimeoutError('timed out')],
        )

    def test_state_zero_after_non_playing_state_requires_new_progress(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ARTIST_TRACKS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_consume_pending'), \
             patch.object(session, '_drain_available'), \
             patch.object(session, '_send'), \
             patch.object(session, '_receive', side_effect=[
                 song_status(1000, 1, 'Track 0', state=0),
                 Frame('a103', b'00000000'),
                 Frame('a202', b'{"state":1}'),
                 Frame('a103', b'000003e8'),
                 Frame('a202', b'{"state":0}'),
                 Frame('a103', b'000003e8'),
                 Frame('a103', b'000007d0'),
             ]):
            result = session._select('0002', 'Artist', listing, 0, 'Track 0')
        self.assertEqual(result['progress_ms'], [1000, 2000])
        self.assertFalse(session.write_uncertain)

    def test_prewrite_drain_failure_does_not_mark_write(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_drain_available', side_effect=ConnectionError('closed')), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ConnectionError):
                session._select('0001', '', listing, 0, 'Track 0')
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_drain_available_completes_partial_frame_within_timeout(self):
        client, server = socket.socketpair()
        try:
            session = self.identified_session()
            session.sock = client
            session.identified = True
            session.identity = 'a599000c0301'
            server.sendall(song_status(1000, 1, 'Track 0', state=0).encode()
                           + Frame('a103', b'000003e8').encode())
            self.assertEqual(session._drain_available(quiet=0.05), 2)
            snapshot = session.playback.snapshot()
            self.assertEqual(snapshot['status']['song']['id'], 1000)
            self.assertEqual(snapshot['progress_ms'], 1000)
            wire = Frame('a103', b'000007d0').encode()
            server.sendall(wire[:5])
            timer = threading.Timer(0.05, lambda: server.sendall(wire[5:]))
            timer.start()
            try:
                session._drain_available(quiet=0.05, partial_timeout=0.5)
            finally:
                timer.cancel()
            self.assertEqual(session.playback.snapshot()['progress_ms'], 2000)
        finally:
            client.close()
            server.close()

    def test_drain_available_incomplete_partial_fails_closed(self):
        client, server = socket.socketpair()
        try:
            session = self.identified_session()
            session.sock = client
            session.identified = True
            session.identity = 'a599000c0301'
            wire = Frame('a103', b'000007d0').encode()
            server.sendall(wire[:5])
            with self.assertRaises(ProtocolError):
                session._drain_available(quiet=0.02, partial_timeout=0.1)
        finally:
            client.close()
            server.close()

    def test_select_partial_prewrite_fails_before_write(self):
        session = self.identified_session()
        session.identified = True
        session.identity = 'a599000c0301'
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_drain_available',
                          side_effect=ProtocolError('partial pre-write frame')), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ProtocolError):
                session._select('0001', '', listing, 0, 'Track 0')
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_drain_available_eof_raises(self):
        client, server = socket.socketpair()
        try:
            session = self.identified_session()
            session.sock = client
            session.identified = True
            session.identity = 'a599000c0301'
            server.close()
            with self.assertRaises(ConnectionError):
                session._drain_available(quiet=0.05)
        finally:
            client.close()

    def test_drain_bounds_and_no_socket(self):
        session = self.identified_session()
        self.assertEqual(session._drain_available(), 0)
        for kwargs in ({'quiet': 0}, {'quiet': 1}, {'max_rounds': 0},
                       {'max_bytes': 0}, {'max_bytes': 1 << 21}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                session._drain_available(**kwargs)

    # --- invalid argument combinations ---

    def test_expected_title_and_id_validation(self):
        session = self.identified_session()
        for title, expected_id in (('', None), (None, None), ('Title', -1),
                                   ('Title', True), ('Title', 1.5), ('Title', '1')):
            with self.subTest(title=title, expected_id=expected_id), \
                 patch.object(session, 'ensure_ready') as ready, \
                 patch.object(session, '_send') as send:
                with self.assertRaises(ValueError):
                    session.play_all(0, title, expected_id=expected_id)
                ready.assert_not_called()
                send.assert_not_called()

    def test_unknown_selector_rejected(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(1000, 'Track 0', 'Artist')]
        )
        with patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session._select('0004', '', listing, 0, 'Track 0')
        send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
