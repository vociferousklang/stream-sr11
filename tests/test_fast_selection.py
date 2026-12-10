"""Offline tests for explicitly enabled fast playback selection.

The default production path remains full-context validation. These tests use
loopback fakes or patched sessions only; no device is contacted.
"""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy

from streamsr11.library import (
    BrowseContext, PageResult, PaginationDiagnostics, PaginationResult, Track,
)
from streamsr11.local import LocalSession
from streamsr11.protocol import Frame, ProtocolError
from streamsr11.selection import (
    SelectionEvidence, SelectionMismatchError, SelectionSource, SelectionTarget,
    SelectionTimings,
)

ROOT = Frame('0408', b'0000mnt/')
USB = Frame('a408', b'0001[{"id":1,"fileName":"udisk1","filePath":"/tmp/udisk1","isDir":true}]')
WARM = [(ROOT, [USB])]


def page(reply, total, rows):
    return Frame(reply, f'{total:04x}'.encode() + json.dumps(rows, ensure_ascii=False).encode())


def track_rows(start, count):
    return [
        {'id': 1000 + start + i, 'title': f'Track {start + i}', 'artist': 'Artist'}
        for i in range(count)
    ]


def page_step(command, reply, position, total, rows, suffix=b''):
    offset = (position // 6) * 6
    return (
        Frame(command, f'{offset:04x}'.encode() + suffix),
        [page(reply, total, rows[offset:offset + 6])],
    )


def status_frame(current_id, state=0):
    return Frame('a202', json.dumps({
        'song': {'id': current_id, 'pos_id': 1, 'song_name': 'Current',
                 'song_artist_name': 'Artist'},
        'state': state,
        'work_mode': 'LOCAL',
    }).encode())


def confirmation(track_id, pos_id, title):
    return [
        Frame('a202', json.dumps({
            'song': {'id': track_id, 'pos_id': pos_id, 'song_name': title,
                     'song_artist_name': 'Artist'},
            'state': 2,
            'work_mode': 'LOCAL',
        }).encode()),
        Frame('a202', b'{"state":1}'),
        Frame('a202', b'{"state":0}'),
        Frame('a103', b'00000000'),
        Frame('a103', b'000003e8'),
    ]


def selection_payload(position, selector, suffix=''):
    return f'{position:04x}'.encode() + selector.encode() + suffix.encode()


def complete_listing(context, rows):
    return PaginationResult(
        context=context,
        rows=tuple(rows),
        reported_total=len(rows),
        retrieved_count=len(rows),
        pages=1,
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def page_result(context, position, total, rows, target_id, target_title):
    offset = (position // 6) * 6
    page_rows = tuple(rows[offset:offset + 6])
    return PageResult(
        context=context,
        offset=offset,
        row_index=position % 6,
        reported_total=total,
        expected_page_size=len(page_rows),
        rows=page_rows,
        target=Track(target_id, target_title, 'Artist'),
        page_complete=True,
    )


class FastSelectionTests(unittest.TestCase):
    exchange = legacy.LocalTests.exchange
    identity = legacy.LocalTests.identity

    @staticmethod
    def identified_session():
        session = LocalSession('127.0.0.1')
        session.identified = True
        session.identity = 'a599000c0301'
        session.session_token = object()
        return session

    def run_fast(self, steps, action):
        return self.exchange(self.identity() + WARM + steps, action)

    # --- exact frames for all four contexts ---

    def test_fast_all_songs_exact_frame_and_result(self):
        total = 8
        rows = track_rows(0, total)
        position = 0
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', position, total, rows),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(position, '0001')),
             confirmation(1000, 1, 'Track 0')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_all(position, 'Track 0', expected_id=1000,
                                 expected_total=total, fast=True, page_delay=0),
        )
        self.assertEqual(result['source'], 'targeted_page')
        self.assertEqual(result['selector'], '0001')
        self.assertEqual(result['sent_ascii'], '0100001000000001')
        self.assertEqual(result['prior_id'], 999)
        self.assertEqual(result['prior_track_notifications'], 0)
        self.assertEqual(result['confirmation_state'], 0)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertEqual(result['expected_total'], total)
        self.assertFalse(result['fallback_used'])
        self.assertIsInstance(result['timings'], SelectionTimings)
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)
        self.assertIsNotNone(result['timings'].selection_write_seconds)
        self.assertIsNotNone(result['timings'].matching_status_seconds)
        self.assertIsNotNone(result['timings'].playing_state_seconds)
        self.assertIsNotNone(result['timings'].progress_confirmation_seconds)
        self.assertIsNotNone(result['timings'].total_seconds)
        self.assertIsNotNone(result['timings'].current_identity_seconds)
        self.assertEqual(result['timings'].network_requests, 5)

    def test_fast_artist_exact_frame_position_18(self):
        artist = 'Marlow Fenderquist'
        total = 25
        rows = track_rows(0, total)
        position = 18
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0412', 'a412', position, total, rows, artist.encode()),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(position, '0002', artist)),
             confirmation(1018, 19, 'Track 18')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_artist(artist, position, 'Track 18', expected_id=1018,
                                    expected_total=total, fast=True, page_delay=0),
        )
        self.assertEqual(result['source'], 'targeted_page')
        self.assertEqual(result['context'], 'artist_tracks')
        self.assertEqual(result['sent_ascii'],
                         Frame('0100', selection_payload(position, '0002', artist)).encode().decode())
        self.assertIsNone(result['timings'].context_validation_seconds)
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)

    def test_fast_album_exact_frame_and_ambiguity_check(self):
        album = '8260'
        total = 8
        rows = track_rows(0, total)
        position = 2
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0403', b'0000'), [page('a403', 1, [{'name': album, 'count': total}])]),
            page_step('0413', 'a413', position, total, rows, album.encode()),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(position, '0003', album)),
             confirmation(1002, 3, 'Track 2')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_album(album, position, 'Track 2', expected_id=1002,
                                   expected_total=total, fast=True, page_delay=0),
        )
        self.assertEqual(result['source'], 'targeted_page')
        self.assertEqual(result['context'], 'album_tracks')
        self.assertEqual(result['sent_ascii'], '01000014000200038260')
        self.assertIsNotNone(result['timings'].context_validation_seconds)
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)
        self.assertEqual(result['timings'].network_requests, 6)

    # --- per-connection album listing cache ---

    def album_selection_steps(self, album, total, rows, position, listed, prior=999):
        steps = [(Frame('0202', b''), [status_frame(prior)])]
        if listed:
            steps.append((Frame('0403', b'0000'),
                          [page('a403', 1, [{'name': album, 'count': total}])]))
        steps += [
            page_step('0413', 'a413', position, total, rows, album.encode()),
            (Frame('0202', b''), [status_frame(prior)]),
            (Frame('0100', selection_payload(position, '0003', album)),
             confirmation(1000 + position, position + 1, f'Track {position}')),
        ]
        return steps

    def test_second_album_selection_reuses_album_listing(self):
        album = '8260'
        total = 8
        rows = track_rows(0, total)
        steps = (self.album_selection_steps(album, total, rows, 2, listed=True)
                 + WARM + self.album_selection_steps(album, total, rows, 3, listed=False,
                                                     prior=1002))

        def action(s):
            first = s.play_album(album, 2, 'Track 2', expected_id=1002,
                                 expected_total=total, fast=True, page_delay=0)
            second = s.play_album(album, 3, 'Track 3', expected_id=1003,
                                  expected_total=total, fast=True, page_delay=0)
            return first, second

        first, second = self.run_fast(steps, action)
        self.assertEqual(first['sent_ascii'], '01000014000200038260')
        self.assertEqual(second['sent_ascii'], '01000014000300038260')
        self.assertEqual(first['timings'].network_requests, 6)
        self.assertEqual(second['timings'].network_requests, 5)

    def test_forget_album_listing_lists_again(self):
        album = '8260'
        total = 8
        rows = track_rows(0, total)
        steps = (self.album_selection_steps(album, total, rows, 2, listed=True)
                 + WARM + self.album_selection_steps(album, total, rows, 3, listed=True,
                                                     prior=1002))

        def action(s):
            s.play_album(album, 2, 'Track 2', expected_id=1002,
                         expected_total=total, fast=True, page_delay=0)
            s.forget_album_listing()
            return s.play_album(album, 3, 'Track 3', expected_id=1003,
                                expected_total=total, fast=True, page_delay=0)

        result = self.run_fast(steps, action)
        self.assertEqual(result['timings'].network_requests, 6)

    def test_incomplete_album_listing_is_not_cached(self):
        session = self.identified_session()
        calls = []

        class Listing:
            def __init__(self, complete):
                self.complete = complete

        def fake_albums(**kwargs):
            calls.append(kwargs)
            return Listing(complete=len(calls) > 1)

        session.albums = fake_albums
        self.assertFalse(session._albums_for_selection(5, 0, None).complete)
        self.assertTrue(session._albums_for_selection(5, 0, None).complete)
        self.assertTrue(session._albums_for_selection(5, 0, None).complete)
        self.assertEqual(len(calls), 2)

    def test_fast_genre_exact_frame_position_442(self):
        genre = 'Jazz'
        total = 443
        rows = track_rows(0, total)
        position = 442
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0404', b'0000'), [page('a404', 1, [{'name': genre, 'count': total}])]),
            page_step('0414', 'a414', position, total, rows, genre.encode()),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(position, '000a', genre)),
             confirmation(1442, 443, 'Track 442')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_genre(genre, position, 'Track 442', expected_id=1442,
                                   expected_total=total, fast=True, page_delay=0),
        )
        self.assertEqual(result['source'], 'targeted_page')
        self.assertEqual(result['context'], 'genre_tracks')
        self.assertEqual(result['sent_ascii'], '0100001401ba000aJazz')
        self.assertIsNotNone(result['timings'].context_validation_seconds)

    def test_fast_first_middle_final_and_large_positions(self):
        total = 2979
        rows = track_rows(0, total)
        for position in (0, 5, 6, 17, 18, 255, 256, 342, 442, 1890, 2978):
            with self.subTest(position=position):
                target_id = 1000 + position
                steps = [
                    (Frame('0202', b''), [status_frame(999)]),
                    page_step('0401', 'a401', position, total, rows),
                    (Frame('0202', b''), [status_frame(999)]),
                    (Frame('0100', selection_payload(position, '0001')),
                     confirmation(target_id, position + 1, f'Track {position}')),
                ]
                result = self.run_fast(
                    steps,
                    lambda s, p=position, i=target_id: s.play_all(
                        p, f'Track {p}', expected_id=i, expected_total=total,
                        fast=True, page_delay=0,
                    ),
                )
                self.assertEqual(result['position'], position)
                self.assertEqual(result['pos_id'], position + 1)
                self.assertEqual(result['track'].id, target_id)
                self.assertEqual(result['evidence'].page_offset, (position // 6) * 6)
                self.assertEqual(result['evidence'].page_row_index, position % 6)
                self.assertEqual(result['source'], 'targeted_page')

    def test_fast_expected_total_optional_uses_page_total(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, rows),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(0, '0001')),
             confirmation(1000, 1, 'Track 0')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_all(0, 'Track 0', expected_id=1000, fast=True, page_delay=0),
        )
        self.assertEqual(result['expected_total'], total)

    # --- stale or inconsistent mappings ---

    def test_fast_changed_total_rejected(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, rows),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=9, fast=True, page_delay=0),
            )

    def test_fast_wrong_id_rejected_before_write(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['id'] = 9999
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True, page_delay=0),
            )

    def test_fast_wrong_title_rejected_before_write(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['title'] = 'Other'
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True, page_delay=0),
            )

    def test_fast_duplicate_album_rejected_before_page(self):
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0403', b'0000'),
             [page('a403', 2, [{'name': '8260', 'count': 1},
                               {'name': '8260', 'count': 2}])]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_album('8260', 0, 'Track 0', expected_id=1000,
                                       fast=True, page_delay=0),
            )

    def test_fast_missing_album_rejected_before_page(self):
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0403', b'0000'),
             [page('a403', 1, [{'name': 'Other', 'count': 1}])]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_album('8260', 0, 'Track 0', expected_id=1000,
                                       fast=True, page_delay=0),
            )

    # --- album name vouched for by the catalogue ---

    def verified_album(self, steps, *, position=2, title='Track 2',
                       track_id=1002, total=8):
        return self.run_fast(
            steps,
            lambda s: s.play_album('8260', position, title, expected_id=track_id,
                                   expected_total=total, fast=True, page_delay=0,
                                   context_name_verified=True),
        )

    def test_verified_album_skips_only_the_album_listing(self):
        steps = self.album_selection_steps('8260', 8, track_rows(0, 8), 2,
                                           listed=False)
        result = self.verified_album(steps)
        self.assertEqual(result['sent_ascii'], '01000014000200038260')
        self.assertEqual(result['source'], 'targeted_page')
        self.assertIsNone(result['timings'].context_validation_seconds)
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)
        self.assertEqual(result['timings'].network_requests, 5)

    def test_verified_album_is_refused_when_the_device_page_differs(self):
        rows = track_rows(0, 8)
        page_only = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0413', 'a413', 2, 8, rows, b'8260'),
        ]
        # No 0100 step: sending anything would fail the scripted exchange.
        for changed in ({'track_id': 1234}, {'title': 'Other'}, {'total': 9}):
            with self.subTest(**changed):
                with self.assertRaises(SelectionMismatchError):
                    self.verified_album(page_only, **changed)

    def test_verified_album_does_not_remember_a_listing(self):
        rows = track_rows(0, 8)
        steps = (self.album_selection_steps('8260', 8, rows, 2, listed=False)
                 + WARM + self.album_selection_steps('8260', 8, rows, 3,
                                                     listed=True, prior=1002))

        def action(s):
            s.play_album('8260', 2, 'Track 2', expected_id=1002, expected_total=8,
                         fast=True, page_delay=0, context_name_verified=True)
            return s.play_album('8260', 3, 'Track 3', expected_id=1003,
                                expected_total=8, fast=True, page_delay=0)

        self.assertEqual(self.run_fast(steps, action)['timings'].network_requests, 6)

    def test_verified_album_requires_fast_identity_and_total(self):
        valid = dict(expected_id=1002, expected_total=8, fast=True)
        for bad in ({'fast': False}, {'expected_id': None}, {'expected_total': None},
                    {'context_name_verified': 1}):
            with self.subTest(**bad):
                session = LocalSession('127.0.0.1')
                options = {'context_name_verified': True, **valid, **bad}
                with self.assertRaises(ValueError):
                    session.play_album('8260', 2, 'Track 2', **options)

    def test_fast_duplicate_genre_rejected_before_page(self):
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0404', b'0000'),
             [page('a404', 2, [{'name': 'Jazz', 'count': 1},
                               {'name': 'Jazz', 'count': 2}])]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_genre('Jazz', 0, 'Track 0', expected_id=1000,
                                       fast=True, page_delay=0),
            )

    def test_fast_missing_genre_rejected_before_page(self):
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0404', b'0000'),
             [page('a404', 1, [{'name': 'Other', 'count': 1}])]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_genre('Jazz', 0, 'Track 0', expected_id=1000,
                                       fast=True, page_delay=0),
            )

    # --- current-track and identity safeguards ---

    def test_fast_same_track_rejected_before_page(self):
        steps = [(Frame('0202', b''), [status_frame(1000)])]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000, fast=True),
            )

    def test_fast_unknown_current_identity_rejected(self):
        for payload in (b'', b'{"state":0}', b'{"work_mode":"LOCAL"}'):
            with self.subTest(payload=payload):
                steps = [(Frame('0202', b''), [Frame('a202', payload)])]
                with self.assertRaises(ValueError):
                    self.run_fast(
                        steps,
                        lambda s: s.play_all(0, 'Track 0', expected_id=1000, fast=True),
                    )

    def test_fast_requires_expected_id_before_readiness(self):
        session = self.identified_session()
        with patch.object(session, 'ensure_ready') as ready, \
             patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session.play_all(0, 'Track 0', fast=True)
        ready.assert_not_called()
        send.assert_not_called()

    def test_fast_option_validation_before_readiness(self):
        session = self.identified_session()
        for kwargs in (
            {'fast': False, 'fallback_to_full': True},
            {'fast': True, 'expected_total': -1},
            {'fast': 'yes'},
            {'fast': False, 'fallback_to_full': 'yes'},
        ):
            with self.subTest(kwargs=kwargs), \
                 patch.object(session, 'ensure_ready') as ready, \
                 patch.object(session, '_send') as send:
                with self.assertRaises(ValueError):
                    session.play_all(0, 'Track 0', expected_id=1000, **kwargs)
                ready.assert_not_called()
                send.assert_not_called()

    # --- explicit pre-write fallback (protocol/page inconsistency only) ---

    def test_fast_explicit_fallback_to_full_context_on_page_inconsistency(self):
        total = 8
        rows = track_rows(0, total)
        short_page = rows[0:5]  # expected 6 rows -> ProtocolError, not an identity mismatch
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, short_page),
            (Frame('0401', b'0000'), [page('a401', total, rows[0:6])]),
            (Frame('0401', b'0006'), [page('a401', total, rows[6:8])]),
            (Frame('0202', b''), [status_frame(999)]),
            (Frame('0100', selection_payload(0, '0001')),
             confirmation(1000, 1, 'Track 0')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                 expected_total=total, fast=True,
                                 fallback_to_full=True, page_delay=0),
        )
        self.assertTrue(result['fallback_used'])
        self.assertEqual(result['source'], 'full_listing')
        self.assertIn('page size', result['fallback_reason'])
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)
        self.assertIsNotNone(result['timings'].context_validation_seconds)

    def test_fast_no_automatic_fallback_on_page_inconsistency(self):
        total = 8
        rows = track_rows(0, total)
        short_page = rows[0:5]
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, short_page),
        ]
        with self.assertRaises(ProtocolError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True,
                                     fallback_to_full=False, page_delay=0),
            )

    def test_fast_explicit_id_mismatch_does_not_fallback(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['id'] = 9999
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True,
                                     fallback_to_full=True, page_delay=0),
            )

    def test_fast_explicit_title_mismatch_does_not_fallback(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['title'] = 'Other'
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True,
                                     fallback_to_full=True, page_delay=0),
            )

    def test_fast_explicit_total_mismatch_does_not_fallback(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, rows),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=7, fast=True,
                                     fallback_to_full=True, page_delay=0),
            )

    def test_fast_explicit_position_mismatch_does_not_fallback(self):
        total = 1
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 1, total, rows),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(1, 'Track 1', expected_id=1001,
                                     expected_total=total, fast=True,
                                     fallback_to_full=True, page_delay=0),
            )

    # --- pre-write failures and no post-write retry ---

    def test_fast_page_connection_refused_before_write(self):
        for exc in (ConnectionError('refused'), TimeoutError('timed out')):
            with self.subTest(exc=type(exc).__name__):
                session = self.identified_session()
                with patch.object(session, 'ensure_ready', return_value={}), \
                     patch.object(session, 'status', return_value={
                         'work_mode': 'LOCAL', 'song': {'id': 999}}), \
                     patch.object(session, 'all_songs_page', side_effect=exc), \
                     patch.object(session, '_send') as send:
                    with self.assertRaises(type(exc)):
                        session.play_all(0, 'Track 0', expected_id=1000, fast=True)
                send.assert_not_called()
                self.assertFalse(session.selection_attempted)
                self.assertFalse(session.write_uncertain)

    def test_fast_partial_prewrite_frame_fails_before_write(self):
        session = self.identified_session()
        page = page_result(BrowseContext.ALL_SONGS, 0, 1,
                           track_rows(0, 1), 1000, 'Track 0')
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'status', return_value={
                 'work_mode': 'LOCAL', 'song': {'id': 999}}), \
             patch.object(session, 'all_songs_page', return_value=page), \
             patch.object(session, '_drain_available',
                          side_effect=ProtocolError('partial pre-write frame')), \
             patch.object(session, '_send') as send:
            with self.assertRaises(ProtocolError):
                session.play_all(0, 'Track 0', expected_id=1000, fast=True)
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_fast_no_retry_after_uncertain_write(self):
        session = self.identified_session()
        page = page_result(BrowseContext.ALL_SONGS, 0, 1,
                           track_rows(0, 1), 1000, 'Track 0')
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'status', return_value={
                 'work_mode': 'LOCAL', 'song': {'id': 999}}), \
             patch.object(session, 'all_songs_page', return_value=page), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive', side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):
                session.play_all(0, 'Track 0', expected_id=1000, fast=True)
            self.assertTrue(session.selection_attempted)
            self.assertTrue(session.write_uncertain)
            with self.assertRaises(RuntimeError):
                session.play_all(0, 'Track 0', expected_id=1000, fast=True)
            self.assertEqual(send.call_count, 1)

    # --- hardened confirmation conflict handling ---

    def _target(self, session, target_id=1000, title='Track 0'):
        session._begin_operation()
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(target_id, title, 'Artist')]
        )
        return session._resolve_full_target(
            BrowseContext.ALL_SONGS, None, 0, title, target_id, 1,
            listing, '0001', '',
        )

    def test_fast_prior_track_notification_is_ignored_before_match(self):
        session = self.identified_session()
        target = self._target(session)
        prior = status_frame(999)
        match = Frame('a202', json.dumps({
            'song': {'id': 1000, 'pos_id': 1, 'song_name': 'Track 0',
                     'song_artist_name': 'Artist'},
            'state': 0, 'work_mode': 'LOCAL',
        }).encode())
        with patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=[prior, match, Frame('a103', b'00000000'),
                                       Frame('a103', b'000003e8')]):
            result = session._execute_selection(target, prior_id=999)
        self.assertEqual(result['prior_track_notifications'], 1)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertFalse(session.write_uncertain)
        self.assertEqual(send.call_count, 1)

    def test_fast_material_conflict_after_match_fails_closed(self):
        session = self.identified_session()
        target = self._target(session)
        match = Frame('a202', json.dumps({
            'song': {'id': 1000, 'pos_id': 1, 'song_name': 'Track 0',
                     'song_artist_name': 'Artist'},
            'state': 0, 'work_mode': 'LOCAL',
        }).encode())
        other = status_frame(777)
        with patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=[match, Frame('a103', b'00000000'), other]):
            with self.assertRaises(ProtocolError):
                session._execute_selection(target, prior_id=999)
        self.assertTrue(session.write_uncertain)
        self.assertEqual(send.call_count, 1)

    def test_fast_delayed_prior_after_match_fails_closed(self):
        session = self.identified_session()
        target = self._target(session)
        match = Frame('a202', json.dumps({
            'song': {'id': 1000, 'pos_id': 1, 'song_name': 'Track 0',
                     'song_artist_name': 'Artist'},
            'state': 0, 'work_mode': 'LOCAL',
        }).encode())
        with patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=[match, Frame('a103', b'00000000'),
                                       status_frame(999)]):
            with self.assertRaises(ProtocolError):
                session._execute_selection(target, prior_id=999)
        self.assertTrue(session.write_uncertain)
        self.assertEqual(send.call_count, 1)

    def test_unverified_selection_target_rejected(self):
        with self.assertRaises(ValueError):
            SelectionTarget(
                device_identity='a599000c0301',
                context=BrowseContext.ALL_SONGS,
                context_name=None,
                position=0,
                track=Track(1000, 'Track 0', 'Artist'),
                expected_id=1000,
                expected_title='Track 0',
                expected_total=1,
                selector='0001',
                suffix='',
                evidence=SelectionEvidence(
                    source=SelectionSource.FULL_LISTING, reported_total=1
                ),
            )

    def test_target_bound_to_current_identity(self):
        session = self.identified_session()
        target = self._target(session)
        session.identity = 'a599000c0999'
        with patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session._execute_selection(target)
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_full_context_default_timings_and_source(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0401', b'0000'), [page('a401', total, rows[0:6])]),
            (Frame('0401', b'0006'), [page('a401', total, rows[6:8])]),
            (Frame('0100', selection_payload(0, '0001')),
             confirmation(1000, 1, 'Track 0')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                 expected_total=total, fast=False, page_delay=0),
        )
        self.assertEqual(result['source'], 'full_listing')
        self.assertFalse(result['fallback_used'])
        self.assertIsNotNone(result['timings'].context_validation_seconds)
        self.assertIsNone(result['timings'].page_retrieval_seconds)

    def test_fast_final_current_identity_same_track_rejected(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, rows),
            (Frame('0202', b''), [status_frame(1000)]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True, page_delay=0),
            )

    def test_fast_final_current_identity_unknown_rejected(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, rows),
            (Frame('0202', b''), [Frame('a202', b'')]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True, page_delay=0),
            )

    def test_fast_fallback_final_same_track_rejected(self):
        total = 8
        rows = track_rows(0, total)
        short_page = rows[0:5]
        steps = [
            (Frame('0202', b''), [status_frame(999)]),
            page_step('0401', 'a401', 0, total, short_page),
            (Frame('0401', b'0000'), [page('a401', total, rows[0:6])]),
            (Frame('0401', b'0006'), [page('a401', total, rows[6:8])]),
            (Frame('0202', b''), [status_frame(1000)]),
        ]
        with self.assertRaises(ValueError):
            self.run_fast(
                steps,
                lambda s: s.play_all(0, 'Track 0', expected_id=1000,
                                     expected_total=total, fast=True,
                                     fallback_to_full=True, page_delay=0),
            )

    def test_target_from_previous_session_rejected(self):
        first = self.identified_session()
        target = self._target(first)
        second = self.identified_session()
        second._begin_operation()
        with patch.object(second, '_send') as send:
            with self.assertRaises(ValueError):
                second._execute_selection(target)
        send.assert_not_called()
        self.assertFalse(second.selection_attempted)
        self.assertFalse(second.write_uncertain)

    def test_target_from_previous_operation_rejected(self):
        session = self.identified_session()
        target = self._target(session)
        session._begin_operation()
        with patch.object(session, '_send') as send:
            with self.assertRaises(ValueError):
                session._execute_selection(target)
        send.assert_not_called()
        self.assertFalse(session.selection_attempted)
        self.assertFalse(session.write_uncertain)

    def test_full_path_conflict_resets_and_allows_later_match(self):
        session = self.identified_session()
        listing = complete_listing(
            BrowseContext.ALL_SONGS, [Track(1000, 'Track 0', 'Artist')]
        )
        match = Frame('a202', json.dumps({
            'song': {'id': 1000, 'pos_id': 1, 'song_name': 'Track 0',
                     'song_artist_name': 'Artist'},
            'state': 0, 'work_mode': 'LOCAL',
        }).encode())
        other = status_frame(777)
        with patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=[match, Frame('a103', b'00000000'), other,
                                       match, Frame('a103', b'00000000'),
                                       Frame('a103', b'000003e8')]):
            result = session._select('0001', '', listing, 0, 'Track 0',
                                     expected_id=1000)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertGreaterEqual(result['material_conflicts'], 1)
        self.assertFalse(session.write_uncertain)
        self.assertEqual(send.call_count, 1)


class ColdStartTargetedSelectionTests(FastSelectionTests):
    def test_cold_start_targeted_all_songs_6750_tracks(self):
        total = 6750
        rows = track_rows(0, total)
        position = 6000
        target_id = 1000 + position
        steps = [
            (Frame('0202', b''), [Frame('a202', b'')]),
            page_step('0401', 'a401', position, total, rows),
            (Frame('0100', selection_payload(position, '0001')),
             confirmation(target_id, position + 1, f'Track {position}')),
        ]
        result = self.run_fast(
            steps,
            lambda s: s.play_all(
                position, f'Track {position}', expected_id=target_id,
                expected_total=total, fast=True, allow_cold_start=True,
                page_delay=0,
            ),
        )
        self.assertIsNone(result['prior_id'])
        self.assertEqual(result['source'], 'targeted_page')
        self.assertEqual(
            result['sent_ascii'], f'01000010{position:04x}0001',
        )
        self.assertEqual(result['confirmation_state'], 0)
        self.assertEqual(result['progress_ms'], [0, 1000])
        self.assertEqual(result['evidence'].page_offset, (position // 6) * 6)
        self.assertEqual(result['evidence'].page_row_index, position % 6)
        self.assertEqual(result['timings'].network_requests, 4)
        self.assertIsNotNone(result['timings'].page_retrieval_seconds)
        self.assertIsNotNone(result['timings'].selection_write_seconds)
        self.assertIsNotNone(result['timings'].progress_confirmation_seconds)

    def test_cold_start_after_empty_storage_readiness(self):
        total = 8
        rows = track_rows(0, total)
        steps = (
            self.identity()
            + legacy.LocalTests.ready_steps(self)
            + [
                (Frame('0202', b''), [Frame('a202', b'')]),
                page_step('0401', 'a401', 0, total, rows),
                (Frame('0100', selection_payload(0, '0001')),
                 confirmation(1000, 1, 'Track 0')),
            ]
        )
        result = self.exchange(
            steps,
            lambda s: s.play_all(
                0, 'Track 0', expected_id=1000, expected_total=total,
                fast=True, allow_cold_start=True, page_delay=0,
            ),
        )
        self.assertTrue(result['readiness']['ready'])
        self.assertEqual(
            result['readiness']['readiness_path'],
            'cold-settings-initialised',
        )
        self.assertIsNone(result['prior_id'])
        self.assertEqual(result['source'], 'targeted_page')

    def test_cold_start_wrong_id_rejected_before_write(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['id'] = 9999
        steps = [
            (Frame('0202', b''), [Frame('a202', b'')]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(
                    0, 'Track 0', expected_id=1000, expected_total=total,
                    fast=True, allow_cold_start=True, page_delay=0,
                ),
            )

    def test_cold_start_wrong_title_rejected_before_write(self):
        total = 8
        rows = track_rows(0, total)
        bad = [dict(row) for row in rows]
        bad[0]['title'] = 'Other'
        steps = [
            (Frame('0202', b''), [Frame('a202', b'')]),
            page_step('0401', 'a401', 0, total, bad),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(
                    0, 'Track 0', expected_id=1000, expected_total=total,
                    fast=True, allow_cold_start=True, page_delay=0,
                ),
            )

    def test_cold_start_wrong_total_rejected_before_write(self):
        total = 8
        rows = track_rows(0, total)
        steps = [
            (Frame('0202', b''), [Frame('a202', b'')]),
            page_step('0401', 'a401', 0, total, rows),
        ]
        with self.assertRaises(SelectionMismatchError):
            self.run_fast(
                steps,
                lambda s: s.play_all(
                    0, 'Track 0', expected_id=1000, expected_total=total + 1,
                    fast=True, allow_cold_start=True, page_delay=0,
                ),
            )

    def test_cold_start_wrong_position_rejected(self):
        session = self.identified_session()
        session._begin_operation()
        rows = track_rows(0, 8)
        page = page_result(
            BrowseContext.ALL_SONGS, 0, 8, rows, 1000, 'Track 0',
        )
        bad = replace(page, offset=6)
        with self.assertRaises(SelectionMismatchError):
            session._resolve_page_target(
                BrowseContext.ALL_SONGS, None, 0, 'Track 0', 1000, 8,
                bad, '0001', '',
            )

    def test_cold_start_uncertain_write_is_marked_uncertain(self):
        session = self.identified_session()
        page = page_result(
            BrowseContext.ALL_SONGS, 0, 1, track_rows(0, 1), 1000, 'Track 0',
        )
        with patch.object(session, 'ensure_ready', return_value={}), \
             patch.object(session, 'status', return_value={}), \
             patch.object(session, 'all_songs_page', return_value=page), \
             patch.object(session, '_send') as send, \
             patch.object(session, '_receive',
                          side_effect=TimeoutError('timed out')):
            with self.assertRaises(TimeoutError):
                session.play_all(
                    0, 'Track 0', expected_id=1000, fast=True,
                    allow_cold_start=True,
                )
            self.assertTrue(session.selection_attempted)
            self.assertTrue(session.write_uncertain)
            with self.assertRaises(RuntimeError):
                session.play_all(
                    0, 'Track 0', expected_id=1000, fast=True,
                    allow_cold_start=True,
                )
            self.assertEqual(send.call_count, 1)


if __name__ == '__main__':
    unittest.main()
