"""Offline tests for the persistent music-library engine."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from streamsr11.library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from streamsr11.library_import import (
    CatalogueImporter,
    CatalogueSnapshot,
    ImportState,
    normalize_text,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_query import LibraryQuery
from streamsr11.library_store import (
    AmbiguousEntityError,
    DeviceProfile,
    LibraryConflictError,
    LibraryNotFoundError,
    LibraryStore,
    StorageGeneration,
    UnsupportedLibrarySchemaError,
)


FIXTURE = Path(__file__).parent / "fixtures" / "library-engine.json"


def pagination(context, payload, row_type, *, album=None, complete=None,
               reason=None, reported_total=None, pages=None):
    rows = []
    for raw in payload["rows"]:
        if row_type is Track:
            rows.append(Track(
                id=raw["id"],
                title=raw["title"],
                artist=raw["artist"],
                album=raw.get("album", album),
                metadata=raw.get("metadata", {}),
            ))
        elif row_type is Album:
            rows.append(Album(raw["name"], raw["count"], raw.get("metadata", {})))
        elif row_type is Artist:
            rows.append(Artist(raw["name"], raw["count"], raw.get("metadata", {})))
        elif row_type is Genre:
            rows.append(Genre(raw["name"], raw["count"], raw.get("metadata", {})))
        else:
            raise AssertionError(row_type)
    total = payload.get("reported_total", len(rows)) if reported_total is None else reported_total
    page_count = payload.get("pages", 1) if pages is None else pages
    return PaginationResult(
        context=context,
        rows=tuple(rows),
        reported_total=total,
        retrieved_count=len(rows),
        pages=page_count,
        complete=payload.get("complete", True) if complete is None else complete,
        reason=payload.get("reason") if reason is None else reason,
        diagnostics=PaginationDiagnostics(
            page_sizes=tuple(), offsets=tuple(), duplicate_ids=tuple(),
            repeated_page=False, elapsed_seconds=0.0, stopped_reason=reason,
        ),
    )


def fixture_snapshot(*, device=None, storage=None):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return CatalogueSnapshot(
        device=device or DeviceProfile(**data["device"]),
        storage=storage or StorageGeneration(**data["storage"]),
        all_songs=pagination(
            BrowseContext.ALL_SONGS, data["all_songs"], Track,
        ),
        albums=pagination(BrowseContext.ALBUM, data["albums"], Album),
        artists=pagination(BrowseContext.ARTIST, data["artists"], Artist),
        genres=pagination(BrowseContext.GENRE, data["genres"], Genre),
        album_tracks={
            name: pagination(
                BrowseContext.ALBUM_TRACKS, payload, Track, album=name,
            )
            for name, payload in data["album_tracks"].items()
        },
        artist_tracks={
            name: pagination(
                BrowseContext.ARTIST_TRACKS, payload, Track,
            )
            for name, payload in data["artist_tracks"].items()
        },
        genre_tracks={
            name: pagination(
                BrowseContext.GENRE_TRACKS, payload, Track,
            )
            for name, payload in data["genre_tracks"].items()
        },
    )


def simple_result(context, rows, *, total=None, complete=True, reason=None):
    return PaginationResult(
        context=context,
        rows=tuple(rows),
        reported_total=len(rows) if total is None else total,
        retrieved_count=len(rows),
        pages=1,
        complete=complete,
        reason=reason,
        diagnostics=PaginationDiagnostics(),
    )


class _AdvancingClock:
    """Clock that advances one second per call so mixed timestamps are visible."""

    def __init__(self):
        self._current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        value = self._current
        self._current += timedelta(seconds=1)
        return value


class LibraryStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "library.sqlite"

    def test_create_reopen_schema_and_reserved_tables(self):
        store = LibraryStore(self.path).open()
        try:
            self.assertEqual(store.schema_version, 1)
            self.assertEqual(
                store.connection.execute("PRAGMA application_id").fetchone()[0],
                0x54414C42,
            )
            migrations = store.connection.execute(
                "SELECT version, description FROM schema_migrations"
            ).fetchall()
            self.assertEqual([row["version"] for row in migrations], [1])
            tables = {
                row["name"] for row in store.connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            for name in (
                "devices", "storage_generations", "catalogue_generations",
                "import_sessions", "tracks", "artists", "albums", "genres",
                "track_positions", "playback_mappings", "metadata_provenance",
                "library_entities", "user_favourites", "user_playlists",
                "user_playlist_items", "user_listening_history",
                "artwork_references", "metadata_enrichment",
            ):
                self.assertIn(name, tables)
            for name in (
                "user_favourites", "user_playlists", "user_playlist_items",
                "user_listening_history", "artwork_references",
                "metadata_enrichment",
            ):
                self.assertEqual(
                    store.connection.execute(
                        f"SELECT COUNT(*) FROM {name}"
                    ).fetchone()[0],
                    0,
                )
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        finally:
            store.close()

        reopened = LibraryStore(self.path).open()
        try:
            self.assertEqual(reopened.schema_version, 1)
            self.assertEqual(
                reopened.connection.execute(
                    "SELECT COUNT(*) FROM schema_migrations"
                ).fetchone()[0],
                1,
            )
        finally:
            reopened.close()

    def test_unsupported_schema_version_fails_closed(self):
        store = LibraryStore(self.path).open()
        store.close()
        connection = sqlite3.connect(str(self.path))
        try:
            connection.execute("PRAGMA user_version = 999")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(UnsupportedLibrarySchemaError):
            LibraryStore(self.path).open()

    def test_device_upsert_and_storage_generations(self):
        with LibraryStore(self.path).open() as store:
            first = store.ensure_device(DeviceProfile(
                "device-a", display_name="First", host="127.0.0.1", port=12100,
            ))
            second = store.ensure_device(DeviceProfile(
                "device-a", display_name="Updated",
            ))
            self.assertEqual(first, second)
            row = store.connection.execute(
                "SELECT display_name, host, port FROM devices WHERE id = ?",
                (first,),
            ).fetchone()
            self.assertEqual(row["display_name"], "Updated")
            self.assertEqual(row["host"], "127.0.0.1")
            self.assertEqual(row["port"], 12100)
            storage_one = store.ensure_storage_generation(
                first, StorageGeneration(1, "udisk1"),
            )
            storage_two = store.ensure_storage_generation(
                first, StorageGeneration(2, "udisk2"),
            )
            self.assertNotEqual(storage_one, storage_two)
            self.assertEqual(
                store.connection.execute(
                    "SELECT COUNT(*) FROM storage_generations WHERE device_id = ?",
                    (first,),
                ).fetchone()[0],
                2,
            )

    def test_music_library_facade(self):
        with MusicLibrary(self.path) as library:
            result = library.import_catalogue(fixture_snapshot())
            self.assertEqual(result.state, ImportState.COMPLETE)
            self.assertEqual(library.schema_version, 1)
            self.assertEqual(library.query.stats().track_count, 10)
            self.assertEqual(
                library.query_for("fixture-sr11").stats().track_count, 10,
            )

    def test_interrupted_import_session_is_recovered_on_reopen(self):
        store = LibraryStore(self.path).open()
        device_id = store.ensure_device(DeviceProfile("device-a"))
        storage_id = store.ensure_storage_generation(
            device_id, StorageGeneration(1, "udisk1"),
        )
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO import_sessions("
                "device_id, storage_generation_id, state, started_at, created_at"
                ") VALUES (?, ?, 'running', ?, ?)",
                (device_id, storage_id, store.now(), store.now()),
            )
        store.close()
        reopened = LibraryStore(self.path).open()
        try:
            row = reopened.connection.execute(
                "SELECT state, reason FROM import_sessions"
            ).fetchone()
            self.assertEqual(row["state"], "failed")
            self.assertEqual(row["reason"], "interrupted")
        finally:
            reopened.close()


class CatalogueImportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "library.sqlite"
        self.store = LibraryStore(self.path).open()
        self.addCleanup(self.store.close)
        self.importer = CatalogueImporter(self.store)
        self.query = LibraryQuery(self.store)

    def test_complete_import_publishes_one_generation(self):
        result = self.importer.import_catalogue(fixture_snapshot())
        self.assertEqual(result.state, ImportState.COMPLETE)
        self.assertTrue(result.success)
        self.assertIsNotNone(result.generation_id)
        stats = self.query.stats()
        self.assertEqual(stats.generation_id, result.generation_id)
        self.assertTrue(stats.complete)
        self.assertTrue(stats.is_current)
        self.assertEqual(stats.track_count, 10)
        self.assertEqual(stats.album_count, 4)
        self.assertEqual(stats.artist_count, 8)
        self.assertEqual(stats.genre_count, 3)
        self.assertEqual(stats.ambiguous_album_names, 1)
        self.assertEqual(stats.reported_total, 10)
        self.assertEqual(stats.retrieved_count, 10)
        self.assertEqual(
            stats.contexts,
            ("album_tracks", "all_songs", "artist_tracks", "genre_tracks"),
        )
        freshness = self.query.freshness()
        self.assertEqual(freshness.generation_id, result.generation_id)
        self.assertTrue(freshness.complete)
        self.assertTrue(freshness.is_current)
        self.assertEqual(freshness.reported_total, 10)
        self.assertIsNotNone(freshness.fingerprint)
        session = self.store.connection.execute(
            "SELECT state, catalogue_generation_id FROM import_sessions"
        ).fetchone()
        self.assertEqual(session["state"], "complete")
        self.assertEqual(session["catalogue_generation_id"], result.generation_id)
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM playback_mappings WHERE generation_id = ?",
                (result.generation_id,),
            ).fetchone()[0],
            18,
        )

    def test_publication_records_one_completion_timestamp(self):
        clock = _AdvancingClock()
        path = Path(self._tmp.name) / "clock.sqlite"
        store = LibraryStore(path, clock=clock).open()
        self.addCleanup(store.close)
        result = CatalogueImporter(store).import_catalogue(fixture_snapshot())
        self.assertEqual(result.state, ImportState.COMPLETE)
        generation = store.connection.execute(
            "SELECT published_at, finished_at, last_checked_at "
            "FROM catalogue_generations WHERE id = ?",
            (result.generation_id,),
        ).fetchone()
        session = store.connection.execute(
            "SELECT finished_at FROM import_sessions WHERE id = ?",
            (result.session_id,),
        ).fetchone()
        timestamps = {
            result.finished_at,
            generation["published_at"],
            generation["finished_at"],
            generation["last_checked_at"],
            session["finished_at"],
        }
        self.assertEqual(len(timestamps), 1, timestamps)
        self.assertIsNotNone(result.finished_at)

    def test_unchanged_import_does_not_create_a_generation(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        second = self.importer.import_catalogue(fixture_snapshot())
        self.assertEqual(second.state, ImportState.UNCHANGED)
        self.assertEqual(second.generation_id, first.generation_id)
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM catalogue_generations"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(self.query.stats().track_count, 10)

    def test_partial_and_cancelled_imports_do_not_replace_current(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        partial = fixture_snapshot()
        partial = replace(
            partial,
            all_songs=simple_result(
                BrowseContext.ALL_SONGS,
                list(partial.all_songs.rows),
                complete=False,
                reason="pagination deadline",
            ),
        )
        result = self.importer.import_catalogue(partial)
        self.assertEqual(result.state, ImportState.PARTIAL)
        self.assertEqual(self.query.stats().generation_id, first.generation_id)
        self.assertEqual(self.query.stats().track_count, 10)

        cancelled = replace(
            partial,
            all_songs=simple_result(
                BrowseContext.ALL_SONGS,
                list(partial.all_songs.rows),
                complete=False,
                reason="cancelled by caller",
            ),
        )
        result = self.importer.import_catalogue(cancelled)
        self.assertEqual(result.state, ImportState.CANCELLED)
        self.assertEqual(self.query.stats().generation_id, first.generation_id)

    def test_row_count_mismatch_fails_and_preserves_previous(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        bad = fixture_snapshot()
        bad = replace(
            bad,
            all_songs=replace(bad.all_songs, reported_total=99),
        )
        result = self.importer.import_catalogue(bad)
        self.assertEqual(result.state, ImportState.FAILED)
        self.assertIn("does not match", result.error)
        self.assertEqual(self.query.stats().generation_id, first.generation_id)
        self.assertEqual(self.query.stats().track_count, 10)

    def test_conflicting_duplicate_track_fails_and_rolls_back(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        base = fixture_snapshot()
        rows = list(base.all_songs.rows)
        rows.append(Track(100, "Different title", "Alpha"))
        conflict = replace(
            base,
            all_songs=simple_result(BrowseContext.ALL_SONGS, rows),
        )
        result = self.importer.import_catalogue(conflict)
        self.assertEqual(result.state, ImportState.FAILED)
        self.assertIn("conflicting", result.error)
        self.assertEqual(self.query.stats().generation_id, first.generation_id)
        self.assertEqual(self.query.stats().track_count, 10)
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM catalogue_generations"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM library_entities"
            ).fetchone()[0],
            25,
        )
        session = self.store.connection.execute(
            "SELECT state, error FROM import_sessions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(session["state"], "failed")
        self.assertIn("conflicting", session["error"])

    def test_context_track_missing_from_all_songs_fails(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        base = fixture_snapshot()
        missing = replace(
            base,
            album_tracks={
                "Unique Album": simple_result(
                    BrowseContext.ALBUM_TRACKS,
                    [Track(999, "Ghost", "Nobody", album="Unique Album")],
                ),
            },
        )
        result = self.importer.import_catalogue(missing)
        self.assertEqual(result.state, ImportState.FAILED)
        self.assertIn("missing from All Songs", result.error)
        self.assertEqual(self.query.stats().generation_id, first.generation_id)

    def test_storage_change_creates_a_new_generation(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        second = self.importer.import_catalogue(
            fixture_snapshot(storage=StorageGeneration(2, "udisk2"))
        )
        self.assertEqual(second.state, ImportState.COMPLETE)
        self.assertNotEqual(second.generation_id, first.generation_id)
        stats = self.query.stats()
        self.assertEqual(stats.generation_ordinal, 2)
        self.assertEqual(stats.storage_ordinal, 2)
        self.assertEqual(stats.storage_label, "udisk2")
        generations = self.query.generations()
        self.assertEqual(generations.total, 2)
        current = [g for g in generations.items if g.is_current]
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0].id, second.generation_id)
        old = [g for g in generations.items if g.id == first.generation_id][0]
        self.assertFalse(old.is_current)

    def test_changed_catalogue_creates_new_generation_same_storage(self):
        first = self.importer.import_catalogue(fixture_snapshot())
        base = fixture_snapshot()
        rows = list(base.all_songs.rows)
        rows[1] = replace(rows[1], title="Intro Changed")
        changed = replace(
            base,
            all_songs=simple_result(BrowseContext.ALL_SONGS, rows),
        )
        second = self.importer.import_catalogue(changed)
        self.assertEqual(second.state, ImportState.COMPLETE)
        self.assertNotEqual(second.generation_id, first.generation_id)
        self.assertEqual(second.previous_generation_id, first.generation_id)
        self.assertEqual(self.query.stats().generation_id, second.generation_id)
        self.assertEqual(self.query.stats().generation_ordinal, 2)
        self.assertEqual(self.query.generations().total, 2)
        self.assertEqual(
            self.query.track_by_device_id(101).title, "Intro Changed",
        )

    def test_device_isolation(self):
        self.importer.import_catalogue(fixture_snapshot())
        self.importer.import_catalogue(fixture_snapshot(
            device=DeviceProfile("fixture-other", display_name="Other"),
        ))
        first = LibraryQuery(self.store, device_profile_key="fixture-sr11")
        other = LibraryQuery(self.store, device_profile_key="fixture-other")
        self.assertEqual(first.stats().track_count, 10)
        self.assertEqual(other.stats().track_count, 10)
        self.assertNotEqual(
            first.stats().generation_id, other.stats().generation_id,
        )
        with self.assertRaises(AmbiguousEntityError):
            LibraryQuery(self.store).stats()

    def test_optional_metadata_is_stored_only_when_present(self):
        tracks = [
            Track(
                1, "Optional", "Artist",
                metadata={
                    "duration_ms": 147000,
                    "sample_rate_hz": 44100,
                    "bit_depth": 16,
                    "track_number": 15,
                    "channel_count": 2,
                    "is_dsd": False,
                    "genre": "Jazz",
                },
            ),
            Track(2, "Unknown", "Artist"),
        ]
        snapshot = CatalogueSnapshot(
            device=DeviceProfile("optional"),
            all_songs=simple_result(BrowseContext.ALL_SONGS, tracks),
        )
        result = self.importer.import_catalogue(snapshot)
        self.assertEqual(result.state, ImportState.COMPLETE)
        known = self.query.track_by_device_id(1)
        unknown = self.query.track_by_device_id(2)
        self.assertEqual(known.duration_ms, 147000)
        self.assertEqual(known.sample_rate_hz, 44100)
        self.assertEqual(known.bit_depth, 16)
        self.assertEqual(known.track_number, 15)
        self.assertEqual(known.channel_count, 2)
        self.assertIs(known.is_dsd, False)
        self.assertEqual(known.genre, "Jazz")
        self.assertIsNone(unknown.duration_ms)
        self.assertIsNone(unknown.sample_rate_hz)
        self.assertIsNone(unknown.bit_depth)
        self.assertIsNone(unknown.file_format)
        self.assertIsNone(unknown.file_path)


class CataloguePublicationAtomicityTests(unittest.TestCase):
    """Publication, pointer switch and session completion are one transaction."""

    _REJECT_FINISH = """
        CREATE TEMP TRIGGER reject_finish
        BEFORE UPDATE OF state ON import_sessions
        WHEN NEW.state = 'complete'
        BEGIN
            SELECT RAISE(ABORT, 'simulated completion failure');
        END;
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "library.sqlite"

    def test_failed_republication_preserves_previous_generation(self):
        library = MusicLibrary(self.path)
        try:
            first = library.import_catalogue(fixture_snapshot())
            self.assertEqual(first.state, ImportState.COMPLETE)
            library.store.connection.execute(self._REJECT_FINISH)
            second = library.import_catalogue(
                fixture_snapshot(storage=StorageGeneration(2, "fixture-2"))
            )
        finally:
            library.close()

        self.assertEqual(second.state, ImportState.FAILED)
        self.assertIn("simulated completion failure", second.error)

        reopened = MusicLibrary(self.path)
        try:
            query = reopened.query_for("fixture-sr11")
            stats = query.stats()
            self.assertEqual(stats.generation_id, first.generation_id)
            self.assertEqual(stats.generation_ordinal, 1)
            self.assertEqual(stats.storage_ordinal, 1)
            self.assertTrue(stats.is_current)
            self.assertTrue(stats.complete)
            self.assertEqual(stats.track_count, 10)
            self.assertEqual(query.track_by_device_id(101).title, "Intro")

            generations = query.generations()
            self.assertEqual(generations.total, 1)
            self.assertEqual(
                [g.id for g in generations.items], [first.generation_id],
            )
            self.assertFalse(any(
                g.storage_ordinal == 2 for g in generations.items
            ))

            sessions = reopened.store.connection.execute(
                "SELECT state, catalogue_generation_id, error "
                "FROM import_sessions ORDER BY id"
            ).fetchall()
            self.assertEqual([row["state"] for row in sessions],
                             ["complete", "failed"])
            self.assertEqual(sessions[0]["catalogue_generation_id"],
                             first.generation_id)
            self.assertIsNone(sessions[1]["catalogue_generation_id"])
            self.assertIn("simulated completion failure", sessions[1]["error"])
        finally:
            reopened.close()

    def test_failed_first_publication_leaves_empty_library_then_recovers(self):
        library = MusicLibrary(self.path)
        try:
            library.store.connection.execute(self._REJECT_FINISH)
            failed = library.import_catalogue(fixture_snapshot())
        finally:
            library.close()

        self.assertEqual(failed.state, ImportState.FAILED)
        self.assertIn("simulated completion failure", failed.error)

        reopened = MusicLibrary(self.path)
        try:
            query = reopened.query_for("fixture-sr11")
            stats = query.stats()
            self.assertIsNone(stats.generation_id)
            self.assertEqual(stats.track_count, 0)
            self.assertEqual(query.generations().total, 0)
            self.assertEqual(
                reopened.store.connection.execute(
                    "SELECT COUNT(*) FROM tracks"
                ).fetchone()[0],
                0,
            )
            session = reopened.store.connection.execute(
                "SELECT state, catalogue_generation_id FROM import_sessions"
            ).fetchone()
            self.assertEqual(session["state"], "failed")
            self.assertIsNone(session["catalogue_generation_id"])

            # The temporary trigger does not survive the reopen, so a normal
            # import publishes the first generation and an unchanged snapshot
            # does not create another one.
            first = reopened.import_catalogue(fixture_snapshot())
            self.assertEqual(first.state, ImportState.COMPLETE)
            self.assertEqual(query.stats().generation_id, first.generation_id)
            self.assertEqual(query.stats().generation_ordinal, 1)
            self.assertEqual(query.stats().track_count, 10)

            unchanged = reopened.import_catalogue(fixture_snapshot())
            self.assertEqual(unchanged.state, ImportState.UNCHANGED)
            self.assertEqual(unchanged.generation_id, first.generation_id)
            self.assertEqual(query.generations().total, 1)
        finally:
            reopened.close()


class LibraryQueryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "library.sqlite"
        self.store = LibraryStore(self.path).open()
        self.addCleanup(self.store.close)
        self.importer = CatalogueImporter(self.store)
        self.importer.import_catalogue(fixture_snapshot())
        self.query = LibraryQuery(self.store)

    def test_exact_metadata_and_unicode_are_preserved(self):
        quoted = self.query.track_by_device_id(102)
        unicode_title = self.query.track_by_device_id(104)
        fjord = self.query.track_by_device_id(105)
        missing = self.query.track_by_device_id(106)
        self.assertEqual(quoted.title, '"8260"')
        self.assertEqual(quoted.title_normalized, '"8260"')
        self.assertEqual(unicode_title.title, "’Round About Twilight")
        self.assertEqual(fjord.title, "Fjörd")
        self.assertEqual(fjord.album, "Evergreen")
        self.assertEqual(fjord.album_normalized, "evergreen")
        self.assertEqual(missing.title, "")
        self.assertEqual(missing.artist, "")
        self.assertIsNone(missing.album)
        self.assertIsNone(missing.duration_ms)
        self.assertIsNone(missing.file_format)
        self.assertIsNone(missing.file_path)

    def test_truncated_and_ambiguous_flags_are_explicit(self):
        truncated = self.query.track_by_device_id(107)
        ambiguous = self.query.track_by_device_id(100)
        self.assertIn("truncated:artist", truncated.flags)
        self.assertIn("ambiguous:album", ambiguous.flags)
        self.assertEqual(ambiguous.album, "8260")
        self.assertEqual(ambiguous.album_normalized, "8260")

    def test_duplicate_titles_are_not_merged(self):
        page = self.query.tracks(limit=100)
        intros = [track for track in page.items if track.title == "Intro"]
        self.assertEqual(len(intros), 2)
        self.assertEqual({track.artist for track in intros}, {"Alpha", "Beta"})
        self.assertNotEqual(intros[0].stable_key, intros[1].stable_key)

    def test_duplicate_album_names_are_ambiguous_not_merged(self):
        albums = self.query.find_albums("8260")
        self.assertEqual(len(albums), 2)
        self.assertTrue(all(album.ambiguous_name for album in albums))
        with self.assertRaises(AmbiguousEntityError):
            self.query.album_tracks_by_name("8260")
        context = self.query.context_tracks("album_tracks", "8260")
        self.assertEqual(context.total, 2)
        self.assertTrue(context.ambiguous)
        self.assertEqual(len(context.candidate_ids), 2)
        self.assertEqual(
            [track.device_track_id for track in context.items], [102, 100],
        )

    def test_unique_album_artist_and_genre_queries(self):
        unique = self.query.find_albums("Unique Album")
        self.assertEqual(len(unique), 1)
        self.assertFalse(unique[0].ambiguous_name)
        album_tracks = self.query.album_tracks_by_name("Unique Album")
        self.assertEqual(
            [track.device_track_id for track in album_tracks.items], [108, 109],
        )
        artist_tracks = self.query.artist_tracks_by_name("Alpha")
        self.assertEqual(
            [track.device_track_id for track in artist_tracks.items], [100, 108],
        )
        genre_tracks = self.query.genre_tracks_by_name("Jazz")
        self.assertEqual(
            [track.device_track_id for track in genre_tracks.items], [104, 107],
        )
        self.assertEqual(self.query.track_by_device_id(103).genre, "Soundtrack")

    def test_all_songs_context_and_positions(self):
        context = self.query.context_tracks("all_songs", "")
        self.assertEqual(context.total, 10)
        self.assertFalse(context.ambiguous)
        self.assertEqual(
            [track.device_track_id for track in context.items],
            [100, 101, 102, 103, 104, 105, 106, 107, 108, 109],
        )
        detail = self.query.track_by_device_id(102)
        self.assertIn(
            ("album_tracks", "8260", 0, 102, True),
            tuple(
                (p.context, p.context_name, p.position, p.device_track_id,
                 p.verified)
                for p in detail.positions
            ),
        )

    def test_pagination_and_invalid_page_arguments(self):
        first = self.query.tracks(limit=4, offset=0)
        second = self.query.tracks(limit=4, offset=4)
        last = self.query.tracks(limit=4, offset=8)
        self.assertEqual(first.total, 10)
        self.assertEqual(len(first.items), 4)
        self.assertTrue(first.has_more)
        self.assertEqual(len(second.items), 4)
        self.assertTrue(second.has_more)
        self.assertEqual(len(last.items), 2)
        self.assertFalse(last.has_more)
        with self.assertRaises(ValueError):
            self.query.tracks(limit=0)
        with self.assertRaises(ValueError):
            self.query.tracks(offset=-1)
        with self.assertRaises(ValueError):
            self.query.tracks(limit=1001)

    def test_album_artist_genre_listing_pagination(self):
        albums = self.query.albums(limit=2, offset=0)
        self.assertEqual(albums.total, 4)
        self.assertEqual(len(albums.items), 2)
        artists = self.query.artists(limit=100)
        self.assertEqual(artists.total, 8)
        genres = self.query.genres(limit=100)
        self.assertEqual(genres.total, 3)

    def test_missing_entities_raise(self):
        with self.assertRaises(LibraryNotFoundError):
            self.query.track_by_device_id(9999)
        with self.assertRaises(LibraryNotFoundError):
            self.query.album_tracks_by_name("No Such Album")
        with self.assertRaises(ValueError):
            self.query.context_tracks("bad_context", "x")

    def test_raw_json_preserves_exact_device_row(self):
        raw = json.loads(self.query.track_by_device_id(107).raw_json)
        self.assertEqual(raw["id"], 107)
        self.assertEqual(raw["title"], "Truncated Artist")
        self.assertEqual(raw["artist"], "Abe Colley and The Jazz Lante")
        self.assertEqual(raw["truncated_fields"], ["artist"])


if __name__ == "__main__":
    unittest.main()
