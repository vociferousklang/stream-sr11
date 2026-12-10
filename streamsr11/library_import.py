"""Transactional catalogue import for the Stream SR11 music library.

The importer consumes the existing typed ``PaginationResult`` models.  It never
contacts a device.  A complete import is published atomically as one catalogue
generation; partial, cancelled or failed imports never replace the last
complete catalogue.
"""
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import unicodedata
import uuid

from .library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationResult,
    Track,
)
from .library_store import (
    DeviceProfile,
    LibraryConflictError,
    LibraryStore,
    StorageGeneration,
)


IMPORTER_VERSION = 1


class ImportState(str, Enum):
    RUNNING = "running"
    COMPLETE = "complete"
    UNCHANGED = "unchanged"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FAILED = "failed"
    # Emitted by the All Songs-only adapter when the current catalogue for the
    # same device and storage contains richer contexts that a complete All
    # Songs browse cannot reproduce.  It is never written to import_sessions.
    FULL_REFRESH_REQUIRED = "full_refresh_required"


@dataclass(frozen=True)
class ImportResult:
    # ``None`` only for a FULL_REFRESH_REQUIRED outcome: the adapter refuses
    # to start an import, so no import session exists.
    session_id: Optional[int]
    state: ImportState
    generation_id: Optional[int]
    previous_generation_id: Optional[int]
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    complete: bool
    reason: Optional[str]
    unchanged: bool
    fingerprint: Optional[str]
    started_at: str
    finished_at: str
    contexts: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()
    conflicts: Tuple[str, ...] = ()
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.state in (ImportState.COMPLETE, ImportState.UNCHANGED)

    @property
    def full_refresh_required(self) -> bool:
        return self.state is ImportState.FULL_REFRESH_REQUIRED


@dataclass(frozen=True)
class CatalogueSnapshot:
    """One offline catalogue observation, independent of transport."""

    device: DeviceProfile
    all_songs: PaginationResult
    albums: Optional[PaginationResult] = None
    artists: Optional[PaginationResult] = None
    genres: Optional[PaginationResult] = None
    album_tracks: Mapping[str, PaginationResult] = field(default_factory=dict)
    artist_tracks: Mapping[str, PaginationResult] = field(default_factory=dict)
    genre_tracks: Mapping[str, PaginationResult] = field(default_factory=dict)
    storage: Optional[StorageGeneration] = None
    source: str = "offline"
    observed_at: Optional[str] = None


def normalize_text(value: Optional[str]) -> Optional[str]:
    """Return a reversible display-normalisation key.

    The exact value is always stored separately.  This function does not strip
    punctuation, quotation marks or Unicode; it applies NFKC, case-folding and
    whitespace collapsing only.
    """
    if value is None:
        return None
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _json_exact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def raw_track_json(row: Track) -> str:
    """Return the canonical stored JSON for one raw catalogue track row.

    Importers, fingerprints and All Songs-only refresh guards all use this
    function so a stored row can be compared with a newly observed one without
    reinterpreting any field.
    """
    return _json_exact(_raw_track(row))


def _raw_track(row: Track) -> Dict[str, Any]:
    raw = dict(row.metadata)
    raw.setdefault("id", row.id)
    raw.setdefault("title", row.title)
    raw.setdefault("artist", row.artist)
    if row.album is not None:
        raw.setdefault("album", row.album)
    return raw


def _optional_int(metadata: Mapping[str, Any], keys: Sequence[str]) -> Optional[int]:
    for key in keys:
        value = metadata.get(key)
        if type(value) is int and value >= 0:
            return value
    return None


def _optional_bool(metadata: Mapping[str, Any], keys: Sequence[str]) -> Optional[int]:
    for key in keys:
        value = metadata.get(key)
        if type(value) is bool:
            return 1 if value else 0
    return None


def _optional_str(metadata: Mapping[str, Any], keys: Sequence[str]) -> Optional[str]:
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, str):
            return value
    return None


def _metadata_flags(metadata: Mapping[str, Any]) -> Iterable[Tuple[str, str]]:
    for flag, key in (
        ("truncated", "truncated_fields"),
        ("inferred", "inferred_fields"),
        ("unknown", "unknown_fields"),
    ):
        fields = metadata.get(key, ())
        if isinstance(fields, str):
            fields = (fields,)
        if isinstance(fields, (list, tuple, set)):
            for field_name in fields:
                if isinstance(field_name, str) and field_name:
                    yield field_name, flag


def _track_optional_fields(row: Track) -> Dict[str, Any]:
    metadata = row.metadata
    return {
        "album_artist_exact": _optional_str(
            metadata, ("album_artist", "albumartist", "song_album_artist_name"),
        ),
        "duration_ms": _optional_int(metadata, ("duration_ms", "song_duration_time")),
        "track_number": _optional_int(metadata, ("track_number", "song_track", "track")),
        "disc_number": _optional_int(metadata, ("disc_number", "disc")),
        "sample_rate_hz": _optional_int(metadata, ("sample_rate_hz", "song_sample_rate")),
        "bit_depth": _optional_int(metadata, ("bit_depth", "song_encoding_rate")),
        "bit_rate_kbps": _optional_int(metadata, ("bit_rate_kbps", "song_bit_rate")),
        "channel_count": _optional_int(metadata, ("channel_count", "song_channel")),
        "is_sacd": _optional_bool(metadata, ("is_sacd",)),
        "is_cue": _optional_bool(metadata, ("is_cue",)),
        "is_dsd": _optional_bool(metadata, ("is_dsd",)),
        "file_format": _optional_str(metadata, ("file_format", "format", "song_format")),
        "file_path": _optional_str(metadata, ("file_path", "path", "song_path")),
    }


class CatalogueImporter:
    """Validate and atomically publish one catalogue snapshot."""

    def __init__(self, store: LibraryStore):
        if not isinstance(store, LibraryStore):
            raise ValueError("A LibraryStore is required")
        self.store = store

    def import_catalogue(self, snapshot: CatalogueSnapshot) -> ImportResult:
        if not isinstance(snapshot, CatalogueSnapshot):
            raise ValueError("A CatalogueSnapshot is required")
        device_id = self.store.ensure_device(snapshot.device)
        storage_id = self.store.ensure_storage_generation(device_id, snapshot.storage)
        started_at = self.store.now()
        session_id = self._create_session(
            device_id, storage_id, started_at, snapshot.source,
        )
        try:
            state, reason, contexts = self._validate(snapshot)
            if state is not ImportState.COMPLETE:
                return self._finish_incomplete(
                    session_id, state, reason, contexts, started_at, snapshot,
                )
            fingerprint = self._fingerprint(snapshot)
            current = self.store.current_generation(device_id)
            if (current is not None
                    and current["status"] == "complete"
                    and current["fingerprint"] == fingerprint
                    and current["storage_generation_id"] == storage_id):
                finished = self.store.now()
                with self.store.transaction() as connection:
                    connection.execute(
                        "UPDATE catalogue_generations SET last_checked_at = ? "
                        "WHERE id = ?",
                        (finished, current["id"]),
                    )
                    connection.execute(
                        "UPDATE import_sessions SET state = 'unchanged', "
                        "finished_at = ?, catalogue_generation_id = ?, "
                        "fingerprint = ?, reported_total = ?, retrieved_count = ?, "
                        "pages = ?, reason = ? WHERE id = ?",
                        (
                            finished, current["id"], fingerprint,
                            snapshot.all_songs.reported_total,
                            snapshot.all_songs.retrieved_count,
                            snapshot.all_songs.pages, "catalogue unchanged",
                            session_id,
                        ),
                    )
                return ImportResult(
                    session_id=session_id,
                    state=ImportState.UNCHANGED,
                    generation_id=int(current["id"]),
                    previous_generation_id=int(current["id"]),
                    reported_total=snapshot.all_songs.reported_total,
                    retrieved_count=snapshot.all_songs.retrieved_count,
                    pages=snapshot.all_songs.pages,
                    complete=True,
                    reason="catalogue unchanged",
                    unchanged=True,
                    fingerprint=fingerprint,
                    started_at=started_at,
                    finished_at=finished,
                    contexts=contexts,
                )
            generation_id, finished = self._publish(
                device_id, storage_id, snapshot, fingerprint, started_at,
                session_id, contexts,
            )
            return ImportResult(
                session_id=session_id,
                state=ImportState.COMPLETE,
                generation_id=generation_id,
                previous_generation_id=(
                    int(current["id"]) if current is not None else None
                ),
                reported_total=snapshot.all_songs.reported_total,
                retrieved_count=snapshot.all_songs.retrieved_count,
                pages=snapshot.all_songs.pages,
                complete=True,
                reason=None,
                unchanged=False,
                fingerprint=fingerprint,
                started_at=started_at,
                finished_at=finished,
                contexts=contexts,
            )
        except Exception as exc:
            finished = self.store.now()
            error = f"{type(exc).__name__}: {exc}"
            with self.store.transaction() as connection:
                connection.execute(
                    "UPDATE import_sessions SET state = 'failed', finished_at = ?, "
                    "error = ?, reason = ? WHERE id = ?",
                    (finished, error, "import failed", session_id),
                )
            return ImportResult(
                session_id=session_id,
                state=ImportState.FAILED,
                generation_id=None,
                previous_generation_id=None,
                reported_total=getattr(snapshot.all_songs, "reported_total", None),
                retrieved_count=getattr(snapshot.all_songs, "retrieved_count", 0),
                pages=getattr(snapshot.all_songs, "pages", 0),
                complete=False,
                reason="import failed",
                unchanged=False,
                fingerprint=None,
                started_at=started_at,
                finished_at=finished,
                error=error,
            )

    def _create_session(
        self, device_id: int, storage_id: int, started_at: str, source: str,
    ) -> int:
        with self.store.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO import_sessions(
                    device_id, storage_generation_id, state, started_at,
                    created_at, source
                ) VALUES (?, ?, 'running', ?, ?, ?)
                """,
                (device_id, storage_id, started_at, started_at, source),
            )
            return int(cursor.lastrowid)

    def _finish_incomplete(
        self, session_id: int, state: ImportState,
        reason: Optional[str], contexts: Tuple[str, ...], started_at: str,
        snapshot: CatalogueSnapshot,
    ) -> ImportResult:
        finished = self.store.now()
        with self.store.transaction() as connection:
            connection.execute(
                "UPDATE import_sessions SET state = ?, finished_at = ?, reason = ?, "
                "reported_total = ?, retrieved_count = ?, pages = ? WHERE id = ?",
                (
                    state.value, finished, reason,
                    snapshot.all_songs.reported_total,
                    snapshot.all_songs.retrieved_count,
                    snapshot.all_songs.pages, session_id,
                ),
            )
        return ImportResult(
            session_id=session_id,
            state=state,
            generation_id=None,
            previous_generation_id=None,
            reported_total=snapshot.all_songs.reported_total,
            retrieved_count=snapshot.all_songs.retrieved_count,
            pages=snapshot.all_songs.pages,
            complete=False,
            reason=reason,
            unchanged=False,
            fingerprint=None,
            started_at=started_at,
            finished_at=finished,
            contexts=contexts,
        )

    def _validate(self, snapshot: CatalogueSnapshot):
        if not isinstance(snapshot.device, DeviceProfile):
            raise ValueError("snapshot.device must be a DeviceProfile")
        self._validate_result(
            snapshot.all_songs, BrowseContext.ALL_SONGS, Track, "all songs",
        )
        contexts = ["all_songs"]
        optional = (
            (snapshot.albums, BrowseContext.ALBUM, Album, "albums"),
            (snapshot.artists, BrowseContext.ARTIST, Artist, "artists"),
            (snapshot.genres, BrowseContext.GENRE, Genre, "genres"),
        )
        for result, context, row_type, label in optional:
            if result is None:
                continue
            self._validate_result(result, context, row_type, label)
            contexts.append(label)
        for mapping, context, label in (
            (snapshot.album_tracks, BrowseContext.ALBUM_TRACKS, "album_tracks"),
            (snapshot.artist_tracks, BrowseContext.ARTIST_TRACKS, "artist_tracks"),
            (snapshot.genre_tracks, BrowseContext.GENRE_TRACKS, "genre_tracks"),
        ):
            if not isinstance(mapping, Mapping):
                raise ValueError(f"{label} must be a mapping")
            for name, result in mapping.items():
                if not isinstance(name, str) or not name:
                    raise ValueError(f"{label} keys must be nonempty names")
                self._validate_result(result, context, Track, f"{label}:{name}")
                contexts.append(f"{label}:{name}")
        for result in (
            snapshot.all_songs, snapshot.albums, snapshot.artists, snapshot.genres,
            *snapshot.album_tracks.values(),
            *snapshot.artist_tracks.values(),
            *snapshot.genre_tracks.values(),
        ):
            if result is None:
                continue
            if not result.complete:
                reason = result.reason or "incomplete catalogue result"
                state = (
                    ImportState.CANCELLED
                    if "cancel" in reason.lower()
                    else ImportState.PARTIAL
                )
                return state, reason, tuple(contexts)
        return ImportState.COMPLETE, None, tuple(contexts)

    @staticmethod
    def _validate_result(result, context, row_type, label):
        if not isinstance(result, PaginationResult):
            raise ValueError(f"{label} must be a PaginationResult")
        if result.context != context:
            raise ValueError(f"{label} has context {result.context.value}")
        if not isinstance(result.rows, tuple):
            raise ValueError(f"{label} rows must be a tuple")
        for row in result.rows:
            if not isinstance(row, row_type):
                raise ValueError(f"{label} contains {type(row).__name__}")
        if result.complete:
            if result.reported_total is None:
                raise ValueError(f"{label} has no reported total")
            if result.reported_total != len(result.rows):
                raise ValueError(
                    f"{label} total {result.reported_total} does not match "
                    f"{len(result.rows)} rows"
                )
            if result.retrieved_count != len(result.rows):
                raise ValueError(
                    f"{label} retrieved count does not match rows"
                )

    def _fingerprint(self, snapshot: CatalogueSnapshot) -> str:
        digest = hashlib.sha256()

        def add(value):
            digest.update(_json_exact(value).encode("utf-8"))
            digest.update(b"\n")

        add({"importer": IMPORTER_VERSION, "kind": "all_songs"})
        add([snapshot.all_songs.reported_total, snapshot.all_songs.retrieved_count,
             snapshot.all_songs.pages])
        for row in snapshot.all_songs.rows:
            add([row.id, row.title, row.artist, row.album, _raw_track(row)])
        for key, result in (
            ("albums", snapshot.albums),
            ("artists", snapshot.artists),
            ("genres", snapshot.genres),
        ):
            if result is None:
                add([key, None])
                continue
            add([key, result.reported_total, result.retrieved_count, result.pages])
            for row in result.rows:
                add([row.name, row.count, dict(row.metadata)])
        for key, mapping in (
            ("album_tracks", snapshot.album_tracks),
            ("artist_tracks", snapshot.artist_tracks),
            ("genre_tracks", snapshot.genre_tracks),
        ):
            add([key])
            for name in sorted(mapping):
                result = mapping[name]
                add([name, result.reported_total, result.retrieved_count,
                     result.pages])
                for row in result.rows:
                    add([row.id, row.title, row.artist, row.album, _raw_track(row)])
        return digest.hexdigest()

    def _publish(
        self, device_id: int, storage_id: int, snapshot: CatalogueSnapshot,
        fingerprint: str, started_at: str, session_id: int,
        contexts: Tuple[str, ...],
    ):
        observed_at = snapshot.observed_at or self.store.now()
        current = self.store.current_generation(device_id)
        with self.store.transaction() as connection:
            ordinal = connection.execute(
                "SELECT COALESCE(MAX(ordinal), 0) + 1 "
                "FROM catalogue_generations WHERE device_id = ?",
                (device_id,),
            ).fetchone()[0]
            cursor = connection.execute(
                """
                INSERT INTO catalogue_generations(
                    device_id, storage_generation_id, ordinal, status,
                    is_current, started_at, reported_total, retrieved_count,
                    pages, fingerprint, source
                ) VALUES (?, ?, ?, 'complete', 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id, storage_id, ordinal, started_at,
                    snapshot.all_songs.reported_total,
                    snapshot.all_songs.retrieved_count, snapshot.all_songs.pages,
                    fingerprint, snapshot.source,
                ),
            )
            generation_id = int(cursor.lastrowid)
            provenance = self._provenance_rows(
                connection, generation_id, snapshot, observed_at,
            )
            entity_counter = _IdCounter(connection, "library_entities")
            artist_counter = _IdCounter(connection, "artists")
            album_counter = _IdCounter(connection, "albums")
            genre_counter = _IdCounter(connection, "genres")
            track_counter = _IdCounter(connection, "tracks")
            artist_map: Dict[str, List[int]] = {}
            album_map: Dict[str, List[int]] = {}
            genre_map: Dict[str, List[int]] = {}
            entity_rows: List[tuple] = []
            artist_rows: List[tuple] = []
            album_rows: List[tuple] = []
            genre_rows: List[tuple] = []

            def new_entity(kind: str) -> int:
                entity_id = entity_counter.next()
                entity_rows.append((
                    entity_id, device_id, kind, uuid.uuid4().hex,
                    observed_at, None, None,
                ))
                return entity_id

            def add_artist(name, count, position, provenance_id, raw_json):
                entity_id = new_entity("artist")
                row_id = artist_counter.next()
                artist_rows.append((
                    row_id, generation_id, entity_id, name, normalize_text(name),
                    normalize_text(name), count, position, 0, provenance_id,
                    raw_json,
                ))
                artist_map.setdefault(name, []).append(row_id)

            def add_album(name, count, position, provenance_id, raw_json):
                entity_id = new_entity("album")
                row_id = album_counter.next()
                album_rows.append((
                    row_id, generation_id, entity_id, name, normalize_text(name),
                    normalize_text(name), count, position, 0, provenance_id,
                    raw_json,
                ))
                album_map.setdefault(name, []).append(row_id)

            def add_genre(name, count, position, provenance_id, raw_json):
                entity_id = new_entity("genre")
                row_id = genre_counter.next()
                genre_rows.append((
                    row_id, generation_id, entity_id, name, normalize_text(name),
                    normalize_text(name), count, position, 0, provenance_id,
                    raw_json,
                ))
                genre_map.setdefault(name, []).append(row_id)

            for index, row in enumerate(_rows(snapshot.artists)):
                add_artist(row.name, row.count, index, provenance["artists"],
                           _json_exact(dict(row.metadata)))
            for index, row in enumerate(_rows(snapshot.albums)):
                add_album(row.name, row.count, index, provenance["albums"],
                          _json_exact(dict(row.metadata)))
            for index, row in enumerate(_rows(snapshot.genres)):
                add_genre(row.name, row.count, index, provenance["genres"],
                          _json_exact(dict(row.metadata)))

            track_rows: Dict[int, Dict[str, Any]] = {}
            track_order: List[int] = []
            positions: List[tuple] = []
            mappings: List[tuple] = []
            flags: List[tuple] = []
            all_songs_provenance = provenance["all_songs"]

            def resolve(kind, name, mapping, add, provenance_id, raw_json, flags_for):
                if not name:
                    return None
                ids = mapping.get(name)
                if ids is None:
                    add(name, None, None, provenance_id, raw_json)
                    ids = mapping[name]
                if len(ids) == 1:
                    return ids[0]
                flags_for.append(("ambiguous", kind))
                return None

            for position, row in enumerate(snapshot.all_songs.rows):
                raw_json = raw_track_json(row)
                optional = _track_optional_fields(row)
                album_exact = row.album
                genre_exact = _optional_str(
                    row.metadata, ("genre", "song_style_name"),
                )
                album_exact = album_exact or _optional_str(
                    row.metadata, ("album", "song_album_name"),
                )
                artist_flags: List[Tuple[str, str]] = []
                album_flags: List[Tuple[str, str]] = []
                genre_flags: List[Tuple[str, str]] = []
                artist_id = resolve(
                    "artist", row.artist, artist_map, add_artist,
                    all_songs_provenance, raw_json, artist_flags,
                )
                album_id = resolve(
                    "album", album_exact, album_map, add_album,
                    all_songs_provenance, raw_json, album_flags,
                )
                genre_id = resolve(
                    "genre", genre_exact, genre_map, add_genre,
                    all_songs_provenance, raw_json, genre_flags,
                )
                existing = track_rows.get(row.id)
                if existing is not None:
                    if (existing["title_exact"] != row.title
                            or existing["artist_exact"] != row.artist
                            or existing["album_exact"] != album_exact):
                        raise LibraryConflictError(
                            f"device track {row.id} has conflicting All Songs metadata"
                        )
                    if existing["genre_exact"] is None and genre_exact is not None:
                        existing["genre_exact"] = genre_exact
                        existing["genre_id"] = genre_id
                    elif (genre_exact is not None
                          and existing["genre_exact"] != genre_exact):
                        raise LibraryConflictError(
                            f"device track {row.id} has conflicting genre metadata"
                        )
                    _merge_optional(existing, optional)
                else:
                    entity_id = new_entity("track")
                    track_id = track_counter.next()
                    existing = {
                        "id": track_id,
                        "generation_id": generation_id,
                        "entity_id": entity_id,
                        "device_track_id": row.id,
                        "all_songs_position": position,
                        "title_exact": row.title,
                        "title_normalized": normalize_text(row.title),
                        "artist_id": artist_id,
                        "artist_exact": row.artist,
                        "album_id": album_id,
                        "album_exact": album_exact,
                        "genre_id": genre_id,
                        "genre_exact": genre_exact,
                        "raw_json": raw_json,
                        "provenance_id": all_songs_provenance,
                        "first_seen_at": observed_at,
                        **optional,
                    }
                    track_rows[row.id] = existing
                    track_order.append(row.id)
                positions.append((
                    generation_id, existing["id"], "all_songs", "", position,
                    row.id, all_songs_provenance,
                ))
                mappings.append((
                    generation_id, existing["id"], row.id, "all_songs", "",
                    position, 1, all_songs_provenance, observed_at,
                ))
                for field_name, flag in _metadata_flags(row.metadata):
                    flags.append((
                        existing["id"], field_name, flag,
                        all_songs_provenance, "row metadata",
                    ))
                for field_name, flag in artist_flags:
                    flags.append((existing["id"], field_name, flag,
                                  all_songs_provenance, None))
                for field_name, flag in album_flags:
                    flags.append((existing["id"], field_name, flag,
                                  all_songs_provenance, None))
                for field_name, flag in genre_flags:
                    flags.append((existing["id"], field_name, flag,
                                  all_songs_provenance, None))

            for name, result in snapshot.album_tracks.items():
                prov = provenance[("album_tracks", name)]
                album_ids = album_map.get(name, [])
                if not album_ids:
                    add_album(name, None, None, prov, None)
                    album_ids = album_map[name]
                for position, row in enumerate(result.rows):
                    track = self._context_track(
                        track_rows, row, "album_tracks", name,
                    )
                    self._merge_context_album(
                        track, name, album_ids, flags, prov,
                    )
                    positions.append((
                        generation_id, track["id"], "album_tracks", name,
                        position, row.id, prov,
                    ))
                    mappings.append((
                        generation_id, track["id"], row.id, "album_tracks",
                        name, position, 1, prov, observed_at,
                    ))
            for name, result in snapshot.artist_tracks.items():
                prov = provenance[("artist_tracks", name)]
                for position, row in enumerate(result.rows):
                    track = self._context_track(
                        track_rows, row, "artist_tracks", name,
                    )
                    if track["artist_exact"] != row.artist:
                        raise LibraryConflictError(
                            f"device track {row.id} has conflicting artist context"
                        )
                    positions.append((
                        generation_id, track["id"], "artist_tracks", name,
                        position, row.id, prov,
                    ))
                    mappings.append((
                        generation_id, track["id"], row.id, "artist_tracks",
                        name, position, 1, prov, observed_at,
                    ))
            for name, result in snapshot.genre_tracks.items():
                prov = provenance[("genre_tracks", name)]
                genre_ids = genre_map.get(name, [])
                if not genre_ids:
                    add_genre(name, None, None, prov, None)
                    genre_ids = genre_map[name]
                for position, row in enumerate(result.rows):
                    track = self._context_track(
                        track_rows, row, "genre_tracks", name,
                    )
                    self._merge_context_genre(
                        track, name, genre_ids, flags, prov,
                    )
                    positions.append((
                        generation_id, track["id"], "genre_tracks", name,
                        position, row.id, prov,
                    ))
                    mappings.append((
                        generation_id, track["id"], row.id, "genre_tracks",
                        name, position, 1, prov, observed_at,
                    ))

            connection.executemany(
                "INSERT INTO library_entities("
                "id, device_id, kind, stable_key, created_at, merged_into_id, note"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)", entity_rows,
            )
            connection.executemany(
                "INSERT INTO artists("
                "id, generation_id, entity_id, name_exact, name_normalized, "
                "sort_name, device_count, catalogue_position, ambiguous_name, "
                "provenance_id, raw_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", artist_rows,
            )
            connection.executemany(
                "INSERT INTO albums("
                "id, generation_id, entity_id, name_exact, name_normalized, "
                "sort_name, device_count, catalogue_position, ambiguous_name, "
                "provenance_id, raw_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", album_rows,
            )
            connection.executemany(
                "INSERT INTO genres("
                "id, generation_id, entity_id, name_exact, name_normalized, "
                "sort_name, device_count, catalogue_position, ambiguous_name, "
                "provenance_id, raw_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", genre_rows,
            )
            connection.executemany(
                "INSERT INTO tracks("
                "id, generation_id, entity_id, device_track_id, "
                "all_songs_position, title_exact, title_normalized, artist_id, "
                "artist_exact, album_id, album_exact, genre_id, genre_exact, "
                "album_artist_exact, duration_ms, track_number, disc_number, "
                "sample_rate_hz, bit_depth, bit_rate_kbps, channel_count, "
                "is_sacd, is_cue, is_dsd, file_format, file_path, raw_json, "
                "provenance_id, first_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        row["id"], generation_id, row["entity_id"],
                        row["device_track_id"], row["all_songs_position"],
                        row["title_exact"], row["title_normalized"],
                        row["artist_id"], row["artist_exact"], row["album_id"],
                        row["album_exact"], row["genre_id"], row["genre_exact"],
                        row.get("album_artist_exact"), row.get("duration_ms"),
                        row.get("track_number"), row.get("disc_number"),
                        row.get("sample_rate_hz"), row.get("bit_depth"),
                        row.get("bit_rate_kbps"), row.get("channel_count"),
                        row.get("is_sacd"), row.get("is_cue"), row.get("is_dsd"),
                        row.get("file_format"), row.get("file_path"),
                        row["raw_json"], row["provenance_id"],
                        row["first_seen_at"],
                    )
                    for row in (track_rows[key] for key in track_order)
                ],
            )
            connection.executemany(
                "INSERT INTO track_positions("
                "generation_id, track_id, context, context_name, position, "
                "device_track_id, provenance_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                positions,
            )
            connection.executemany(
                "INSERT INTO playback_mappings("
                "generation_id, track_id, device_track_id, context, "
                "context_name, position, verified, provenance_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", mappings,
            )
            connection.executemany(
                "INSERT OR IGNORE INTO track_field_flags("
                "track_id, field_name, flag, provenance_id, note) "
                "VALUES (?, ?, ?, ?, ?)", flags,
            )
            for table in ("artists", "albums", "genres"):
                connection.execute(
                    f"UPDATE {table} SET ambiguous_name = 1 "
                    f"WHERE generation_id = ? AND name_exact IN ("
                    f"SELECT name_exact FROM {table} WHERE generation_id = ? "
                    f"GROUP BY name_exact HAVING COUNT(*) > 1)",
                    (generation_id, generation_id),
                )
            if current is not None:
                connection.execute(
                    "UPDATE catalogue_generations SET is_current = 0 WHERE id = ?",
                    (current["id"],),
                )
            # Capture the single completion timestamp for this publication at
            # the end of the transaction.  The generation's publication fields,
            # the import session and the returned result must all agree.
            finished_at = self.store.now()
            connection.execute(
                "UPDATE catalogue_generations SET is_current = 1, "
                "published_at = ?, finished_at = ?, last_checked_at = ? "
                "WHERE id = ?",
                (finished_at, finished_at, finished_at, generation_id),
            )
            # The session records completion only after the catalogue is
            # published and made current, and does so inside this same
            # transaction.  A failure here rolls back the new generation,
            # every catalogue row it introduced and the pointer switch, so a
            # failed import can never displace the last successful catalogue.
            connection.execute(
                "UPDATE import_sessions SET state = 'complete', finished_at = ?, "
                "catalogue_generation_id = ?, fingerprint = ?, "
                "reported_total = ?, retrieved_count = ?, pages = ?, "
                "diagnostics_json = ? WHERE id = ?",
                (
                    finished_at, generation_id, fingerprint,
                    snapshot.all_songs.reported_total,
                    snapshot.all_songs.retrieved_count,
                    snapshot.all_songs.pages,
                    _json_exact({"contexts": contexts}),
                    session_id,
                ),
            )
        return generation_id, finished_at

    @staticmethod
    def _context_track(track_rows, row, context, name):
        track = track_rows.get(row.id)
        if track is None:
            raise LibraryConflictError(
                f"{context} track {row.id} is missing from All Songs"
            )
        if track["title_exact"] != row.title or track["artist_exact"] != row.artist:
            raise LibraryConflictError(
                f"device track {row.id} has conflicting {context} metadata"
            )
        return track

    @staticmethod
    def _merge_context_album(track, name, album_ids, flags, provenance_id):
        if track["album_exact"] not in (None, name):
            raise LibraryConflictError(
                f"device track {track['device_track_id']} has conflicting albums"
            )
        track["album_exact"] = name
        if len(album_ids) == 1:
            track["album_id"] = album_ids[0]
        else:
            track["album_id"] = None
            flags.append((track["id"], "album", "ambiguous", provenance_id, None))

    @staticmethod
    def _merge_context_genre(track, name, genre_ids, flags, provenance_id):
        if track["genre_exact"] not in (None, name):
            raise LibraryConflictError(
                f"device track {track['device_track_id']} has conflicting genres"
            )
        track["genre_exact"] = name
        if len(genre_ids) == 1:
            track["genre_id"] = genre_ids[0]
        else:
            track["genre_id"] = None
            flags.append((track["id"], "genre", "ambiguous", provenance_id, None))

    def _provenance_rows(
        self, connection, generation_id: int, snapshot: CatalogueSnapshot,
        observed_at: str,
    ):
        result = {"all_songs": None, "albums": None, "artists": None,
                  "genres": None}

        def insert(kind, context, name):
            cursor = connection.execute(
                "INSERT INTO metadata_provenance("
                "generation_id, source_kind, source_context, source_name, "
                "source_position, observed_at, raw_json, is_verified, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (generation_id, kind, context, name, None, observed_at,
                 None, "offline catalogue import"),
            )
            return int(cursor.lastrowid)

        result["all_songs"] = insert(
            "library_all_songs", "all_songs", None,
        )
        if snapshot.albums is not None:
            result["albums"] = insert("library_albums", "album", None)
        if snapshot.artists is not None:
            result["artists"] = insert("library_artists", "artist", None)
        if snapshot.genres is not None:
            result["genres"] = insert("library_genres", "genre", None)
        for name in snapshot.album_tracks:
            result[("album_tracks", name)] = insert(
                "library_album_tracks", "album_tracks", name,
            )
        for name in snapshot.artist_tracks:
            result[("artist_tracks", name)] = insert(
                "library_artist_tracks", "artist_tracks", name,
            )
        for name in snapshot.genre_tracks:
            result[("genre_tracks", name)] = insert(
                "library_genre_tracks", "genre_tracks", name,
            )
        return result


def _rows(result: Optional[PaginationResult]):
    return result.rows if result is not None else ()


def _merge_optional(existing, optional):
    for key, value in optional.items():
        if existing.get(key) is None and value is not None:
            existing[key] = value


class _IdCounter:
    def __init__(self, connection, table):
        self._value = int(connection.execute(
            f"SELECT COALESCE(MAX(id), 0) FROM {table}"
        ).fetchone()[0])

    def next(self) -> int:
        self._value += 1
        return self._value
