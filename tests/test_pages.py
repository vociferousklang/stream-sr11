"""Offline tests for isolated read-only page retrieval.

These tests exercise the new page API only; they do not connect it to playback
selection. All exchanges are loopback fakes. No device is contacted.
"""
import json
import unittest
from unittest.mock import patch

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy

from streamsr11.__main__ import jsonable
from streamsr11.library import BrowseContext, PageResult, Track
from streamsr11.local import LocalSession
from streamsr11.protocol import Frame, ProtocolError


def page(reply, total, rows):
    return Frame(reply, f'{total:04x}'.encode() + json.dumps(rows, ensure_ascii=False).encode())


def track_rows(start, count):
    return [
        {'id': 1000 + start + i, 'title': f'Track {start + i}', 'artist': 'Artist'}
        for i in range(count)
    ]


def page_step(command, reply, position, total, rows, suffix=b''):
    offset = (position // 6) * 6
    return (Frame(command, f'{offset:04x}'.encode() + suffix), [page(reply, total, rows)])


class PageTests(unittest.TestCase):
    exchange = legacy.LocalTests.exchange
    identity = legacy.LocalTests.identity

    def run_page(self, step, action):
        return self.exchange(self.identity() + [step], action)

    def test_all_songs_first_middle_final_and_boundary_positions(self):
        total = 443
        rows = track_rows(0, total)
        for position in (0, 5, 6, 17, 18, 255, 256, 342, 442):
            with self.subTest(position=position):
                offset = (position // 6) * 6
                step = page_step('0401', 'a401', position, total, rows[offset:offset + 6])
                result = self.run_page(
                    step,
                    lambda s, p=position: s.all_songs_page(
                        p, expected_id=1000 + p, expected_title=f'Track {p}'
                    ),
                )
                self.assertEqual(result.context, BrowseContext.ALL_SONGS)
                self.assertEqual(result.offset, offset)
                self.assertEqual(result.row_index, position % 6)
                self.assertEqual(result.reported_total, total)
                self.assertEqual(result.expected_page_size, min(6, total - offset))
                self.assertTrue(result.page_complete)
                self.assertTrue(result.isolated)
                self.assertIn('not proof', result.note)
                self.assertEqual(result.target.id, 1000 + position)
                self.assertEqual(result.target.title, f'Track {position}')

    def test_artist_page_exact_suffix(self):
        artist = 'Marlow Fenderquist'
        total = 25
        rows = track_rows(0, total)
        step = page_step('0412', 'a412', 18, total, rows[18:24], artist.encode())
        result = self.run_page(
            step,
            lambda s: s.artist_tracks_page(
                artist, 18, expected_id=1018, expected_title='Track 18'
            ),
        )
        self.assertEqual(result.context, BrowseContext.ARTIST_TRACKS)
        self.assertEqual(result.offset, 18)
        self.assertEqual(result.row_index, 0)
        self.assertEqual(result.target.id, 1018)

    def test_artist_page_utf8_capture_exact_wire(self):
        # Capture evidence: the second observed 87-byte artist
        # request used offset 0006 for the exact UTF-8 name below.
        artist = ("Olle Sand\u00e9rus, Nils Hedmann, Sture Lindgren, "
                  "Ivar Ekstrand & Rolf Petersen")
        total = 11
        ids = (
            2537, 2530, 2531, 2535, 2529, 2528,
            2532, 2534, 2526, 2527, 2536,
        )
        rows = [
            {'id': track_id, 'title': f'Track {track_id}', 'artist': artist}
            for track_id in ids
        ]
        step = page_step(
            '0412', 'a412', 6, total, rows[6:11], artist.encode('utf-8'),
        )
        self.assertEqual(
            step[0].encode(),
            b"041200570006Olle Sand\xc3\xa9rus, Nils Hedmann, Sture Lindgren, "
            b"Ivar Ekstrand & Rolf Petersen",
        )
        result = self.run_page(
            step,
            lambda s: s.artist_tracks_page(
                artist, 6, expected_id=2532, expected_title='Track 2532'
            ),
        )
        self.assertEqual(result.context, BrowseContext.ARTIST_TRACKS)
        self.assertEqual(result.offset, 6)
        self.assertEqual(result.row_index, 0)
        self.assertEqual(result.expected_page_size, 5)
        self.assertEqual(result.target.id, 2532)
        self.assertTrue(all(row.artist == artist for row in result.rows))

    def test_artist_page_broader_unicode_is_offline_only(self):
        # Offline test only: the capture covers one observed artist name.
        artist = 'Fj\u00f6rd'
        rows = [{'id': 1006, 'title': 'Vela', 'artist': artist}]
        step = page_step('0412', 'a412', 0, 1, rows, artist.encode('utf-8'))
        result = self.run_page(
            step,
            lambda s: s.artist_tracks_page(
                artist, 0, expected_id=1006, expected_title='Vela'
            ),
        )
        self.assertEqual(result.target.artist, artist)

    def test_album_page_exact_suffix_and_album(self):
        album = '8260'
        total = 8
        rows = track_rows(0, total)
        step = page_step('0413', 'a413', 7, total, rows[6:8], album.encode())
        result = self.run_page(
            step,
            lambda s: s.album_tracks_page(
                album, 7, expected_id=1007, expected_title='Track 7'
            ),
        )
        self.assertEqual(result.context, BrowseContext.ALBUM_TRACKS)
        self.assertEqual(result.offset, 6)
        self.assertEqual(result.row_index, 1)
        self.assertEqual(result.expected_page_size, 2)
        self.assertEqual(result.target.album, album)

    def test_album_page_utf8_capture_exact_wire(self):
        # Capture evidence: the third observed 33-byte album
        # request used offset 000c for "Bend\u2010Able Keepsakes" (U+2010).
        album = "Bend\u2010Able Keepsakes"
        total = 17
        rows = track_rows(0, total)
        step = page_step(
            '0413', 'a413', 12, total, rows[12:17], album.encode('utf-8'),
        )
        self.assertEqual(
            step[0].encode(),
            b"04130021000cBend\xe2\x80\x90Able Keepsakes",
        )
        result = self.run_page(
            step,
            lambda s: s.album_tracks_page(
                album, 12, expected_id=1012, expected_title='Track 12'
            ),
        )
        self.assertEqual(result.context, BrowseContext.ALBUM_TRACKS)
        self.assertEqual(result.offset, 12)
        self.assertEqual(result.row_index, 0)
        self.assertEqual(result.expected_page_size, 5)
        self.assertEqual(result.target.album, album)
        self.assertNotEqual(result.target.album, "Bend-Able Keepsakes")

    def test_genre_page_exact_suffix(self):
        genre = 'Jazz'
        total = 443
        rows = track_rows(0, total)
        step = page_step('0414', 'a414', 342, total, rows[342:348], genre.encode())
        result = self.run_page(
            step,
            lambda s: s.genre_tracks_page(
                genre, 342, expected_id=1342, expected_title='Track 342'
            ),
        )
        self.assertEqual(result.context, BrowseContext.GENRE_TRACKS)
        self.assertEqual(result.offset, 342)
        self.assertEqual(result.row_index, 0)
        self.assertEqual(result.target.id, 1342)

    def test_genre_page_utf8_capture_exact_wire(self):
        # Capture evidence: the third observed 20-byte genre
        # request used offset 000c for the exact UTF-8 genre below.
        genre = "\u0414\u0436\u0430\u0437"
        total = 18
        ids = (
            2430, 2433, 2445, 2442, 2441, 2439,
            2428, 2435, 2434, 2444, 2432, 2437,
            2438, 2436, 2429, 2431, 2443, 2440,
        )
        rows = [
            {'id': track_id, 'title': f'Track {track_id}', 'artist': 'Artist'}
            for track_id in ids
        ]
        step = page_step(
            '0414', 'a414', 12, total, rows[12:18], genre.encode('utf-8'),
        )
        self.assertEqual(
            step[0].encode(),
            b"04140014000c\xd0\x94\xd0\xb6\xd0\xb0\xd0\xb7",
        )
        result = self.run_page(
            step,
            lambda s: s.genre_tracks_page(
                genre, 12, expected_id=2438, expected_title='Track 2438'
            ),
        )
        self.assertEqual(result.context, BrowseContext.GENRE_TRACKS)
        self.assertEqual(result.offset, 12)
        self.assertEqual(result.row_index, 0)
        self.assertEqual(result.expected_page_size, 6)
        self.assertEqual(result.target.id, 2438)

    def test_genre_page_broader_unicode_is_offline_only(self):
        # Offline test only: the capture covers one observed genre name.
        genre = "\u30b8\u30e3\u30ba"
        rows = [{'id': 1006, 'title': 'Vela', 'artist': 'Artist'}]
        step = page_step('0414', 'a414', 0, 1, rows, genre.encode('utf-8'))
        result = self.run_page(
            step,
            lambda s: s.genre_tracks_page(
                genre, 0, expected_id=1006, expected_title='Vela'
            ),
        )
        self.assertEqual(result.target.id, 1006)

    def test_maximum_valid_position(self):
        total = 0xffff
        rows = [
            {'id': 65532 + i, 'title': f'Track {65532 + i}', 'artist': 'Artist'}
            for i in range(3)
        ]
        step = (Frame('0401', b'fffc'), [page('a401', total, rows)])
        result = self.run_page(
            step,
            lambda s: s.all_songs_page(65534, expected_id=65534,
                                       expected_title='Track 65534'),
        )
        self.assertEqual(result.offset, 65532)
        self.assertEqual(result.row_index, 2)
        self.assertEqual(result.expected_page_size, 3)
        self.assertEqual(result.target.id, 65534)

    def test_position_outside_total_rejected(self):
        total = 8
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 8, total, rows[6:8])
        with self.assertRaises(ValueError):
            self.run_page(step, lambda s: s.all_songs_page(8, expected_title='Track 8'))

    def test_position_65535_outside_four_hex_total_rejected(self):
        total = 0xffff
        rows = [
            {'id': 65532 + i, 'title': f'Track {65532 + i}', 'artist': 'Artist'}
            for i in range(3)
        ]
        step = (Frame('0401', b'fffc'), [page('a401', total, rows)])
        with self.assertRaises(ValueError):
            self.run_page(step, lambda s: s.all_songs_page(65535))

    def test_short_final_page_valid(self):
        total = 8
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 7, total, rows[6:8])
        result = self.run_page(step, lambda s: s.all_songs_page(7))
        self.assertEqual(result.expected_page_size, 2)
        self.assertEqual(len(result.rows), 2)
        self.assertTrue(result.page_complete)

    def test_short_final_page_mismatch_rejected(self):
        total = 8
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 7, total, rows[6:7])
        with self.assertRaises(ProtocolError):
            self.run_page(step, lambda s: s.all_songs_page(7))

    def test_full_page_short_rejected(self):
        total = 12
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 0, total, rows[0:5])
        with self.assertRaises(ProtocolError):
            self.run_page(step, lambda s: s.all_songs_page(0))

    def test_page_too_large_rejected(self):
        total = 7
        rows = track_rows(0, 7)
        step = (Frame('0401', b'0000'), [page('a401', total, rows)])
        with self.assertRaises(ProtocolError):
            self.run_page(step, lambda s: s.all_songs_page(0))

    def test_malformed_json_rejected(self):
        step = (Frame('0401', b'0000'), [Frame('a401', b'0001{')])
        with self.assertRaises(ProtocolError):
            self.run_page(step, lambda s: s.all_songs_page(0))

    def test_invalid_row_schema_rejected(self):
        bad = [{'id': 'not-an-int', 'title': 'x', 'artist': 'y'}]
        step = (Frame('0401', b'0000'), [page('a401', 1, bad)])
        with self.assertRaises(ProtocolError):
            self.run_page(step, lambda s: s.all_songs_page(0))

    def test_expected_id_mismatch_rejected(self):
        total = 8
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 2, total, rows[0:6])
        with self.assertRaises(ValueError):
            self.run_page(step, lambda s: s.all_songs_page(2, expected_id=9999))

    def test_expected_title_mismatch_rejected(self):
        total = 8
        rows = track_rows(0, total)
        step = page_step('0401', 'a401', 2, total, rows[0:6])
        with self.assertRaises(ValueError):
            self.run_page(step, lambda s: s.all_songs_page(2, expected_title='Other'))

    def test_argument_validation_before_request(self):
        session = LocalSession('127.0.0.1')
        for kwargs in (
            {'expected_id': -1},
            {'expected_id': True},
            {'expected_id': 1.5},
            {'expected_id': '1'},
            {'expected_title': ''},
        ):
            with self.subTest(kwargs=kwargs), \
                 patch.object(session, '_request_frame') as request:
                with self.assertRaises(ValueError):
                    session.all_songs_page(0, **kwargs)
                request.assert_not_called()

    def test_position_range_validation_before_request(self):
        session = LocalSession('127.0.0.1')
        for position in (-1, 0x10000, True, 1.5, '2'):
            with self.subTest(position=position), \
                 patch.object(session, '_request_frame') as request:
                with self.assertRaises(ValueError):
                    session.all_songs_page(position)
                request.assert_not_called()

    def test_genre_page_rejects_empty_and_nul_names(self):
        session = LocalSession('127.0.0.1')
        for name in ('', 'Jazz\x00', None):
            with self.subTest(name=name), \
                 patch.object(session, '_request_frame') as request:
                with self.assertRaises(ValueError):
                    session.genre_tracks_page(name, 0)
                request.assert_not_called()

    def test_response_command_validated(self):
        session = LocalSession('127.0.0.1')
        session.identified = True
        session.identity = 'a599000c0301'
        session.session_token = object()
        with patch.object(session, '_request_frame',
                          return_value=Frame('a402', b'0001[]')):
            with self.assertRaises(ProtocolError):
                session.all_songs_page(0)

    def test_timeout_propagates(self):
        session = LocalSession('127.0.0.1')
        session.identified = True
        session.identity = 'a599000c0301'
        session.session_token = object()
        with patch.object(session, '_request_frame', side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):
                session.all_songs_page(0)

    def test_page_result_jsonable(self):
        result = PageResult(
            context=BrowseContext.ALL_SONGS,
            offset=6,
            row_index=1,
            reported_total=8,
            expected_page_size=2,
            rows=(Track(1006, 'Track 6', 'Artist'), Track(1007, 'Track 7', 'Artist')),
            target=Track(1007, 'Track 7', 'Artist'),
            page_complete=True,
        )
        data = jsonable(result)
        json.dumps(data)
        self.assertEqual(data['context'], 'all_songs')
        self.assertEqual(data['target']['title'], 'Track 7')
        self.assertTrue(data['page_complete'])
        self.assertTrue(data['isolated'])


if __name__ == '__main__':
    unittest.main()
