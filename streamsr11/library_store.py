"""Persistent SQLite foundation for the Stream SR11 music library.

The device catalogue is stored separately from user-owned state.  Every
catalogue row is scoped to a device and a published catalogue generation; an
SR11 track ID or catalogue position is never treated as a global identifier.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import threading
from typing import Callable, Iterator, Optional
from urllib.parse import quote


LIBRARY_SCHEMA_VERSION = 1
LIBRARY_APPLICATION_ID = 0x54414C42  # "TALB"

# Tables the read-only opener requires before it accepts a database.  Missing
# tables mean the file is not a Stream SR11 library or the schema is incomplete.
_REQUIRED_LIBRARY_TABLES = frozenset({
    "schema_migrations",
    "devices",
    "storage_generations",
    "catalogue_generations",
    "import_sessions",
    "library_entities",
    "tracks",
    "track_positions",
    "playback_mappings",
    "artists",
    "albums",
    "genres",
})


class LibraryError(RuntimeError):
    """Base error for the local music library."""


class LibrarySchemaError(LibraryError):
    """The database schema is invalid or unsupported."""


class UnsupportedLibrarySchemaError(LibrarySchemaError):
    """The database was created by a newer library schema."""


class LibraryConflictError(LibraryError):
    """The catalogue contains a conflicting duplicate or mapping."""


class LibraryNotFoundError(LibraryError):
    """The requested library entity or generation does not exist."""


class AmbiguousEntityError(LibraryError):
    """An exact name matches more than one device entity."""

    def __init__(self, kind: str, name: str, candidates):
        self.kind = kind
        self.name = name
        self.candidates = tuple(candidates)
        super().__init__(
            f"{kind} name {name!r} is ambiguous; "
            f"{len(self.candidates)} candidates exist"
        )


@dataclass(frozen=True)
class DeviceProfile:
    """Stable configuration key for one SR11 profile.

    No credentials or private filesystem paths belong here.
    """

    profile_key: str
    display_name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    profile: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.profile_key, str) or not self.profile_key:
            raise ValueError("profile_key must be a nonempty string")
        if self.port is not None and (type(self.port) is not int or not 0 <= self.port <= 65535):
            raise ValueError("port must be between 0 and 65535")


@dataclass(frozen=True)
class StorageGeneration:
    """Caller-supplied evidence of one storage/catalogue epoch."""

    ordinal: int
    label: Optional[str] = None
    evidence: Optional[str] = None
    observed_at: Optional[str] = None

    def __post_init__(self):
        if type(self.ordinal) is not int or self.ordinal < 0:
            raise ValueError("ordinal must be a non-negative integer")
        if self.label is not None and not isinstance(self.label, str):
            raise ValueError("label must be a string when supplied")
        if self.evidence is not None and not isinstance(self.evidence, str):
            raise ValueError("evidence must be a string when supplied")
        if self.observed_at is not None and not isinstance(self.observed_at, str):
            raise ValueError("observed_at must be an ISO string when supplied")


_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_key TEXT NOT NULL UNIQUE,
    display_name TEXT,
    host TEXT,
    port INTEGER,
    profile TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS storage_generations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    label TEXT,
    evidence TEXT,
    observed_at TEXT NOT NULL,
    UNIQUE(device_id, ordinal)
);

CREATE TABLE IF NOT EXISTS catalogue_generations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    storage_generation_id INTEGER REFERENCES storage_generations(id) ON DELETE SET NULL,
    ordinal INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('complete','partial','cancelled','failed','superseded')),
    is_current INTEGER NOT NULL DEFAULT 0 CHECK(is_current IN (0,1)),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    published_at TEXT,
    last_checked_at TEXT,
    reported_total INTEGER,
    retrieved_count INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT,
    source TEXT,
    note TEXT,
    UNIQUE(device_id, ordinal)
);
CREATE UNIQUE INDEX IF NOT EXISTS catalogue_one_current_per_device
    ON catalogue_generations(device_id) WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS import_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    storage_generation_id INTEGER REFERENCES storage_generations(id) ON DELETE SET NULL,
    catalogue_generation_id INTEGER REFERENCES catalogue_generations(id) ON DELETE SET NULL,
    state TEXT NOT NULL CHECK(state IN ('running','complete','unchanged','partial','cancelled','failed')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    reported_total INTEGER,
    retrieved_count INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT,
    source TEXT,
    reason TEXT,
    error TEXT,
    diagnostics_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS import_sessions_device_time
    ON import_sessions(device_id, started_at DESC);

CREATE TABLE IF NOT EXISTS metadata_provenance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    source_kind TEXT NOT NULL,
    source_context TEXT,
    source_name TEXT,
    source_position INTEGER,
    observed_at TEXT NOT NULL,
    raw_json TEXT,
    is_verified INTEGER NOT NULL DEFAULT 1 CHECK(is_verified IN (0,1)),
    note TEXT
);
CREATE INDEX IF NOT EXISTS metadata_provenance_generation
    ON metadata_provenance(generation_id, source_kind);

CREATE TABLE IF NOT EXISTS library_entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('track','album','artist','genre')),
    stable_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    merged_into_id INTEGER REFERENCES library_entities(id) ON DELETE SET NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS library_entities_device_kind
    ON library_entities(device_id, kind);

CREATE TABLE IF NOT EXISTS artists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    name_exact TEXT NOT NULL,
    name_normalized TEXT NOT NULL,
    sort_name TEXT,
    device_count INTEGER,
    catalogue_position INTEGER,
    ambiguous_name INTEGER NOT NULL DEFAULT 0 CHECK(ambiguous_name IN (0,1)),
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS artists_generation_name ON artists(generation_id, name_exact);
CREATE INDEX IF NOT EXISTS artists_generation_position ON artists(generation_id, catalogue_position, id);

CREATE TABLE IF NOT EXISTS albums (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    name_exact TEXT NOT NULL,
    name_normalized TEXT NOT NULL,
    sort_name TEXT,
    device_count INTEGER,
    catalogue_position INTEGER,
    ambiguous_name INTEGER NOT NULL DEFAULT 0 CHECK(ambiguous_name IN (0,1)),
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS albums_generation_name ON albums(generation_id, name_exact);
CREATE INDEX IF NOT EXISTS albums_generation_position ON albums(generation_id, catalogue_position, id);

CREATE TABLE IF NOT EXISTS genres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    name_exact TEXT NOT NULL,
    name_normalized TEXT NOT NULL,
    sort_name TEXT,
    device_count INTEGER,
    catalogue_position INTEGER,
    ambiguous_name INTEGER NOT NULL DEFAULT 0 CHECK(ambiguous_name IN (0,1)),
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS genres_generation_name ON genres(generation_id, name_exact);
CREATE INDEX IF NOT EXISTS genres_generation_position ON genres(generation_id, catalogue_position, id);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    device_track_id INTEGER NOT NULL,
    all_songs_position INTEGER,
    title_exact TEXT NOT NULL,
    title_normalized TEXT NOT NULL,
    artist_id INTEGER REFERENCES artists(id) ON DELETE SET NULL,
    artist_exact TEXT NOT NULL,
    album_id INTEGER REFERENCES albums(id) ON DELETE SET NULL,
    album_exact TEXT,
    genre_id INTEGER REFERENCES genres(id) ON DELETE SET NULL,
    genre_exact TEXT,
    album_artist_exact TEXT,
    duration_ms INTEGER,
    track_number INTEGER,
    disc_number INTEGER,
    sample_rate_hz INTEGER,
    bit_depth INTEGER,
    bit_rate_kbps INTEGER,
    channel_count INTEGER,
    is_sacd INTEGER CHECK(is_sacd IS NULL OR is_sacd IN (0,1)),
    is_cue INTEGER CHECK(is_cue IS NULL OR is_cue IN (0,1)),
    is_dsd INTEGER CHECK(is_dsd IS NULL OR is_dsd IN (0,1)),
    file_format TEXT,
    file_path TEXT,
    raw_json TEXT,
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    first_seen_at TEXT NOT NULL,
    UNIQUE(generation_id, device_track_id)
);
CREATE INDEX IF NOT EXISTS tracks_generation_position
    ON tracks(generation_id, all_songs_position, device_track_id, id);
CREATE INDEX IF NOT EXISTS tracks_generation_artist ON tracks(generation_id, artist_id);
CREATE INDEX IF NOT EXISTS tracks_generation_album ON tracks(generation_id, album_id);
CREATE INDEX IF NOT EXISTS tracks_generation_genre ON tracks(generation_id, genre_id);

CREATE TABLE IF NOT EXISTS track_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    context TEXT NOT NULL,
    context_name TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL,
    device_track_id INTEGER NOT NULL,
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    UNIQUE(generation_id, context, context_name, position)
);
CREATE INDEX IF NOT EXISTS track_positions_track ON track_positions(generation_id, track_id);
CREATE INDEX IF NOT EXISTS track_positions_context
    ON track_positions(generation_id, context, context_name, position);

CREATE TABLE IF NOT EXISTS playback_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id INTEGER NOT NULL REFERENCES catalogue_generations(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    device_track_id INTEGER NOT NULL,
    context TEXT NOT NULL,
    context_name TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL,
    verified INTEGER NOT NULL DEFAULT 1 CHECK(verified IN (0,1)),
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE(generation_id, context, context_name, position)
);
CREATE INDEX IF NOT EXISTS playback_mappings_track ON playback_mappings(generation_id, track_id);

CREATE TABLE IF NOT EXISTS track_field_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    flag TEXT NOT NULL CHECK(flag IN ('inferred','truncated','unknown','ambiguous','conflict')),
    provenance_id INTEGER REFERENCES metadata_provenance(id) ON DELETE SET NULL,
    note TEXT,
    UNIQUE(track_id, field_name, flag)
);
CREATE INDEX IF NOT EXISTS track_field_flags_track ON track_field_flags(track_id);

-- Reserved user-owned tables. No API writes these yet. They reference
-- stable local entity keys, never generation-specific device identifiers.
CREATE TABLE IF NOT EXISTS user_favourites (
    entity_id INTEGER PRIMARY KEY REFERENCES library_entities(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS user_playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_playlist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL REFERENCES user_playlists(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    added_at TEXT NOT NULL,
    UNIQUE(playlist_id, position)
);

CREATE TABLE IF NOT EXISTS user_listening_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    played_at TEXT NOT NULL,
    source TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS artwork_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    source TEXT,
    uri TEXT,
    fetched_at TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS metadata_enrichment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES library_entities(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    value_exact TEXT,
    source TEXT,
    confidence REAL,
    applied_at TEXT NOT NULL,
    note TEXT
);
"""


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def iso_timestamp(value: datetime) -> str:
    if not isinstance(value, datetime):
        raise ValueError("clock must return a datetime")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


class LibraryStore:
    """One SQLite connection and schema owner for the local library.

    The default mode is writable and preserves the existing behaviour: it
    creates a missing database, applies schema version 1, sets WAL/full
    synchronous mode, recovers interrupted import sessions and restricts the
    file permissions.  ``readonly=True`` (or :meth:`open_read_only`) opens an
    existing database strictly for reading.  A read-only open never creates a
    missing file or directory, never migrates, never recovers sessions, never
    changes the journal mode and never changes file permissions.

    The read-only connection uses ordinary SQLite ``mode=ro`` semantics and
    locking.  It therefore reads committed WAL data, and later queries see
    commits made by another connection while it remains open.  SQLite may
    create or update the ``-wal`` and ``-shm`` sidecars as needed to read the
    WAL; the primary database file itself is not written.  An ``immutable``
    connection is deliberately not used because it bypasses locking and can
    return stale data to a long-lived reader.
    """

    def __init__(self, path, *, clock: Callable[[], datetime] = _default_clock,
                 readonly: bool = False):
        if not isinstance(path, (str, os.PathLike)):
            raise ValueError("A library database path is required")
        self.path = Path(path)
        self._clock = clock
        self._readonly = bool(readonly)
        self._connection: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()

    @classmethod
    def open_read_only(cls, path, *,
                       clock: Callable[[], datetime] = _default_clock):
        """Open an existing library database without any write capability."""
        return cls(path, clock=clock, readonly=True).open()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise LibraryError("LibraryStore is not open")
        return self._connection

    @property
    def is_open(self) -> bool:
        return self._connection is not None

    @property
    def is_read_only(self) -> bool:
        return self._readonly

    @property
    def schema_version(self) -> int:
        return int(self.connection.execute("PRAGMA user_version").fetchone()[0])

    def now(self) -> str:
        return iso_timestamp(self._clock())

    def open(self):
        with self._lock:
            if self._connection is not None:
                return self
            if self._readonly:
                return self._open_read_only()
            if str(self.path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(
                str(self.path), isolation_level=None, check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            self._connection = connection
            try:
                self._migrate()
                self.recover_interrupted_imports()
            except BaseException:
                connection.close()
                self._connection = None
                raise
            if str(self.path) != ":memory:":
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            return self

    def _open_read_only(self):
        if str(self.path) == ":memory:":
            raise LibraryError(
                "read-only opening requires an existing database file"
            )
        if not self.path.exists():
            raise LibraryError(
                f"library database does not exist: {self.path}"
            )
        if not self.path.is_file():
            raise LibraryError(
                f"library database is not a regular file: {self.path}"
            )
        # ``mode=ro`` makes SQLite itself refuse writes while preserving normal
        # locking and read-transaction semantics.  ``immutable=1`` is not used:
        # it bypasses locking, ignores later commits and can serve stale pages.
        # SQLite may create or touch ``-wal``/``-shm`` to read committed WAL
        # data, which is expected; the primary database is not modified.  The
        # path is percent quoted so characters such as ``?`` or ``#`` cannot
        # alter the URI.
        uri = (
            "file:" + quote(str(self.path.absolute()), safe="/") + "?mode=ro"
        )
        connection = sqlite3.connect(
            uri, uri=True, isolation_level=None, check_same_thread=False,
        )
        self._connection = connection
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA query_only = ON")
            self._validate_read_only_schema()
        except BaseException:
            connection.close()
            self._connection = None
            raise
        return self

    def _validate_read_only_schema(self):
        """Validate an existing schema without migrating or repairing it."""
        version = int(self.connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0])
        if version > LIBRARY_SCHEMA_VERSION:
            raise UnsupportedLibrarySchemaError(
                f"library schema {version} is newer than supported "
                f"{LIBRARY_SCHEMA_VERSION}"
            )
        if version != LIBRARY_SCHEMA_VERSION:
            raise LibrarySchemaError(
                f"unsupported library schema {version}; "
                f"expected {LIBRARY_SCHEMA_VERSION}"
            )
        application_id = int(self.connection.execute(
            "PRAGMA application_id"
        ).fetchone()[0])
        if application_id not in (0, LIBRARY_APPLICATION_ID):
            raise LibrarySchemaError(
                "database application id does not match a Stream SR11 library"
            )
        tables = {
            row[0] for row in self.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = sorted(_REQUIRED_LIBRARY_TABLES - tables)
        if missing:
            raise LibrarySchemaError(
                "library schema is incomplete; missing tables: "
                + ", ".join(missing)
            )

    def close(self):
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _migrate(self):
        version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if version > LIBRARY_SCHEMA_VERSION:
            raise UnsupportedLibrarySchemaError(
                f"library schema {version} is newer than supported "
                f"{LIBRARY_SCHEMA_VERSION}"
            )
        if version == 0:
            # executescript() manages its own transaction.  The schema is
            # idempotent so a retry after a failed migration record is safe.
            self.connection.executescript(_SCHEMA_V1)
            with self.transaction():
                self.connection.execute(
                    "INSERT OR IGNORE INTO schema_migrations("
                    "version, applied_at, description) VALUES (?, ?, ?)",
                    (LIBRARY_SCHEMA_VERSION, self.now(),
                     "initial device catalogue and reserved user-state schema"),
                )
                self.connection.execute(
                    f"PRAGMA application_id = {LIBRARY_APPLICATION_ID}"
                )
                self.connection.execute(
                    f"PRAGMA user_version = {LIBRARY_SCHEMA_VERSION}"
                )
        elif version != LIBRARY_SCHEMA_VERSION:
            raise LibrarySchemaError(
                f"no migration path from library schema {version} "
                f"to {LIBRARY_SCHEMA_VERSION}"
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self.connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    @contextmanager
    def _atomic(self) -> Iterator[sqlite3.Connection]:
        if self.connection.in_transaction:
            yield self.connection
        else:
            with self.transaction() as connection:
                yield connection

    def ensure_device(self, profile: DeviceProfile) -> int:
        if not isinstance(profile, DeviceProfile):
            raise ValueError("A DeviceProfile is required")
        now = self.now()
        with self._atomic() as connection:
            connection.execute(
                """
                INSERT INTO devices(
                    profile_key, display_name, host, port, profile,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_key) DO UPDATE SET
                    display_name = COALESCE(excluded.display_name, devices.display_name),
                    host = COALESCE(excluded.host, devices.host),
                    port = COALESCE(excluded.port, devices.port),
                    profile = COALESCE(excluded.profile, devices.profile),
                    updated_at = excluded.updated_at
                """,
                (
                    profile.profile_key, profile.display_name, profile.host,
                    profile.port, profile.profile, now, now,
                ),
            )
            row = connection.execute(
                "SELECT id FROM devices WHERE profile_key = ?",
                (profile.profile_key,),
            ).fetchone()
        return int(row["id"])

    def device_id(self, profile_key: str) -> Optional[int]:
        row = self.connection.execute(
            "SELECT id FROM devices WHERE profile_key = ?", (profile_key,),
        ).fetchone()
        return int(row["id"]) if row is not None else None

    def ensure_storage_generation(
        self, device_id: int, storage: Optional[StorageGeneration],
    ) -> int:
        with self._atomic() as connection:
            if storage is None:
                row = connection.execute(
                    "SELECT id FROM storage_generations WHERE device_id = ? "
                    "ORDER BY ordinal DESC LIMIT 1",
                    (device_id,),
                ).fetchone()
                if row is not None:
                    return int(row["id"])
                storage = StorageGeneration(ordinal=1, label="unknown")
            observed = storage.observed_at or self.now()
            connection.execute(
                """
                INSERT INTO storage_generations(
                    device_id, ordinal, label, evidence, observed_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(device_id, ordinal) DO UPDATE SET
                    label = COALESCE(excluded.label, storage_generations.label),
                    evidence = COALESCE(excluded.evidence, storage_generations.evidence),
                    observed_at = excluded.observed_at
                """,
                (device_id, storage.ordinal, storage.label,
                 storage.evidence, observed),
            )
            row = connection.execute(
                "SELECT id FROM storage_generations WHERE device_id = ? AND ordinal = ?",
                (device_id, storage.ordinal),
            ).fetchone()
        return int(row["id"])

    def current_generation(self, device_id: int):
        return self.connection.execute(
            "SELECT * FROM catalogue_generations "
            "WHERE device_id = ? AND is_current = 1",
            (device_id,),
        ).fetchone()

    def generation(self, generation_id: int):
        return self.connection.execute(
            "SELECT * FROM catalogue_generations WHERE id = ?",
            (generation_id,),
        ).fetchone()

    def recover_interrupted_imports(self) -> int:
        with self._atomic() as connection:
            cursor = connection.execute(
                """
                UPDATE import_sessions
                SET state = 'failed',
                    reason = COALESCE(reason, 'interrupted'),
                    error = COALESCE(error, 'process ended before import completed'),
                    finished_at = COALESCE(finished_at, ?)
                WHERE state = 'running'
                """,
                (self.now(),),
            )
            return cursor.rowcount
