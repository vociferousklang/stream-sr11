"""Offline tests for the full-catalogue refresh.

The device side is simulated only.  Complete refreshes are served either by
in-memory browse fakes or by All Songs, album, typed-artist, genre and track
responses over a loopback socket to an unmodified ``LocalSession``.  No
physical SR11 connection, playback command, storage change or firmware
operation occurs.
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy

from streamsr11.library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_import import CatalogueSnapshot
from streamsr11.library_refresh import (
    FullCatalogueRefresh,
    RefreshState,
    refresh_catalogue,
)
from streamsr11.library_store import DeviceProfile, StorageGeneration
from streamsr11.protocol import Frame


# A small synthetic catalogue.  All Songs carries only the verified row fields
# (device ID, title, artist); album and genre relationships come from the
# album/genre track contexts.
INITIAL_TRACKS = (
    (100, "Intro", "Alpha", "First", "Rock"),
    (101, "Second", "Beta", "Second", "Jazz"),
    (102, '"8260"', "Max Orwin", "8260", "Rock"),
    (103, "Willow's Garden", "Marlow Fenderquist", "Soundtrack Album", "Soundtrack"),
    (104, "\u2019Round About Twilight", "Giles Marsh", "Twilight", "Jazz"),
    (105, "Zephiro", "Dwight Lyle", "Twilight", "Jazz"),
)
INITIAL_ALBUMS = ("First", "Second", "8260", "Soundtrack Album", "Twilight")
INITIAL_ARTISTS = (
    "Alpha", "Beta", "Max Orwin", "Marlow Fenderquist", "Giles Marsh",
    "Dwight Lyle",
)
INITIAL_GENRES = ("Rock", "Jazz", "Soundtrack")

# Track 102 changes title and moves to a new album, artist and genre.  Every
# listing and context must change together in the published generation.
CHANGED_TRACKS = (
    (100, "Intro", "Alpha", "First", "Rock"),
    (101, "Second", "Beta", "Second", "Jazz"),
    (102, '"8260" (Remaster)', "Max Orwin Tribute", "QX417", "Metal"),
    (103, "Willow's Garden", "Marlow Fenderquist", "Soundtrack Album", "Soundtrack"),
    (104, "\u2019Round About Twilight", "Giles Marsh", "Twilight", "Jazz"),
    (105, "Zephiro", "Dwight Lyle", "Twilight", "Jazz"),
)
CHANGED_ALBUMS = ("First", "Second", "QX417", "Soundtrack Album", "Twilight")
CHANGED_ARTISTS = (
    "Alpha", "Beta", "Max Orwin Tribute", "Marlow Fenderquist", "Giles Marsh",
    "Dwight Lyle",
)
CHANGED_GENRES = ("Rock", "Jazz", "Soundtrack", "Metal")


def build_dataset(tracks, albums, artists, genres):
    """Build simulated browse payloads for one catalogue generation."""
    def count(index, name):
        return sum(1 for track in tracks if track[index] == name)

    all_songs = tuple(
        {"id": track[0], "title": track[1], "artist": track[2]}
        for track in tracks
    )
    album_rows = tuple({"name": name, "count": count(3, name)} for name in albums)
    artist_rows = tuple({"name": name, "count": count(2, name)} for name in artists)
    genre_rows = tuple({"name": name, "count": count(4, name)} for name in genres)

    def track_rows(index, name):
        return tuple(
            {"id": track[0], "title": track[1], "artist": track[2]}
            for track in tracks if track[index] == name
        )

    return {
        "all_songs": all_songs,
        "albums": album_rows,
        "artists": artist_rows,
        "genres": genre_rows,
        "album_names": tuple(albums),
        "artist_names": tuple(artists),
        "genre_names": tuple(genres),
        "album_tracks": {name: track_rows(3, name) for name in albums},
        "artist_tracks": {name: track_rows(2, name) for name in artists},
        "genre_tracks": {name: track_rows(4, name) for name in genres},
    }


INITIAL_DATA = build_dataset(
    INITIAL_TRACKS, INITIAL_ALBUMS, INITIAL_ARTISTS, INITIAL_GENRES,
)
CHANGED_DATA = build_dataset(
    CHANGED_TRACKS, CHANGED_ALBUMS, CHANGED_ARTISTS, CHANGED_GENRES,
)


def pagination(context, rows):
    rows = tuple(rows)
    return PaginationResult(
        context=context,
        rows=rows,
        reported_total=len(rows),
        retrieved_count=len(rows),
        pages=max(1, (len(rows) + 5) // 6),
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def snapshot_for(data, device, storage):
    return CatalogueSnapshot(
        device=device,
        storage=storage,
        all_songs=pagination(
            BrowseContext.ALL_SONGS,
            [Track(**row) for row in data["all_songs"]],
        ),
        albums=pagination(
            BrowseContext.ALBUM,
            [Album(row["name"], row["count"]) for row in data["albums"]],
        ),
        artists=pagination(
            BrowseContext.ARTIST,
            [Artist(row["name"], row["count"]) for row in data["artists"]],
        ),
        genres=pagination(
            BrowseContext.GENRE,
            [Genre(row["name"], row["count"]) for row in data["genres"]],
        ),
        album_tracks={
            name: pagination(
                BrowseContext.ALBUM_TRACKS,
                [Track(row["id"], row["title"], row["artist"], album=name)
                 for row in rows],
            )
            for name, rows in data["album_tracks"].items()
        },
        artist_tracks={
            name: pagination(
                BrowseContext.ARTIST_TRACKS,
                [Track(row["id"], row["title"], row["artist"]) for row in rows],
            )
            for name, rows in data["artist_tracks"].items()
        },
        genre_tracks={
            name: pagination(
                BrowseContext.GENRE_TRACKS,
                [Track(row["id"], row["title"], row["artist"]) for row in rows],
            )
            for name, rows in data["genre_tracks"].items()
        },
    )


class FakeBrowse:
    """In-memory stand-in for the public read-only browse methods."""

    def __init__(self, data, *, incomplete=None, failures=None, on_call=None):
        self.data = data
        self.incomplete = dict(incomplete or {})
        self.failures = dict(failures or {})
        self.on_call = on_call
        self.calls = []

    def _result(self, label, context, rows, factory):
        self.calls.append(label)
        if self.on_call is not None:
            self.on_call(label)
        if label in self.failures:
            raise self.failures[label]
        result = pagination(context, factory(rows))
        if label in self.incomplete:
            reason = self.incomplete[label]
            return PaginationResult(
                context=result.context,
                rows=tuple(),
                reported_total=result.reported_total,
                retrieved_count=0,
                pages=0,
                complete=False,
                reason=reason,
                diagnostics=PaginationDiagnostics(stopped_reason=reason),
            )
        return result

    def all_songs(self, **kwargs):
        return self._result(
            "all_songs", BrowseContext.ALL_SONGS, self.data["all_songs"],
            lambda rows: [Track(**row) for row in rows],
        )

    def albums(self, **kwargs):
        return self._result(
            "albums", BrowseContext.ALBUM, self.data["albums"],
            lambda rows: [Album(row["name"], row["count"]) for row in rows],
        )

    def artist_list(self, **kwargs):
        return self._result(
            "artists", BrowseContext.ARTIST, self.data["artists"],
            lambda rows: [Artist(row["name"], row["count"]) for row in rows],
        )

    def genres(self, **kwargs):
        return self._result(
            "genres", BrowseContext.GENRE, self.data["genres"],
            lambda rows: [Genre(row["name"], row["count"]) for row in rows],
        )

    def album_tracks(self, name, **kwargs):
        return self._result(
            f"album_tracks:{name}", BrowseContext.ALBUM_TRACKS,
            self.data["album_tracks"][name],
            lambda rows: [Track(row["id"], row["title"], row["artist"], album=name)
                          for row in rows],
        )

    def artist_tracks(self, name, **kwargs):
        return self._result(
            f"artist_tracks:{name}", BrowseContext.ARTIST_TRACKS,
            self.data["artist_tracks"][name],
            lambda rows: [Track(row["id"], row["title"], row["artist"])
                          for row in rows],
        )

    def genre_tracks(self, name, **kwargs):
        return self._result(
            f"genre_tracks:{name}", BrowseContext.GENRE_TRACKS,
            self.data["genre_tracks"][name],
            lambda rows: [Track(row["id"], row["title"], row["artist"])
                          for row in rows],
        )


def with_duplicate(data, listing, index=0):
    copy = dict(data)
    rows = list(copy[listing])
    rows.insert(index + 1, dict(rows[index]))
    copy[listing] = tuple(rows)
    return copy


def with_empty_tracks(data, kind, name):
    """Keep the listing count but return a complete, empty track list."""
    copy = dict(data)
    tracks = dict(copy[f"{kind}_tracks"])
    tracks[name] = ()
    copy[f"{kind}_tracks"] = tracks
    return copy


def page_frame(reply, total, rows):
    payload = f"{total:04x}".encode() + json.dumps(
        list(rows), ensure_ascii=False,
    ).encode()
    return Frame(reply, payload)


def context_steps(command, reply, rows, suffix=b""):
    rows = tuple(rows)
    if not rows:
        return [(Frame(command, b"0000" + suffix),
                 [page_frame(reply, 0, ())])]
    steps = []
    for offset in range(0, len(rows), 6):
        steps.append((
            Frame(command, f"{offset:04x}".encode() + suffix),
            [page_frame(reply, len(rows), rows[offset:offset + 6])],
        ))
    return steps


def full_refresh_steps(data):
    """Wire steps in the order ``FullCatalogueRefresh.collect`` requests them."""
    steps = []
    steps += context_steps("0401", "a401", data["all_songs"])
    steps += context_steps("0403", "a403", data["albums"])
    steps += context_steps("0402", "a402", data["artists"])
    steps += context_steps("0404", "a404", data["genres"])
    for name in data["album_names"]:
        steps += context_steps(
            "0413", "a413", data["album_tracks"][name], name.encode("utf-8"),
        )
    for name in data["artist_names"]:
        steps += context_steps(
            "0412", "a412", data["artist_tracks"][name], name.encode("utf-8"),
        )
    for name in data["genre_names"]:
        steps += context_steps(
            "0414", "a414", data["genre_tracks"][name], name.encode("utf-8"),
        )
    return steps


class RefreshTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "library.sqlite"
        self.device = DeviceProfile(
            profile_key="sr11-simulated-owner",
            display_name="Simulated SR11",
            host="127.0.0.1",
            port=12100,
            profile="sr11",
        )
        self.storage = StorageGeneration(
            ordinal=3,
            label="simulated-udisk1",
            evidence="loopback simulated device",
            observed_at="2026-01-06T00:00:00+00:00",
        )
        self.library = MusicLibrary(self.path)
        self.addCleanup(self.library.close)
        self.refresher = FullCatalogueRefresh(
            self.library, device=self.device, storage=self.storage,
            source="simulated_full_catalogue_refresh",
        )

    def seed(self, data=INITIAL_DATA):
        collection = self.refresher.collect(FakeBrowse(data), page_delay=0)
        self.assertTrue(collection.complete)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            0,
        )
        result = self.library.import_catalogue(collection.snapshot)
        self.assertEqual(result.state.value, "complete")
        return result

    def reopen(self):
        self.library.close()
        reopened = MusicLibrary(self.path)
        self.addCleanup(reopened.close)
        return reopened

    def assert_generation_preserved(self, generation_id):
        query = self.library.query_for(self.device.profile_key)
        stats = query.stats()
        self.assertEqual(stats.generation_id, generation_id)
        self.assertEqual(stats.generation_ordinal, 1)
        self.assertEqual(stats.track_count, 6)
        self.assertEqual(stats.album_count, 5)
        self.assertEqual(stats.artist_count, 6)
        self.assertEqual(stats.genre_count, 3)
        self.assertEqual(
            stats.contexts,
            ("album_tracks", "all_songs", "artist_tracks", "genre_tracks"),
        )
        self.assertEqual(query.generations(limit=10).total, 1)
        track = query.track_by_device_id(102)
        self.assertEqual(track.title, '"8260"')
        self.assertEqual(track.artist, "Max Orwin")
        self.assertEqual(track.album, "8260")
        self.assertEqual(track.genre, "Rock")
        self.assertEqual(
            {position.context for position in track.positions},
            {"all_songs", "album_tracks", "artist_tracks", "genre_tracks"},
        )

    def assert_changed_relationships(self, query):
        stats = query.stats()
        self.assertEqual(stats.track_count, 6)
        self.assertEqual(stats.album_count, 5)
        self.assertEqual(stats.artist_count, 6)
        self.assertEqual(stats.genre_count, 4)
        self.assertEqual(
            stats.contexts,
            ("album_tracks", "all_songs", "artist_tracks", "genre_tracks"),
        )

        track = query.track_by_device_id(102)
        self.assertEqual(track.title, '"8260" (Remaster)')
        self.assertEqual(track.artist, "Max Orwin Tribute")
        self.assertEqual(track.album, "QX417")
        self.assertEqual(track.genre, "Metal")
        self.assertEqual(
            {position.context for position in track.positions},
            {"all_songs", "album_tracks", "artist_tracks", "genre_tracks"},
        )

        self.assertEqual(
            [row.name for row in query.albums(limit=100).items],
            list(CHANGED_ALBUMS),
        )
        self.assertEqual(
            [row.name for row in query.artists(limit=100).items],
            list(CHANGED_ARTISTS),
        )
        self.assertEqual(
            [row.name for row in query.genres(limit=100).items],
            list(CHANGED_GENRES),
        )
        self.assertEqual(query.find_albums("8260"), ())
        self.assertEqual(query.find_artists("Max Orwin"), ())
        self.assertEqual(
            [row.device_track_id for row in
             query.album_tracks_by_name("QX417").items],
            [102],
        )
        self.assertEqual(
            [row.device_track_id for row in
             query.artist_tracks_by_name("Max Orwin Tribute").items],
            [102],
        )
        self.assertEqual(
            [row.device_track_id for row in
             query.genre_tracks_by_name("Metal").items],
            [102],
        )


class FullCatalogueRefreshFakeTests(RefreshTestBase):
    def test_complete_refresh_publishes_changed_relationships_together(self):
        first = self.seed()
        outcome = self.refresher.refresh(FakeBrowse(CHANGED_DATA), page_delay=0)

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.success)
        self.assertTrue(outcome.complete)
        self.assertTrue(outcome.published)
        self.assertFalse(outcome.unchanged)
        self.assertIsNotNone(outcome.import_result)
        self.assertEqual(outcome.import_result.state.value, "complete")
        self.assertNotEqual(outcome.generation_id, first.generation_id)
        self.assertEqual(outcome.previous_generation_id, first.generation_id)

        reopened = self.reopen()
        query = reopened.query_for(self.device.profile_key)
        self.assertEqual(query.stats().generation_id, outcome.generation_id)
        self.assertEqual(query.generations(limit=10).total, 2)
        self.assert_changed_relationships(query)

    def test_cancellation_preserves_previous_generation(self):
        first = self.seed()
        cancel = threading.Event()

        def on_call(label):
            if label == "albums":
                cancel.set()

        provider = FakeBrowse(INITIAL_DATA, on_call=on_call)
        outcome = self.refresher.refresh(
            provider, cancel=cancel.is_set, page_delay=0,
        )

        self.assertEqual(outcome.state, RefreshState.CANCELLED)
        self.assertFalse(outcome.success)
        self.assertFalse(outcome.published)
        self.assertIsNone(outcome.import_result)
        self.assertEqual(outcome.failed_context, "artists")
        self.assertIn("cancelled", outcome.reason)
        self.assertEqual(outcome.generation_id, first.generation_id)
        self.assertEqual(outcome.previous_generation_id, first.generation_id)
        self.assertEqual(provider.calls, ["all_songs", "albums"])
        self.assert_generation_preserved(first.generation_id)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            1,
        )

        reopened = self.reopen()
        self.assert_generation_preserved_reopened(reopened, first.generation_id)

    def test_listing_count_mismatch_preserves_previous_generation(self):
        first = self.seed()
        # The Metal listing still advertises one track, but its complete track
        # result has zero rows and reports a zero total.
        data = with_empty_tracks(CHANGED_DATA, "genre", "Metal")
        provider = FakeBrowse(data)
        outcome = self.refresher.refresh(provider, page_delay=0)

        self.assertEqual(outcome.state, RefreshState.PARTIAL)
        self.assertFalse(outcome.success)
        self.assertFalse(outcome.complete)
        self.assertFalse(outcome.published)
        self.assertIsNone(outcome.import_result)
        self.assertEqual(outcome.failed_context, "genre_tracks:Metal")
        self.assertIn("Metal", outcome.reason)
        self.assertEqual(outcome.generation_id, first.generation_id)
        self.assertEqual(outcome.previous_generation_id, first.generation_id)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM catalogue_generations",
            ).fetchone()[0],
            1,
        )
        self.assert_generation_preserved(first.generation_id)

        reopened = self.reopen()
        self.assert_generation_preserved_reopened(reopened, first.generation_id)
        query = reopened.query_for(self.device.profile_key)
        track = query.track_by_device_id(102)
        self.assertEqual(track.genre, "Rock")
        self.assertEqual(
            [row.device_track_id for row in
             query.genre_tracks_by_name("Rock").items],
            [100, 102],
        )

    def test_cancellation_during_final_browse_preserves_previous_generation(self):
        first = self.seed()
        cancel = threading.Event()

        def on_call(label):
            if label == "genre_tracks:Metal":
                cancel.set()

        provider = FakeBrowse(CHANGED_DATA, on_call=on_call)
        outcome = self.refresher.refresh(
            provider, cancel=cancel.is_set, page_delay=0,
        )

        self.assertEqual(outcome.state, RefreshState.CANCELLED)
        self.assertFalse(outcome.success)
        self.assertFalse(outcome.complete)
        self.assertFalse(outcome.published)
        self.assertIsNone(outcome.import_result)
        self.assertIn("genre_tracks:Metal", provider.calls)
        self.assertIn("genre_tracks:Metal", outcome.collection.contexts)
        self.assertIn("cancelled", outcome.reason)
        self.assertEqual(outcome.generation_id, first.generation_id)
        self.assertEqual(outcome.previous_generation_id, first.generation_id)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM catalogue_generations",
            ).fetchone()[0],
            1,
        )
        self.assert_generation_preserved(first.generation_id)

        reopened = self.reopen()
        self.assert_generation_preserved_reopened(reopened, first.generation_id)
        query = reopened.query_for(self.device.profile_key)
        self.assertEqual(query.find_genres("Metal"), ())

    def test_short_page_late_in_collection_preserves_previous_generation(self):
        first = self.seed()
        provider = FakeBrowse(
            INITIAL_DATA,
            incomplete={"genre_tracks:Jazz": "short_page_before_total"},
        )
        outcome = self.refresher.refresh(provider, page_delay=0)

        self.assertEqual(outcome.state, RefreshState.PARTIAL)
        self.assertFalse(outcome.success)
        self.assertIsNone(outcome.import_result)
        self.assertEqual(outcome.failed_context, "genre_tracks:Jazz")
        self.assertEqual(outcome.reason, "short_page_before_total")
        self.assertIn("genre_tracks:Rock", outcome.collection.contexts)
        self.assertNotIn("genre_tracks:Soundtrack", outcome.collection.contexts)
        self.assertEqual(outcome.generation_id, first.generation_id)
        self.assert_generation_preserved(first.generation_id)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            1,
        )

        reopened = self.reopen()
        self.assert_generation_preserved_reopened(reopened, first.generation_id)

    def test_failure_late_in_collection_preserves_previous_generation(self):
        first = self.seed()
        provider = FakeBrowse(
            INITIAL_DATA,
            failures={"genre_tracks:Soundtrack": TimeoutError("simulated timeout")},
        )
        outcome = self.refresher.refresh(provider, page_delay=0)

        self.assertEqual(outcome.state, RefreshState.FAILED)
        self.assertFalse(outcome.success)
        self.assertIsNone(outcome.import_result)
        self.assertEqual(outcome.failed_context, "genre_tracks:Soundtrack")
        self.assertIn("collection failed during genre_tracks:Soundtrack",
                      outcome.reason)
        self.assertIn("TimeoutError", outcome.error)
        self.assertEqual(outcome.generation_id, first.generation_id)
        self.assert_generation_preserved(first.generation_id)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            1,
        )

        reopened = self.reopen()
        self.assert_generation_preserved_reopened(reopened, first.generation_id)

    def test_non_ascii_genre_context_name_is_collected_offline(self):
        # Broader Unicode is an offline test only.  The capture-backed Cyrillic
        # genre is exercised separately by the loopback refresh below.
        genre = "\u30b8\u30e3\u30ba"
        extra = (
            (600, "Vela", "Fjord", "Fjord Album", genre),
            (601, "Hunter", "Fjord", "Fjord Album", genre),
        )
        data = build_dataset(
            INITIAL_TRACKS + extra,
            INITIAL_ALBUMS + ("Fjord Album",),
            INITIAL_ARTISTS + ("Fjord",),
            INITIAL_GENRES + (genre,),
        )
        provider = FakeBrowse(data)
        outcome = self.refresher.refresh(provider, page_delay=0)

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIn(f"genre_tracks:{genre}", provider.calls)
        query = self.library.query_for(self.device.profile_key)
        self.assertEqual([row.name for row in query.find_genres(genre)], [genre])
        self.assertEqual(
            [row.device_track_id
             for row in query.genre_tracks_by_name(genre).items],
            [600, 601],
        )

    def test_non_ascii_artist_context_name_is_collected_offline(self):
        # Broader Unicode is an offline test only.  The capture-backed artist
        # name is exercised separately by the loopback refresh below.
        artist = "Fj\u00f6rd"
        extra = (
            (500, "Vela", artist, "Fjord Album", "Jazz"),
            (501, "Hunter", artist, "Fjord Album", "Jazz"),
        )
        data = build_dataset(
            INITIAL_TRACKS + extra,
            INITIAL_ALBUMS + ("Fjord Album",),
            INITIAL_ARTISTS + (artist,),
            INITIAL_GENRES,
        )
        provider = FakeBrowse(data)
        outcome = self.refresher.refresh(provider, page_delay=0)

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIn(f"artist_tracks:{artist}", provider.calls)
        query = self.library.query_for(self.device.profile_key)
        self.assertEqual([row.name for row in query.find_artists(artist)], [artist])
        self.assertEqual(
            [row.device_track_id
             for row in query.artist_tracks_by_name(artist).items],
            [500, 501],
        )

    def test_duplicate_display_names_keep_the_rest_of_the_library(self):
        cases = (
            ("albums", "album", "First", "ambiguous_album_names"),
            ("artists", "artist", "Alpha", "ambiguous_artist_names"),
            ("genres", "genre", "Rock", "ambiguous_genre_names"),
        )
        for listing, kind, name, flagged in cases:
            with self.subTest(listing=listing):
                provider = FakeBrowse(with_duplicate(INITIAL_DATA, listing))
                with MusicLibrary(":memory:") as library:
                    outcome = FullCatalogueRefresh(
                        library, device=self.refresher.device,
                        storage=self.refresher.storage,
                    ).refresh(provider, page_delay=0)
                    self.assertEqual(outcome.state, RefreshState.COMPLETE)
                    self.assertEqual(outcome.duplicate_names, ((kind, name),))
                    # The name is asked for once and never guessed apart.
                    self.assertEqual(
                        provider.calls.count(f"{kind}_tracks:{name}"), 1,
                    )
                    stats = library.query_for(
                        self.refresher.device.profile_key,
                    ).stats()
                    self.assertEqual(stats.track_count, len(INITIAL_TRACKS))
                    self.assertEqual(getattr(stats, flagged), 1)

    def test_repeated_name_with_an_unexplained_count_publishes_nothing(self):
        data = with_empty_tracks(
            with_duplicate(INITIAL_DATA, "albums"), "album", "First",
        )
        outcome = self.refresher.refresh(FakeBrowse(data), page_delay=0)
        self.assertEqual(outcome.state, RefreshState.PARTIAL)
        self.assertIsNone(outcome.generation_id)

    def test_identical_complete_refresh_is_unchanged(self):
        first = self.refresher.refresh(FakeBrowse(INITIAL_DATA), page_delay=0)
        self.assertEqual(first.state, RefreshState.COMPLETE)
        generation_id = first.generation_id

        second = self.refresher.refresh(FakeBrowse(INITIAL_DATA), page_delay=0)
        self.assertEqual(second.state, RefreshState.UNCHANGED)
        self.assertTrue(second.success)
        self.assertTrue(second.unchanged)
        self.assertFalse(second.published)
        self.assertIsNotNone(second.import_result)
        self.assertEqual(second.import_result.state.value, "unchanged")
        self.assertEqual(second.generation_id, generation_id)
        self.assertEqual(second.previous_generation_id, generation_id)
        self.assertEqual(second.import_result.fingerprint, first.import_result.fingerprint)

        query = self.library.query_for(self.device.profile_key)
        self.assertEqual(query.stats().generation_id, generation_id)
        self.assertEqual(query.stats().generation_ordinal, 1)
        self.assertEqual(query.generations(limit=10).total, 1)

        reopened = self.reopen()
        reopened_query = reopened.query_for(self.device.profile_key)
        self.assertEqual(reopened_query.stats().generation_id, generation_id)
        self.assertEqual(reopened_query.generations(limit=10).total, 1)

    def test_collection_does_not_publish(self):
        collection = self.refresher.collect(FakeBrowse(INITIAL_DATA), page_delay=0)
        self.assertTrue(collection.complete)
        self.assertIsNotNone(collection.snapshot)
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM import_sessions",
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.library.store.connection.execute(
                "SELECT COUNT(*) FROM catalogue_generations",
            ).fetchone()[0],
            0,
        )
        self.assertIsNone(
            self.library.store.device_id(self.device.profile_key),
        )

        published = self.library.import_catalogue(collection.snapshot)
        self.assertEqual(published.state.value, "complete")
        self.assertIsNotNone(published.generation_id)

    def test_public_convenience_entry_point_and_identity_guards(self):
        outcome = refresh_catalogue(
            self.library, FakeBrowse(INITIAL_DATA), device=self.device,
            storage=self.storage, page_delay=0,
        )
        self.assertEqual(outcome.state, RefreshState.COMPLETE)

        via_method = self.library.refresh_catalogue(
            FakeBrowse(INITIAL_DATA), device=self.device,
            storage=self.storage, page_delay=0,
        )
        self.assertEqual(via_method.state, RefreshState.UNCHANGED)
        self.assertEqual(via_method.generation_id, outcome.generation_id)

        with self.assertRaises(ValueError):
            FullCatalogueRefresh(self.library, device="sr11", storage=self.storage)
        with self.assertRaises(ValueError):
            FullCatalogueRefresh(self.library, device=self.device, storage=3)
        with self.assertRaises(ValueError):
            self.refresher.refresh(object())
        with self.assertRaises(ValueError):
            self.refresher.collect(FakeBrowse(INITIAL_DATA), cancel=True)

    def assert_generation_preserved_reopened(self, reopened, generation_id):
        query = reopened.query_for(self.device.profile_key)
        stats = query.stats()
        self.assertEqual(stats.generation_id, generation_id)
        self.assertEqual(stats.track_count, 6)
        self.assertEqual(stats.album_count, 5)
        self.assertEqual(stats.artist_count, 6)
        self.assertEqual(stats.genre_count, 3)
        self.assertEqual(query.generations(limit=10).total, 1)
        track = query.track_by_device_id(102)
        self.assertEqual(track.title, '"8260"')
        self.assertEqual(track.artist, "Max Orwin")
        self.assertEqual(track.album, "8260")
        self.assertEqual(track.genre, "Rock")
        self.assertEqual(
            {position.context for position in track.positions},
            {"all_songs", "album_tracks", "artist_tracks", "genre_tracks"},
        )


class FullCatalogueRefreshLoopbackTests(RefreshTestBase):
    def test_loopback_complete_refresh_updates_and_reopens(self):
        self.seed()
        helper = legacy.LocalTests()
        outcome = helper.exchange(
            helper.identity() + full_refresh_steps(CHANGED_DATA),
            lambda session: self.refresher.refresh(session, page_delay=0),
        )

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIsNotNone(outcome.import_result)
        self.assertEqual(outcome.import_result.state.value, "complete")
        self.assertEqual(outcome.import_result.reported_total, 6)
        self.assertEqual(outcome.import_result.retrieved_count, 6)

        reopened = self.reopen()
        query = reopened.query_for(self.device.profile_key)
        self.assertEqual(query.generations(limit=10).total, 2)
        self.assert_changed_relationships(query)

    def test_loopback_utf8_album_refresh_preserves_exact_name(self):
        # Offline loopback test using the capture-observed U+2010 album name.
        # The album has seven tracks, so the UTF-8 0413 suffix spans two pages.
        album = "Bend\u2010Able Keepsakes"
        extra = tuple(
            (200 + index, f"Bend Track {index}", "Bend Artist", album, "Rock")
            for index in range(7)
        )
        data = build_dataset(
            INITIAL_TRACKS + extra,
            INITIAL_ALBUMS + (album,),
            INITIAL_ARTISTS + ("Bend Artist",),
            INITIAL_GENRES,
        )
        helper = legacy.LocalTests()
        outcome = helper.exchange(
            helper.identity() + full_refresh_steps(data),
            lambda session: self.refresher.refresh(session, page_delay=0),
        )

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIsNotNone(outcome.import_result)
        self.assertEqual(outcome.import_result.state.value, "complete")
        self.assertEqual(
            outcome.import_result.reported_total, len(INITIAL_TRACKS) + 7,
        )

        query = self.library.query_for(self.device.profile_key)
        self.assertEqual([row.name for row in query.find_albums(album)], [album])
        self.assertEqual(
            [row.device_track_id
             for row in query.album_tracks_by_name(album).items],
            [200, 201, 202, 203, 204, 205, 206],
        )
        # The capture selected U+2010, not an ASCII hyphen.
        self.assertEqual(query.find_albums("Bend-Able Keepsakes"), ())

    def test_loopback_utf8_artist_refresh_preserves_exact_name_and_ids(self):
        # Capture evidence: the observer listed an artist with a
        # non-ASCII display name and its 11 tracks over two 0412 requests.
        artist = ("Olle Sand\u00e9rus, Nils Hedmann, Sture Lindgren, "
                  "Ivar Ekstrand & Rolf Petersen")
        observed_ids = (
            2537, 2530, 2531, 2535, 2529, 2528,
            2532, 2534, 2526, 2527, 2536,
        )
        album = "Jazz at the Dockyard"
        extra = tuple(
            (track_id, f"Dockyard Track {index}", artist, album, "Jazz")
            for index, track_id in enumerate(observed_ids)
        )
        data = build_dataset(
            INITIAL_TRACKS + extra,
            INITIAL_ALBUMS + (album,),
            INITIAL_ARTISTS + (artist,),
            INITIAL_GENRES,
        )
        helper = legacy.LocalTests()
        outcome = helper.exchange(
            helper.identity() + full_refresh_steps(data),
            lambda session: self.refresher.refresh(session, page_delay=0),
        )

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIsNotNone(outcome.import_result)
        self.assertEqual(outcome.import_result.state.value, "complete")
        self.assertEqual(
            outcome.import_result.reported_total, len(INITIAL_TRACKS) + 11,
        )

        query = self.library.query_for(self.device.profile_key)
        self.assertEqual([row.name for row in query.find_artists(artist)], [artist])
        self.assertEqual(
            [row.device_track_id
             for row in query.artist_tracks_by_name(artist).items],
            list(observed_ids),
        )

    def test_loopback_utf8_genre_refresh_preserves_exact_name_and_ids(self):
        # Capture evidence: the observer browsed the genre
        # "\u0414\u0436\u0430\u0437" and its 18 tracks over three 0414 requests.
        genre = "\u0414\u0436\u0430\u0437"
        observed_ids = (
            2430, 2433, 2445, 2442, 2441, 2439,
            2428, 2435, 2434, 2444, 2432, 2437,
            2438, 2436, 2429, 2431, 2443, 2440,
        )
        album = "Jazz Collection"
        artist = "Various Artists"
        extra = tuple(
            (track_id, f"Genre Track {index}", artist, album, genre)
            for index, track_id in enumerate(observed_ids)
        )
        data = build_dataset(
            INITIAL_TRACKS + extra,
            INITIAL_ALBUMS + (album,),
            INITIAL_ARTISTS + (artist,),
            INITIAL_GENRES + (genre,),
        )
        helper = legacy.LocalTests()
        outcome = helper.exchange(
            helper.identity() + full_refresh_steps(data),
            lambda session: self.refresher.refresh(session, page_delay=0),
        )

        self.assertEqual(outcome.state, RefreshState.COMPLETE)
        self.assertTrue(outcome.published)
        self.assertIsNotNone(outcome.import_result)
        self.assertEqual(outcome.import_result.state.value, "complete")
        self.assertEqual(
            outcome.import_result.reported_total, len(INITIAL_TRACKS) + 18,
        )

        query = self.library.query_for(self.device.profile_key)
        self.assertEqual([row.name for row in query.find_genres(genre)], [genre])
        self.assertEqual(
            [row.device_track_id
             for row in query.genre_tracks_by_name(genre).items],
            list(observed_ids),
        )


if __name__ == "__main__":
    unittest.main()
