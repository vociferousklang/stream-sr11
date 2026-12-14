"""Read-only typed queries over the local Stream SR11 music library.

No query in this module contacts the SR11.  Every result is scoped to one
device's current published catalogue generation.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional, Tuple

from .artwork import album_identity_key
from .library_import import normalize_text
from .library_store import (
    AmbiguousEntityError,
    LibraryConflictError,
    LibraryNotFoundError,
    LibraryStore,
)


_MAX_LIMIT = 1000
_MAX_QUERY_LENGTH = 256


@dataclass(frozen=True)
class Page:
    items: Tuple[object, ...]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


@dataclass(frozen=True)
class TrackPosition:
    context: str
    context_name: str
    position: int
    device_track_id: int
    verified: bool


@dataclass(frozen=True)
class TrackRecord:
    id: int
    stable_key: str
    device_track_id: int
    all_songs_position: Optional[int]
    title: str
    title_normalized: str
    artist: str
    artist_normalized: Optional[str]
    album: Optional[str]
    album_normalized: Optional[str]
    genre: Optional[str]
    genre_normalized: Optional[str]
    album_artist: Optional[str]
    duration_ms: Optional[int]
    track_number: Optional[int]
    disc_number: Optional[int]
    sample_rate_hz: Optional[int]
    bit_depth: Optional[int]
    bit_rate_kbps: Optional[int]
    channel_count: Optional[int]
    is_sacd: Optional[bool]
    is_cue: Optional[bool]
    is_dsd: Optional[bool]
    file_format: Optional[str]
    file_path: Optional[str]
    raw_json: Optional[str]
    flags: Tuple[str, ...] = ()
    positions: Tuple[TrackPosition, ...] = ()
    album_id: Optional[int] = None
    artist_id: Optional[int] = None


@dataclass(frozen=True)
class AlbumRecord:
    id: int
    stable_key: str
    name: str
    name_normalized: str
    device_count: Optional[int]
    catalogue_position: Optional[int]
    ambiguous_name: bool


@dataclass(frozen=True)
class ArtistRecord:
    id: int
    stable_key: str
    name: str
    name_normalized: str
    device_count: Optional[int]
    catalogue_position: Optional[int]
    ambiguous_name: bool


@dataclass(frozen=True)
class GenreRecord:
    id: int
    stable_key: str
    name: str
    name_normalized: str
    device_count: Optional[int]
    catalogue_position: Optional[int]
    ambiguous_name: bool


@dataclass(frozen=True)
class LibraryStats:
    device_profile_key: str
    device_id: int
    generation_id: Optional[int]
    generation_ordinal: Optional[int]
    storage_ordinal: Optional[int]
    storage_label: Optional[str]
    status: Optional[str]
    is_current: bool
    complete: bool
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    track_count: int
    artist_count: int
    album_count: int
    genre_count: int
    ambiguous_artist_names: int
    ambiguous_album_names: int
    ambiguous_genre_names: int
    fingerprint: Optional[str]
    started_at: Optional[str]
    finished_at: Optional[str]
    published_at: Optional[str]
    last_checked_at: Optional[str]
    contexts: Tuple[str, ...]


@dataclass(frozen=True)
class CatalogueFreshness:
    generation_id: Optional[int]
    status: Optional[str]
    is_current: bool
    complete: bool
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    published_at: Optional[str]
    last_checked_at: Optional[str]
    fingerprint: Optional[str]
    contexts: Tuple[str, ...]


@dataclass(frozen=True)
class AlbumIdentity:
    album_id: int
    album_name: str
    album_artists: Tuple[str, ...]
    track_artists: Tuple[str, ...]
    track_count: int
    key: str
    strength: str


@dataclass(frozen=True)
class CatalogueGenerationRecord:
    id: int
    ordinal: int
    status: str
    is_current: bool
    storage_ordinal: Optional[int]
    storage_label: Optional[str]
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    fingerprint: Optional[str]
    started_at: str
    finished_at: Optional[str]
    published_at: Optional[str]
    last_checked_at: Optional[str]


@dataclass(frozen=True)
class SelectionPreview:
    """One cached All Songs selection target read from a single snapshot."""

    device_profile_key: str
    generation_id: int
    title: str
    device_track_id: int
    all_songs_position: int
    all_songs_total: int
    verified: bool


@dataclass(frozen=True)
class ContextTracks:
    context: str
    context_name: str
    items: Tuple[TrackRecord, ...]
    total: int
    limit: int
    offset: int
    ambiguous: bool
    candidate_ids: Tuple[int, ...]

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


class LibraryQuery:
    """Typed read interface over one device's current catalogue generation."""

    def __init__(self, store: LibraryStore, *, device_profile_key: Optional[str] = None):
        if not isinstance(store, LibraryStore):
            raise ValueError("A LibraryStore is required")
        self.store = store
        self.device_profile_key = device_profile_key

    def _resolve_device(self) -> Tuple[int, str]:
        if self.device_profile_key is not None:
            row = self.store.connection.execute(
                "SELECT id, profile_key FROM devices WHERE profile_key = ?",
                (self.device_profile_key,),
            ).fetchone()
            if row is None:
                raise LibraryNotFoundError(
                    f"unknown device profile {self.device_profile_key!r}"
                )
            return int(row["id"]), row["profile_key"]
        rows = self.store.connection.execute(
            "SELECT id, profile_key FROM devices ORDER BY id LIMIT 2"
        ).fetchall()
        if not rows:
            raise LibraryNotFoundError("no device profile has been imported")
        if len(rows) > 1:
            raise AmbiguousEntityError(
                "device", "default",
                tuple(row["profile_key"] for row in rows),
            )
        return int(rows[0]["id"]), rows[0]["profile_key"]

    def _current_generation(self, device_id: int):
        return self.store.current_generation(device_id)

    def current_generation_id(self) -> int:
        """Return the current published generation ID for the selected profile."""
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            raise LibraryNotFoundError("no current catalogue generation")
        return int(generation["id"])

    def recorded_host(self) -> Optional[str]:
        """Return the selected profile's recorded host, if one exists.

        This is a local database read only.  It never resolves DNS, opens a
        socket or substitutes a default address.
        """
        device_id, _ = self._resolve_device()
        row = self.store.connection.execute(
            "SELECT host FROM devices WHERE id = ?",
            (device_id,),
        ).fetchone()
        if row is None or row["host"] is None:
            return None
        return str(row["host"])

    @staticmethod
    def _validate_page(limit: int, offset: int):
        if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_LIMIT}")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a non-negative integer")

    def stats(self) -> LibraryStats:
        device_id, profile_key = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return LibraryStats(
                device_profile_key=profile_key,
                device_id=device_id,
                generation_id=None,
                generation_ordinal=None,
                storage_ordinal=None,
                storage_label=None,
                status=None,
                is_current=False,
                complete=False,
                reported_total=None,
                retrieved_count=0,
                pages=0,
                track_count=0,
                artist_count=0,
                album_count=0,
                genre_count=0,
                ambiguous_artist_names=0,
                ambiguous_album_names=0,
                ambiguous_genre_names=0,
                fingerprint=None,
                started_at=None,
                finished_at=None,
                published_at=None,
                last_checked_at=None,
                contexts=(),
            )
        generation_id = int(generation["id"])
        counts = {}
        for table in ("tracks", "artists", "albums", "genres"):
            counts[table] = int(self.store.connection.execute(
                f"SELECT COUNT(*) FROM {table} WHERE generation_id = ?",
                (generation_id,),
            ).fetchone()[0])
        ambiguous = {}
        for table in ("artists", "albums", "genres"):
            ambiguous[table] = int(self.store.connection.execute(
                f"SELECT COUNT(DISTINCT name_exact) FROM {table} "
                "WHERE generation_id = ? AND ambiguous_name = 1",
                (generation_id,),
            ).fetchone()[0])
        contexts = tuple(
            row["context"] for row in self.store.connection.execute(
                "SELECT DISTINCT context FROM track_positions "
                "WHERE generation_id = ? ORDER BY context",
                (generation_id,),
            ).fetchall()
        )
        storage = None
        if generation["storage_generation_id"] is not None:
            storage = self.store.connection.execute(
                "SELECT ordinal, label FROM storage_generations WHERE id = ?",
                (generation["storage_generation_id"],),
            ).fetchone()
        return LibraryStats(
            device_profile_key=profile_key,
            device_id=device_id,
            generation_id=generation_id,
            generation_ordinal=int(generation["ordinal"]),
            storage_ordinal=int(storage["ordinal"]) if storage else None,
            storage_label=storage["label"] if storage else None,
            status=generation["status"],
            is_current=bool(generation["is_current"]),
            complete=generation["status"] == "complete",
            reported_total=generation["reported_total"],
            retrieved_count=int(generation["retrieved_count"]),
            pages=int(generation["pages"]),
            track_count=counts["tracks"],
            artist_count=counts["artists"],
            album_count=counts["albums"],
            genre_count=counts["genres"],
            ambiguous_artist_names=ambiguous["artists"],
            ambiguous_album_names=ambiguous["albums"],
            ambiguous_genre_names=ambiguous["genres"],
            fingerprint=generation["fingerprint"],
            started_at=generation["started_at"],
            finished_at=generation["finished_at"],
            published_at=generation["published_at"],
            last_checked_at=generation["last_checked_at"],
            contexts=contexts,
        )

    def freshness(self) -> CatalogueFreshness:
        stats = self.stats()
        return CatalogueFreshness(
            generation_id=stats.generation_id,
            status=stats.status,
            is_current=stats.is_current,
            complete=stats.complete,
            reported_total=stats.reported_total,
            retrieved_count=stats.retrieved_count,
            pages=stats.pages,
            published_at=stats.published_at,
            last_checked_at=stats.last_checked_at,
            fingerprint=stats.fingerprint,
            contexts=stats.contexts,
        )

    def generations(self, *, limit: int = 100, offset: int = 0) -> Page:
        self._validate_page(limit, offset)
        device_id, _ = self._resolve_device()
        total = int(self.store.connection.execute(
            "SELECT COUNT(*) FROM catalogue_generations WHERE device_id = ?",
            (device_id,),
        ).fetchone()[0])
        rows = self.store.connection.execute(
            """
            SELECT g.*, s.ordinal AS storage_ordinal, s.label AS storage_label
            FROM catalogue_generations g
            LEFT JOIN storage_generations s ON s.id = g.storage_generation_id
            WHERE g.device_id = ?
            ORDER BY g.ordinal DESC, g.id DESC
            LIMIT ? OFFSET ?
            """,
            (device_id, limit, offset),
        ).fetchall()
        return Page(
            items=tuple(
                CatalogueGenerationRecord(
                    id=int(row["id"]),
                    ordinal=int(row["ordinal"]),
                    status=row["status"],
                    is_current=bool(row["is_current"]),
                    storage_ordinal=row["storage_ordinal"],
                    storage_label=row["storage_label"],
                    reported_total=row["reported_total"],
                    retrieved_count=int(row["retrieved_count"]),
                    pages=int(row["pages"]),
                    fingerprint=row["fingerprint"],
                    started_at=row["started_at"],
                    finished_at=row["finished_at"],
                    published_at=row["published_at"],
                    last_checked_at=row["last_checked_at"],
                )
                for row in rows
            ),
            total=total, limit=limit, offset=offset,
        )

    def tracks(self, *, limit: int = 100, offset: int = 0,
               album_id: Optional[int] = None,
               artist_id: Optional[int] = None,
               genre_id: Optional[int] = None,
               order: str = "catalogue") -> Page:
        self._validate_page(limit, offset)
        if order not in ("catalogue", "title"):
            raise ValueError("order must be 'catalogue' or 'title'")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return Page(items=(), total=0, limit=limit, offset=offset)
        where = []
        params = []
        for column, value in (
            ("t.album_id", album_id),
            ("t.artist_id", artist_id),
            ("t.genre_id", genre_id),
        ):
            if value is not None:
                if type(value) is not int or value < 1:
                    raise ValueError("entity ids must be positive integers")
                where.append(f"{column} = ?")
                params.append(value)
        return self._track_page(
            int(generation["id"]), " AND ".join(where), tuple(params),
            limit, offset, order,
        )

    def _track_page(self, generation_id: int, clause: str,
                    params: tuple, limit: int, offset: int,
                    order: str = "catalogue") -> Page:
        where = "t.generation_id = ?"
        full_params = (generation_id,) + params
        if clause:
            where += " AND " + clause
        total = int(self.store.connection.execute(
            f"SELECT COUNT(*) FROM tracks t WHERE {where}",
            full_params,
        ).fetchone()[0])
        if order == "title":
            order_clause = (
                "ORDER BY t.title_normalized, t.title_exact, "
                "t.device_track_id, t.id"
            )
        else:
            order_clause = (
                "ORDER BY COALESCE(t.all_songs_position, 9223372036854775807), "
                "t.device_track_id, t.id"
            )
        rows = self.store.connection.execute(
            f"""
            SELECT t.*, e.stable_key AS stable_key,
                   a.name_normalized AS artist_normalized,
                   al.name_normalized AS album_normalized,
                   g.name_normalized AS genre_normalized
            FROM tracks t
            JOIN library_entities e ON e.id = t.entity_id
            LEFT JOIN artists a ON a.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN genres g ON g.id = t.genre_id
            WHERE {where}
            {order_clause}
            LIMIT ? OFFSET ?
            """,
            full_params + (limit, offset),
        ).fetchall()
        flags = self._flags_for([int(row["id"]) for row in rows])
        return Page(
            items=tuple(self._track_record(row, flags.get(int(row["id"]), ()))
                        for row in rows),
            total=total, limit=limit, offset=offset,
        )

    def tracks_by_ids(self, track_ids) -> Tuple[TrackRecord, ...]:
        """Return tracks of the current generation in the order given."""
        ids = tuple(track_ids)
        if not ids:
            return ()
        self._validate_page(len(ids), 0)
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return ()
        found = {}
        # SQLite builds commonly cap host parameters at 999.
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            page = self._track_page(
                int(generation["id"]), f"t.id IN ({placeholders})", batch,
                len(batch), 0,
            )
            found.update((track.id, track) for track in page.items)
        return tuple(found[item] for item in ids if item in found)

    def track(self, track_id: int) -> TrackRecord:
        if type(track_id) is not int or track_id < 1:
            raise ValueError("track_id must be a positive integer")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            raise LibraryNotFoundError("no current catalogue generation")
        row = self.store.connection.execute(
            """
            SELECT t.*, e.stable_key AS stable_key,
                   a.name_normalized AS artist_normalized,
                   al.name_normalized AS album_normalized,
                   g.name_normalized AS genre_normalized
            FROM tracks t
            JOIN library_entities e ON e.id = t.entity_id
            LEFT JOIN artists a ON a.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN genres g ON g.id = t.genre_id
            WHERE t.generation_id = ? AND t.id = ?
            """,
            (int(generation["id"]), track_id),
        ).fetchone()
        if row is None:
            raise LibraryNotFoundError(f"unknown track {track_id}")
        flags = self._flags_for([track_id]).get(track_id, ())
        positions = self._positions_for(track_id)
        return self._track_record(row, flags, positions)

    def track_by_device_id(self, device_track_id: int) -> TrackRecord:
        if type(device_track_id) is not int or device_track_id < 0:
            raise ValueError("device_track_id must be a non-negative integer")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            raise LibraryNotFoundError("no current catalogue generation")
        row = self.store.connection.execute(
            "SELECT id FROM tracks WHERE generation_id = ? AND device_track_id = ?",
            (int(generation["id"]), device_track_id),
        ).fetchone()
        if row is None:
            raise LibraryNotFoundError(
                f"unknown device track {device_track_id}"
            )
        return self.track(int(row["id"]))

    def selection_preview(self, device_track_id: int) -> SelectionPreview:
        """Resolve one device track ID to a verified cached All Songs target.

        Every read is performed inside one SQLite read transaction so the
        track, position, mapping and total come from the same snapshot.  This
        is a cached preview only: it does not contact a device, validate the
        current playing state or produce a playback command.
        """
        if type(device_track_id) is not int or device_track_id < 0:
            raise ValueError("device_track_id must be a non-negative integer")
        with self._selection_snapshot() as (generation, profile_key, total):
            generation_id = int(generation["id"])
            connection = self.store.connection
            track_row = connection.execute(
                "SELECT id, device_track_id, all_songs_position, title_exact "
                "FROM tracks WHERE generation_id = ? AND device_track_id = ?",
                (generation_id, device_track_id),
            ).fetchone()
            if track_row is None:
                raise LibraryNotFoundError(
                    f"unknown device track {device_track_id} "
                    "in the current generation"
                )
            track_id = int(track_row["id"])
            evidence = self._selection_evidence(generation_id, (track_id,))
            return self._verified_preview(
                generation, profile_key, total, device_track_id, track_id,
                track_row["all_songs_position"], track_row["title_exact"], evidence,
            )

    def queue_tracks(self, device_track_ids):
        """Validate the distinct selections against one snapshot, in bounded batches."""
        ids = list(dict.fromkeys(device_track_ids))
        if not ids:
            return {}
        if any(type(value) is not int or value < 0 for value in ids):
            raise ValueError("device_track_id must be a non-negative integer")
        result = {}
        with self._selection_snapshot() as (generation, profile_key, total):
            for start in range(0, len(ids), 500):
                batch = tuple(ids[start:start + 500])
                placeholders = ",".join("?" for _ in batch)
                page = self._track_page(
                    int(generation["id"]), f"t.device_track_id IN ({placeholders})",
                    batch, len(batch), 0,
                )
                evidence = self._selection_evidence(
                    int(generation["id"]), tuple(track.id for track in page.items),
                )
                for track in page.items:
                    preview = self._verified_preview(
                        generation, profile_key, total, track.device_track_id,
                        track.id, track.all_songs_position, track.title, evidence,
                    )
                    result[track.device_track_id] = (track, preview)
                for value in batch:
                    if value not in result:
                        raise LibraryNotFoundError(f"unknown device track {value}")
        return result

    @contextmanager
    def _selection_snapshot(self):
        connection = self.store.connection
        connection.execute("BEGIN")
        try:
            device_id, profile_key = self._resolve_device()
            generation = self._current_generation(device_id)
            if generation is None:
                raise LibraryNotFoundError("no current catalogue generation")
            generation_id = int(generation["id"])
            if generation["status"] != "complete":
                raise LibraryConflictError(
                    f"current catalogue generation {generation_id} is not "
                    f"complete (status {generation['status']})"
                )

            total = int(connection.execute(
                "SELECT COUNT(*) FROM track_positions WHERE generation_id = ? "
                "AND context = 'all_songs' AND context_name = ''",
                (generation_id,),
            ).fetchone()[0])
            yield generation, profile_key, total
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")

    def _selection_evidence(self, generation_id, track_ids):
        """Keep every row so missing and duplicate mappings remain detectable."""
        evidence = {}
        if not track_ids:
            return evidence
        placeholders = ",".join("?" for _ in track_ids)
        rows = self.store.connection.execute(
            "SELECT p.track_id, p.device_track_id, p.position, "
            "m.track_id AS mapped_track, m.device_track_id AS mapped_device, m.verified "
            "FROM track_positions p LEFT JOIN playback_mappings m "
            "ON m.generation_id = p.generation_id AND m.context = p.context "
            "AND m.context_name = p.context_name AND m.position = p.position "
            "WHERE p.generation_id = ? AND p.context = 'all_songs' "
            f"AND p.context_name = '' AND p.track_id IN ({placeholders})",
            (generation_id, *track_ids),
        )
        for row in rows:
            evidence.setdefault(row["track_id"], []).append(row)
        return evidence

    @staticmethod
    def _verified_preview(generation, profile_key, total, device_track_id,
                          track_id, position, title, evidence):
        generation_id = int(generation["id"])
        if position is None:
            raise LibraryNotFoundError(
                f"device track {device_track_id} has no All Songs position"
            )
        if type(position) is not int:
            raise LibraryConflictError(
                f"All Songs position for device track {device_track_id} "
                "is not an integer"
            )
        if total <= 0 or not 0 <= position < total:
            raise LibraryConflictError(
                f"All Songs position {position} is outside the expected "
                f"total {total}"
            )

        position_rows = evidence.get(track_id)
        if not position_rows:
            raise LibraryNotFoundError(
                f"All Songs position evidence is missing for device track "
                f"{device_track_id}"
            )
        if len(position_rows) != 1:
            raise LibraryConflictError(
                f"All Songs position evidence for device track "
                f"{device_track_id} is inconsistent"
            )
        position_row = position_rows[0]
        if (type(position_row["position"]) is not int
                or position_row["position"] != position
                or int(position_row["device_track_id"]) != device_track_id):
            raise LibraryConflictError(
                f"All Songs position evidence for device track "
                f"{device_track_id} is inconsistent"
            )

        if position_row["mapped_track"] is None:
            raise LibraryNotFoundError(
                f"All Songs mapping is missing for position {position}"
            )
        if not position_row["verified"]:
            raise LibraryNotFoundError(
                f"All Songs mapping for position {position} is not verified"
            )
        if (int(position_row["mapped_track"]) != track_id
                or int(position_row["mapped_device"]) != device_track_id):
            raise LibraryConflictError(
                f"All Songs mapping for position {position} does not match "
                f"device track {device_track_id}"
            )

        reported_total = generation["reported_total"]
        if reported_total is not None and int(reported_total) != total:
            raise LibraryConflictError(
                f"All Songs position total {total} does not match the "
                f"generation total {int(reported_total)}"
            )

        return SelectionPreview(
            device_profile_key=profile_key,
            generation_id=generation_id,
            title=title,
            device_track_id=device_track_id,
            all_songs_position=position,
            all_songs_total=total,
            verified=True,
        )
    def albums(self, *, limit: int = 100, offset: int = 0,
               order: str = "catalogue") -> Page:
        return self._entities("albums", limit, offset, order)

    def album(self, album_id: int) -> AlbumRecord:
        """Return one album in the current generation by local album ID."""
        return self._entity_by_id("albums", album_id, "album")

    def _entity_by_id(self, table: str, entity_id: int, label: str):
        if type(entity_id) is not int or entity_id < 1:
            raise ValueError(f"{label}_id must be a positive integer")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            raise LibraryNotFoundError("no current catalogue generation")
        row = self.store.connection.execute(
            f"""
            SELECT x.*, e.stable_key AS stable_key
            FROM {table} x
            JOIN library_entities e ON e.id = x.entity_id
            WHERE x.generation_id = ? AND x.id = ?
            """,
            (int(generation["id"]), entity_id),
        ).fetchone()
        if row is None:
            raise LibraryNotFoundError(f"unknown {label} {entity_id}")
        return self._entity_record(table, row)

    def album_identity(self, album_id: int) -> AlbumIdentity:
        """Conservative identity from exact name and available artist metadata."""
        album = self.album(album_id)
        device_id, profile_key = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            raise LibraryNotFoundError("no current catalogue generation")
        rows = self.store.connection.execute(
            "SELECT artist_exact, album_artist_exact FROM tracks "
            "WHERE generation_id = ? AND album_id = ?",
            (int(generation["id"]), album_id),
        ).fetchall()
        album_artists = tuple(sorted({
            row["album_artist_exact"] for row in rows
            if row["album_artist_exact"]
        }))
        track_artists = tuple(sorted({
            row["artist_exact"] for row in rows
            if row["artist_exact"]
        }))
        strength = "artist-set" if (album_artists or track_artists) else "name-only"
        key = album_identity_key(
            profile_key, album.name, album_artists, track_artists, len(rows),
        )
        return AlbumIdentity(
            album_id=album_id,
            album_name=album.name,
            album_artists=album_artists,
            track_artists=track_artists,
            track_count=len(rows),
            key=key,
            strength=strength,
        )

    def artists(self, *, limit: int = 100, offset: int = 0,
                order: str = "catalogue") -> Page:
        return self._entities("artists", limit, offset, order)

    def artist(self, artist_id: int) -> ArtistRecord:
        """Return one artist in the current generation by local artist ID."""
        return self._entity_by_id("artists", artist_id, "artist")

    def genres(self, *, limit: int = 100, offset: int = 0,
               order: str = "catalogue") -> Page:
        return self._entities("genres", limit, offset, order)

    def genre(self, genre_id: int) -> GenreRecord:
        """Return one genre in the current generation by local genre ID."""
        return self._entity_by_id("genres", genre_id, "genre")

    def search_tracks(self, query: str, *, limit: int = 100,
                      offset: int = 0) -> Page:
        """Search tracks by normalized title, artist or album text.

        The query and stored values share the importer's ``normalize_text``
        policy: Unicode NFKC, case folding and whitespace collapsing.  Matching
        is a literal substring test, so ``%`` and ``_`` are ordinary characters
        and are never interpreted as SQL wildcards.  Display text is returned
        exactly as stored.
        """
        self._validate_page(limit, offset)
        normalized = self._normalize_query(query)
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return Page(items=(), total=0, limit=limit, offset=offset)
        clause = (
            "(instr(t.title_normalized, ?) > 0"
            " OR EXISTS (SELECT 1 FROM artists sa"
            " WHERE sa.generation_id = t.generation_id"
            " AND sa.name_exact = t.artist_exact"
            " AND instr(sa.name_normalized, ?) > 0)"
            " OR EXISTS (SELECT 1 FROM albums sb"
            " WHERE sb.generation_id = t.generation_id"
            " AND sb.name_exact = t.album_exact"
            " AND instr(sb.name_normalized, ?) > 0))"
        )
        return self._track_page(
            int(generation["id"]), clause,
            (normalized, normalized, normalized), limit, offset,
        )

    def search_albums(self, query: str, *, limit: int = 100,
                      offset: int = 0) -> Page:
        return self._search_entities("albums", query, limit, offset)

    def search_artists(self, query: str, *, limit: int = 100,
                       offset: int = 0) -> Page:
        return self._search_entities("artists", query, limit, offset)

    def search_genres(self, query: str, *, limit: int = 100,
                      offset: int = 0) -> Page:
        return self._search_entities("genres", query, limit, offset)

    def find_albums(self, name: str) -> Tuple[AlbumRecord, ...]:
        return self._find_entities("albums", name)

    def find_artists(self, name: str) -> Tuple[ArtistRecord, ...]:
        return self._find_entities("artists", name)

    def find_genres(self, name: str) -> Tuple[GenreRecord, ...]:
        return self._find_entities("genres", name)

    def album_tracks(self, album_id: int, *, limit: int = 100,
                     offset: int = 0) -> Page:
        return self.tracks(album_id=album_id, limit=limit, offset=offset)

    def artist_tracks(self, artist_id: int, *, limit: int = 100,
                      offset: int = 0) -> Page:
        return self.tracks(artist_id=artist_id, limit=limit, offset=offset)

    def genre_tracks(self, genre_id: int, *, limit: int = 100,
                     offset: int = 0) -> Page:
        return self.tracks(genre_id=genre_id, limit=limit, offset=offset)

    def album_tracks_by_name(self, name: str, *, limit: int = 100,
                             offset: int = 0) -> Page:
        return self._entity_tracks_by_name("albums", name, limit, offset)

    def artist_tracks_by_name(self, name: str, *, limit: int = 100,
                              offset: int = 0) -> Page:
        return self._entity_tracks_by_name("artists", name, limit, offset)

    def genre_tracks_by_name(self, name: str, *, limit: int = 100,
                             offset: int = 0) -> Page:
        return self._entity_tracks_by_name("genres", name, limit, offset)

    def context_tracks(self, context: str, context_name: str, *,
                       limit: int = 100, offset: int = 0) -> ContextTracks:
        self._validate_page(limit, offset)
        if context not in ("all_songs", "album_tracks", "artist_tracks",
                           "genre_tracks"):
            raise ValueError("unsupported context")
        if not isinstance(context_name, str):
            raise ValueError("context_name must be a string")
        if context != "all_songs" and not context_name:
            raise ValueError("context_name is required")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return ContextTracks(context, context_name, (), 0, limit, offset,
                                 False, ())
        generation_id = int(generation["id"])
        name = "" if context == "all_songs" else context_name
        total = int(self.store.connection.execute(
            "SELECT COUNT(*) FROM track_positions "
            "WHERE generation_id = ? AND context = ? AND context_name = ?",
            (generation_id, context, name),
        ).fetchone()[0])
        rows = self.store.connection.execute(
            """
            SELECT t.*, e.stable_key AS stable_key,
                   a.name_normalized AS artist_normalized,
                   al.name_normalized AS album_normalized,
                   g.name_normalized AS genre_normalized
            FROM track_positions p
            JOIN tracks t ON t.id = p.track_id
            JOIN library_entities e ON e.id = t.entity_id
            LEFT JOIN artists a ON a.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN genres g ON g.id = t.genre_id
            WHERE p.generation_id = ? AND p.context = ? AND p.context_name = ?
            ORDER BY p.position, t.id
            LIMIT ? OFFSET ?
            """,
            (generation_id, context, name, limit, offset),
        ).fetchall()
        candidates = self._candidate_ids(context, name)
        flags = self._flags_for([int(row["id"]) for row in rows])
        return ContextTracks(
            context=context,
            context_name=context_name,
            items=tuple(
                self._track_record(row, flags.get(int(row["id"]), ()))
                for row in rows
            ),
            total=total,
            limit=limit,
            offset=offset,
            ambiguous=len(candidates) > 1,
            candidate_ids=candidates,
        )

    def _candidate_ids(self, context: str, name: str) -> Tuple[int, ...]:
        if context == "all_songs":
            return ()
        table = {
            "album_tracks": "albums",
            "artist_tracks": "artists",
            "genre_tracks": "genres",
        }[context]
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return ()
        rows = self.store.connection.execute(
            f"SELECT id FROM {table} WHERE generation_id = ? AND name_exact = ? "
            "ORDER BY COALESCE(catalogue_position, 9223372036854775807), id",
            (int(generation["id"]), name),
        ).fetchall()
        return tuple(int(row["id"]) for row in rows)

    def _entity_tracks_by_name(self, table: str, name: str, limit: int,
                               offset: int) -> Page:
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a nonempty string")
        candidates = self._find_entities(table, name)
        if not candidates:
            raise LibraryNotFoundError(f"unknown {table[:-1]} name {name!r}")
        if len(candidates) > 1:
            raise AmbiguousEntityError(table[:-1], name, candidates)
        if table == "albums":
            return self.album_tracks(candidates[0].id, limit=limit, offset=offset)
        if table == "artists":
            return self.artist_tracks(candidates[0].id, limit=limit, offset=offset)
        return self.genre_tracks(candidates[0].id, limit=limit, offset=offset)

    @staticmethod
    def _normalize_query(query: str) -> str:
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if "\x00" in query:
            raise ValueError("query must not contain NUL")
        if len(query) > _MAX_QUERY_LENGTH:
            raise ValueError(
                f"query must be at most {_MAX_QUERY_LENGTH} characters"
            )
        normalized = normalize_text(query)
        if not normalized:
            raise ValueError("query must contain non-whitespace text")
        return normalized

    def _search_entities(self, table: str, query: str, limit: int,
                         offset: int) -> Page:
        self._validate_page(limit, offset)
        normalized = self._normalize_query(query)
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return Page(items=(), total=0, limit=limit, offset=offset)
        generation_id = int(generation["id"])
        total = int(self.store.connection.execute(
            f"SELECT COUNT(*) FROM {table} x "
            "WHERE x.generation_id = ? AND instr(x.name_normalized, ?) > 0",
            (generation_id, normalized),
        ).fetchone()[0])
        rows = self.store.connection.execute(
            f"""
            SELECT x.*, e.stable_key AS stable_key
            FROM {table} x
            JOIN library_entities e ON e.id = x.entity_id
            WHERE x.generation_id = ? AND instr(x.name_normalized, ?) > 0
            ORDER BY COALESCE(x.catalogue_position, 9223372036854775807),
                     x.name_exact, x.id
            LIMIT ? OFFSET ?
            """,
            (generation_id, normalized, limit, offset),
        ).fetchall()
        return Page(
            items=tuple(self._entity_record(table, row) for row in rows),
            total=total, limit=limit, offset=offset,
        )

    def _entities(self, table: str, limit: int, offset: int,
                  order: str = "catalogue") -> Page:
        self._validate_page(limit, offset)
        if order not in ("catalogue", "name"):
            raise ValueError("order must be 'catalogue' or 'name'")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return Page(items=(), total=0, limit=limit, offset=offset)
        generation_id = int(generation["id"])
        total = int(self.store.connection.execute(
            f"SELECT COUNT(*) FROM {table} WHERE generation_id = ?",
            (generation_id,),
        ).fetchone()[0])
        if order == "name":
            order_clause = "ORDER BY x.name_normalized, x.name_exact, x.id"
        else:
            order_clause = (
                "ORDER BY COALESCE(x.catalogue_position, 9223372036854775807), "
                "x.name_exact, x.id"
            )
        rows = self.store.connection.execute(
            f"""
            SELECT x.*, e.stable_key AS stable_key
            FROM {table} x
            JOIN library_entities e ON e.id = x.entity_id
            WHERE x.generation_id = ?
            {order_clause}
            LIMIT ? OFFSET ?
            """,
            (generation_id, limit, offset),
        ).fetchall()
        return Page(
            items=tuple(self._entity_record(table, row) for row in rows),
            total=total, limit=limit, offset=offset,
        )

    def _find_entities(self, table: str, name: str):
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a nonempty string")
        device_id, _ = self._resolve_device()
        generation = self._current_generation(device_id)
        if generation is None:
            return ()
        rows = self.store.connection.execute(
            f"""
            SELECT x.*, e.stable_key AS stable_key
            FROM {table} x
            JOIN library_entities e ON e.id = x.entity_id
            WHERE x.generation_id = ? AND x.name_exact = ?
            ORDER BY COALESCE(x.catalogue_position, 9223372036854775807), x.id
            """,
            (int(generation["id"]), name),
        ).fetchall()
        return tuple(self._entity_record(table, row) for row in rows)

    @staticmethod
    def _entity_record(table: str, row):
        if table == "albums":
            cls = AlbumRecord
        elif table == "artists":
            cls = ArtistRecord
        else:
            cls = GenreRecord
        return cls(
            id=int(row["id"]),
            stable_key=row["stable_key"],
            name=row["name_exact"],
            name_normalized=row["name_normalized"],
            device_count=row["device_count"],
            catalogue_position=row["catalogue_position"],
            ambiguous_name=bool(row["ambiguous_name"]),
        )

    def _flags_for(self, track_ids):
        if not track_ids:
            return {}
        result = {}
        # SQLite builds commonly cap host parameters at 999; keep batches small.
        for start in range(0, len(track_ids), 500):
            batch = tuple(track_ids[start:start + 500])
            placeholders = ",".join("?" for _ in batch)
            rows = self.store.connection.execute(
                f"SELECT track_id, field_name, flag FROM track_field_flags "
                f"WHERE track_id IN ({placeholders}) ORDER BY field_name, flag",
                batch,
            ).fetchall()
            for row in rows:
                result.setdefault(int(row["track_id"]), []).append(
                    f"{row['flag']}:{row['field_name']}"
                )
        return {key: tuple(value) for key, value in result.items()}

    def _positions_for(self, track_id: int):
        rows = self.store.connection.execute(
            """
            SELECT p.context, p.context_name, p.position, p.device_track_id,
                   m.verified
            FROM track_positions p
            LEFT JOIN playback_mappings m
              ON m.generation_id = p.generation_id
             AND m.context = p.context
             AND m.context_name = p.context_name
             AND m.position = p.position
            WHERE p.track_id = ?
            ORDER BY p.context, p.context_name, p.position
            """,
            (track_id,),
        ).fetchall()
        return tuple(
            TrackPosition(
                context=row["context"],
                context_name=row["context_name"],
                position=int(row["position"]),
                device_track_id=int(row["device_track_id"]),
                verified=bool(row["verified"]) if row["verified"] is not None else False,
            )
            for row in rows
        )

    @staticmethod
    def _track_record(row, flags, positions=()):
        def boolean(value):
            return None if value is None else bool(value)

        artist_normalized = row["artist_normalized"]
        if artist_normalized is None:
            artist_normalized = normalize_text(row["artist_exact"])
        album_normalized = row["album_normalized"]
        if album_normalized is None and row["album_exact"] is not None:
            album_normalized = normalize_text(row["album_exact"])
        genre_normalized = row["genre_normalized"]
        if genre_normalized is None and row["genre_exact"] is not None:
            genre_normalized = normalize_text(row["genre_exact"])
        return TrackRecord(
            id=int(row["id"]),
            stable_key=row["stable_key"],
            device_track_id=int(row["device_track_id"]),
            all_songs_position=row["all_songs_position"],
            title=row["title_exact"],
            title_normalized=row["title_normalized"],
            artist=row["artist_exact"],
            artist_normalized=artist_normalized,
            album=row["album_exact"],
            album_normalized=album_normalized,
            genre=row["genre_exact"],
            genre_normalized=genre_normalized,
            album_artist=row["album_artist_exact"],
            duration_ms=row["duration_ms"],
            track_number=row["track_number"],
            disc_number=row["disc_number"],
            sample_rate_hz=row["sample_rate_hz"],
            bit_depth=row["bit_depth"],
            bit_rate_kbps=row["bit_rate_kbps"],
            channel_count=row["channel_count"],
            is_sacd=boolean(row["is_sacd"]),
            is_cue=boolean(row["is_cue"]),
            is_dsd=boolean(row["is_dsd"]),
            file_format=row["file_format"],
            file_path=row["file_path"],
            raw_json=row["raw_json"],
            flags=tuple(flags),
            positions=tuple(positions),
            artist_id=(
                None if row["artist_id"] is None else int(row["artist_id"])
            ),
            album_id=(
                int(row["album_id"])
                if row["album_id"] is not None else None
            ),
        )
