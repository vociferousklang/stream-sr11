import unittest

from streamsr11.observation import (
    Freshness,
    NativePlaybackSequence,
    PlaybackObservationStore,
    Provenance,
)


class FakeClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def song(track_id=1, pos_id=1, title='Track'):
    return {
        'song': {
            'id': track_id,
            'pos_id': pos_id,
            'song_name': title,
            'song_artist_name': 'Artist',
            'song_album_name': 'Album',
        },
        'state': 0,
        'work_mode': 'LOCAL',
    }


class PlaybackObservationTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = PlaybackObservationStore(
            clock=self.clock, track_max_age=5.0, state_max_age=5.0,
            progress_max_age=2.0,
        )
        self.store.mark_connected(1, now=0.0)

    def test_track_state_and_progress_have_independent_timestamps(self):
        self.store.observe_status(song(), now=1.0)
        self.store.observe_progress(1000, now=2.0)
        snap = self.store.snapshot(now=2.0)
        self.assertEqual(snap.track_id, 1)
        self.assertEqual(snap.state, 0)
        self.assertEqual(snap.progress_ms, 1000)
        self.assertEqual(snap.track_freshness, Freshness.FRESH)
        self.assertEqual(snap.state_freshness, Freshness.FRESH)
        self.assertEqual(snap.progress_freshness, Freshness.FRESH)
        self.assertFalse(self.store.may_authorize_write)

    def test_status_duration_is_exposed_as_source_metadata(self):
        update = song()
        update['song']['song_duration_time'] = 240000
        self.store.observe_status(update, now=1.0)
        snap = self.store.snapshot(now=1.0)
        self.assertEqual(snap.duration_ms, 240000)

    def test_progress_does_not_refresh_track_identity_or_state(self):
        self.store.observe_status(song(), now=1.0)
        self.store.observe_progress(1000, now=9.0)
        snap = self.store.snapshot(now=10.0)
        self.assertEqual(snap.track_id, 1)
        self.assertEqual(snap.track_freshness, Freshness.STALE)
        self.assertEqual(snap.state_freshness, Freshness.STALE)
        self.assertEqual(snap.progress_freshness, Freshness.FRESH)
        self.assertTrue(snap.progress_provisional)
        self.assertEqual(snap.progress_observed_at, 9.0)
        self.assertEqual(snap.track_observed_at, 1.0)

    def test_progress_without_track_leaves_identity_unknown(self):
        self.store.observe_progress(1000, now=1.0)
        snap = self.store.snapshot(now=1.0)
        self.assertIsNone(snap.track_id)
        self.assertEqual(snap.track_freshness, Freshness.UNKNOWN)
        self.assertEqual(snap.progress_freshness, Freshness.FRESH)
        self.assertTrue(snap.progress_provisional)

    def test_disconnect_marks_stale_without_implying_stopped(self):
        self.store.observe_status(song(), now=1.0)
        self.store.observe_progress(1000, now=2.0)
        snap = self.store.mark_disconnected(now=3.0)
        self.assertFalse(snap.connected)
        self.assertEqual(snap.state, 0)
        self.assertEqual(snap.state_freshness, Freshness.STALE)
        self.assertEqual(snap.track_freshness, Freshness.STALE)
        self.assertEqual(snap.progress_freshness, Freshness.STALE)
        self.assertIsNone(snap.estimated_progress_ms)

    def test_stale_frames_from_previous_generation_are_ignored(self):
        self.store.observe_status(song(), now=1.0)
        self.store.mark_connected(2, now=2.0)
        accepted = self.store.observe_progress(9000, now=3.0, generation=1)
        self.assertFalse(accepted)
        snap = self.store.snapshot(now=3.0)
        self.assertEqual(snap.generation, 2)
        self.assertIsNone(snap.progress_ms)
        self.assertEqual(snap.stale_frame_count, 1)
        self.assertEqual(snap.track_freshness, Freshness.STALE)
        self.assertEqual(snap.track_provenance, Provenance.CACHED)

    def test_conflicting_track_identity_is_explicit(self):
        self.store.observe_status(song(track_id=1, pos_id=1), now=1.0)
        accepted = self.store.observe_status(song(track_id=1, pos_id=2), now=2.0)
        self.assertFalse(accepted)
        snap = self.store.snapshot(now=2.0)
        self.assertEqual(snap.track_freshness, Freshness.CONFLICTING)
        self.assertEqual(snap.track_provenance, Provenance.CONFLICTING)
        self.assertIn('disagree', snap.conflict_reason)

    def test_track_change_resets_progress_and_unstated_state(self):
        self.store.observe_status(song(track_id=1, pos_id=1), now=1.0)
        self.store.observe_progress(1000, now=2.0)
        update = {'song': {'id': 2, 'pos_id': 1, 'song_name': 'Next'}}
        self.store.observe_status(update, now=3.0)
        snap = self.store.snapshot(now=3.0)
        self.assertEqual(snap.track_id, 2)
        self.assertIsNone(snap.progress_ms)
        self.assertIsNone(snap.state)
        self.assertEqual(snap.progress_freshness, Freshness.UNKNOWN)
        self.assertEqual(snap.state_freshness, Freshness.UNKNOWN)

    def test_estimated_progress_is_labelled_and_requires_fresh_evidence(self):
        self.store.observe_status(song(), now=1.0)
        self.store.observe_progress(1000, now=2.0)
        snap = self.store.snapshot(now=3.0)
        self.assertEqual(snap.estimated_progress_ms, 2000)
        stale = self.store.snapshot(now=20.0)
        self.assertIsNone(stale.estimated_progress_ms)

    def test_invalid_state_is_conflicting_without_authorising_use(self):
        accepted = self.store.observe_status(
            {'song': {'id': 1, 'pos_id': 1}, 'state': 9}, now=1.0,
        )
        self.assertFalse(accepted)
        self.assertEqual(
            self.store.snapshot(now=1.0).state_freshness, Freshness.CONFLICTING,
        )


class NativeSequenceTests(unittest.TestCase):
    def test_sequence_counts_observed_transitions_without_prediction(self):
        clock = FakeClock()
        sequence = NativePlaybackSequence(clock=clock)
        sequence.mark_connected(1, now=0.0)
        first = sequence.observe(1, 1, now=1.0)
        self.assertEqual(first.transition_count, 0)
        same = sequence.observe(1, 1, now=2.0)
        self.assertEqual(same.transition_count, 0)
        changed = sequence.observe(2, 1, now=3.0)
        self.assertEqual(changed.transition_count, 1)
        self.assertEqual(changed.current_track_id, 2)
        self.assertEqual(changed.last_transition_at, 3.0)
        self.assertEqual(changed.freshness, Freshness.FRESH)
        self.assertFalse(hasattr(sequence, 'predict_next'))

    def test_disconnect_stales_sequence_and_ignores_old_generation(self):
        clock = FakeClock()
        sequence = NativePlaybackSequence(clock=clock)
        sequence.mark_connected(1, now=0.0)
        sequence.observe(1, 1, now=1.0)
        stale = sequence.mark_disconnected(now=2.0)
        self.assertFalse(stale.connected)
        self.assertEqual(stale.freshness, Freshness.STALE)
        self.assertEqual(stale.current_track_id, 1)
        ignored = sequence.observe(2, 1, now=3.0, generation=1)
        self.assertEqual(ignored.current_track_id, 1)
        self.assertEqual(ignored.transition_count, 0)
        sequence.mark_connected(2, now=4.0)
        changed = sequence.observe(2, 1, now=5.0)
        self.assertEqual(changed.transition_count, 1)
        self.assertEqual(changed.freshness, Freshness.FRESH)


if __name__ == '__main__':
    unittest.main()
