import unittest

from streamsr11.lifecycle import (
    AvailabilityPhase,
    CloseReason,
    ConnectionPhase,
    ConnectionState,
    DeviceAvailabilityTracker,
    LibraryInvalidationReason,
    LibraryPhase,
    LibrarySynchronisationModel,
    StorageInvalidationReason,
    StoragePhase,
    StorageReadinessModel,
)


USB = ({
    'fileName': 'udisk1',
    'filePath': '/tmp/udisk1',
    'isDir': True,
},)


class FakeClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class ConnectionStateTests(unittest.TestCase):
    def test_current_generation_requires_connected_state(self):
        state = ConnectionState(
            phase=ConnectionPhase.IDENTIFIED, generation=4, identity='a599000c0301',
        )
        self.assertTrue(state.connected)
        self.assertTrue(state.is_current_generation(4))
        self.assertFalse(state.is_current_generation(3))
        released = ConnectionState(phase=ConnectionPhase.DISCONNECTED, generation=4)
        self.assertFalse(released.connected)
        self.assertFalse(released.is_current_generation(4))


class AvailabilityTests(unittest.TestCase):
    def test_availability_is_independent_of_storage(self):
        clock = FakeClock()
        availability = DeviceAvailabilityTracker(clock=clock)
        storage = StorageReadinessModel(clock=clock)
        storage.observe_root(USB)
        self.assertEqual(availability.snapshot().phase, AvailabilityPhase.UNKNOWN)
        self.assertEqual(storage.snapshot().phase, StoragePhase.READY)
        availability.mark_discovered(now=1.0, generation=2)
        self.assertEqual(storage.snapshot().phase, StoragePhase.READY)
        self.assertEqual(storage.snapshot().epoch, 0)
        availability.mark_refused(now=2.0, next_probe_at=4.0)
        self.assertEqual(availability.snapshot().last_failure, CloseReason.REFUSED)
        self.assertEqual(storage.snapshot().phase, StoragePhase.READY)


class StorageReadinessTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.storage = StorageReadinessModel(clock=self.clock)

    def test_initial_ready_does_not_increment_epoch(self):
        state = self.storage.observe_root(USB, now=1.0, settings_skipped=True)
        self.assertEqual(state.phase, StoragePhase.READY)
        self.assertEqual(state.epoch, 0)
        self.assertEqual(state.path, '/tmp/udisk1')
        self.assertTrue(state.settings_skipped)

    def test_repeated_ready_root_does_not_increment_epoch(self):
        self.storage.observe_root(USB, now=1.0)
        state = self.storage.observe_root(USB, now=2.0)
        self.assertEqual(state.epoch, 0)

    def test_disappearance_and_reappearance_change_epoch(self):
        self.storage.observe_root(USB, now=1.0)
        absent = self.storage.observe_root((), now=2.0)
        self.assertEqual(absent.phase, StoragePhase.ABSENT)
        self.assertEqual(absent.epoch, 1)
        self.assertEqual(absent.invalidation_reason,
                         StorageInvalidationReason.STORAGE_DISAPPEARED)
        reappeared = self.storage.observe_root(USB, now=3.0)
        self.assertEqual(reappeared.phase, StoragePhase.READY)
        self.assertEqual(reappeared.epoch, 2)
        self.assertEqual(reappeared.invalidation_reason,
                         StorageInvalidationReason.STORAGE_CHANGED)

    def test_device_restart_invalidates_once(self):
        self.storage.observe_root(USB, now=1.0)
        restarted = self.storage.invalidate(
            StorageInvalidationReason.DEVICE_RESTART, now=2.0,
        )
        self.assertEqual(restarted.phase, StoragePhase.INVALIDATED)
        self.assertEqual(restarted.epoch, 1)
        ready = self.storage.observe_root(USB, now=3.0)
        self.assertEqual(ready.phase, StoragePhase.READY)
        self.assertEqual(ready.epoch, 1)

    def test_unrecognised_root_after_ready_changes_epoch(self):
        self.storage.observe_root(USB, now=1.0)
        state = self.storage.observe_root(
            ({'fileName': 'other', 'filePath': '/tmp/other', 'isDir': True},),
            now=2.0,
        )
        self.assertEqual(state.phase, StoragePhase.UNRECOGNISED)
        self.assertEqual(state.epoch, 1)

    def test_cold_and_failure_states_are_explicit(self):
        self.assertEqual(self.storage.begin_check(now=1.0).phase, StoragePhase.CHECKING)
        self.assertEqual(
            self.storage.mark_cold_initialising(now=2.0).phase,
            StoragePhase.COLD_INITIALISING,
        )
        failed = self.storage.mark_failed(now=3.0)
        self.assertEqual(failed.phase, StoragePhase.FAILED)


class LibrarySynchronisationTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.library = LibrarySynchronisationModel(clock=self.clock)

    def complete(self, generation=1, storage_epoch=0):
        self.library.begin_loading(
            'all_songs', generation=generation, storage_epoch=storage_epoch, now=1.0,
        )
        return self.library.mark_complete(
            context='all_songs', reported_total=10, retrieved_count=10, pages=2,
            generation=generation, storage_epoch=storage_epoch, now=2.0,
        )

    def test_ordinary_reconnect_does_not_invalidate_library(self):
        self.assertEqual(self.complete().phase, LibraryPhase.COMPLETE)
        state = self.library.note_connection(2, now=10.0)
        self.assertEqual(state.phase, LibraryPhase.COMPLETE)
        self.assertTrue(state.complete)
        self.assertEqual(state.last_connection_generation, 2)
        self.assertEqual(state.storage_epoch_at_fetch, 0)

    def test_same_storage_epoch_does_not_invalidate(self):
        self.complete(storage_epoch=0)
        state = self.library.note_storage_epoch(
            0, reason=LibraryInvalidationReason.STORAGE_EPOCH_CHANGED, now=3.0,
        )
        self.assertEqual(state.phase, LibraryPhase.COMPLETE)

    def test_changed_storage_epoch_invalidates(self):
        self.complete(storage_epoch=0)
        state = self.library.note_storage_epoch(
            1, reason=LibraryInvalidationReason.STORAGE_EPOCH_CHANGED, now=3.0,
        )
        self.assertEqual(state.phase, LibraryPhase.INVALIDATED)
        self.assertFalse(state.complete)
        self.assertEqual(state.invalidation_reason,
                         LibraryInvalidationReason.STORAGE_EPOCH_CHANGED)

    def test_cached_catalogue_never_authorizes_write(self):
        self.complete()
        self.assertFalse(self.library.may_authorize_write)

    def test_partial_and_stale_are_explicit(self):
        partial = self.library.mark_partial(
            context='all_songs', reason='timeout', reported_total=10,
            retrieved_count=4, pages=1, generation=1, storage_epoch=0, now=1.0,
        )
        self.assertEqual(partial.phase, LibraryPhase.PARTIAL)
        self.assertFalse(partial.complete)
        stale = self.library.mark_stale(
            LibraryInvalidationReason.EXPLICIT_REFRESH, now=2.0,
        )
        self.assertEqual(stale.phase, LibraryPhase.STALE)
        self.assertIsNotNone(stale.stale_since)


if __name__ == '__main__':
    unittest.main()
