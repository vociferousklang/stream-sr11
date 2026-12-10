"""Local artwork and metadata foundations for Stream SR11.

Artwork is intentionally stored in a separate SQLite database and a
content-addressed file cache.  The released catalogue database and playback
engine are not modified.  Album associations use a conservative identity
fingerprint derived from the device profile, exact album name and available
artist/track metadata.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
from typing import Callable, Iterable, Optional, Tuple


ARTWORK_SCHEMA_VERSION = 2
# Oldest schema a read-only opener accepts.
ARTWORK_READ_COMPATIBLE_VERSION = 2
ARTWORK_APPLICATION_ID = 0x54414152  # "TAAR"
LIBRARY_APPLICATION_ID = 0x54414C42  # "TALB"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_DIMENSION = 20000
DEFAULT_MAX_PIXELS = 100_000_000
DEFAULT_THUMBNAIL_SIZE = 512


class ArtworkError(RuntimeError):
    """Base error for local artwork operations."""


class ArtworkDependencyError(ArtworkError):
    """A required artwork dependency is unavailable."""


class ArtworkValidationError(ArtworkError):
    """The supplied image is unsupported, malformed or too large."""


class ArtworkStoreMissingError(ArtworkError):
    """The artwork database does not exist."""


class ArtworkNotFoundError(ArtworkError):
    """No artwork is associated with the requested album."""


class ArtworkCorruptError(ArtworkError):
    """The cached artwork or thumbnail is missing or corrupt."""


class ArtworkMigrationRequiredError(ArtworkError):
    """The artwork database needs a write operation to migrate its schema."""


@dataclass(frozen=True)
class ImageInfo:
    media_type: str
    extension: str
    width: int
    height: int


@dataclass(frozen=True)
class ArtworkAsset:
    album_key: str
    asset_id: int
    sha256: str
    media_type: str
    width: int
    height: int
    byte_size: int
    stored_path: Path
    thumbnail_path: Optional[Path]
    thumbnail_sha256: Optional[str]
    thumbnail_media_type: Optional[str]
    thumbnail_width: Optional[int]
    thumbnail_height: Optional[int]
    source: Optional[str]
    original_name: Optional[str]
    provenance: Optional[str]
    imported_at: str
    user_selected: bool
    selected_at: str


@dataclass(frozen=True)
class ArtworkImportResult:
    asset: ArtworkAsset
    thumbnail_generated: bool
    replaced_existing: bool
    thumbnail_error: Optional[str] = None
    preserved_existing: bool = False


@dataclass(frozen=True)
class AlbumEnrichment:
    album_key: str
    device_profile_key: str
    album_name_exact: str
    release_year: Optional[int] = None
    edition: Optional[str] = None
    label: Optional[str] = None
    musicbrainz_release_id: Optional[str] = None
    musicbrainz_release_group_id: Optional[str] = None
    artist_display: Optional[str] = None
    artwork_provenance: Optional[str] = None
    source: Optional[str] = None
    confidence: Optional[float] = None
    updated_at: Optional[str] = None
    note: Optional[str] = None


@dataclass(frozen=True)
class ArtistEnrichment:
    artist_key: str
    device_profile_key: str
    artist_name_exact: str
    musicbrainz_artist_id: Optional[str] = None
    sort_name: Optional[str] = None
    biography: Optional[str] = None
    source: Optional[str] = None
    confidence: Optional[float] = None
    updated_at: Optional[str] = None
    note: Optional[str] = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS artwork_schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artwork_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    media_type TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    byte_size INTEGER NOT NULL,
    stored_name TEXT NOT NULL,
    thumbnail_name TEXT,
    thumbnail_sha256 TEXT,
    thumbnail_media_type TEXT,
    thumbnail_width INTEGER,
    thumbnail_height INTEGER,
    source TEXT,
    original_name TEXT,
    provenance TEXT,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS album_artwork (
    album_key TEXT PRIMARY KEY,
    device_profile_key TEXT NOT NULL,
    album_name_exact TEXT NOT NULL,
    asset_id INTEGER NOT NULL REFERENCES artwork_assets(id),
    provenance TEXT,
    user_selected INTEGER NOT NULL DEFAULT 1 CHECK(user_selected IN (0,1)),
    selected_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS album_enrichment (
    album_key TEXT PRIMARY KEY,
    device_profile_key TEXT NOT NULL,
    album_name_exact TEXT NOT NULL,
    release_year INTEGER,
    edition TEXT,
    label TEXT,
    musicbrainz_release_id TEXT,
    musicbrainz_release_group_id TEXT,
    artist_display TEXT,
    artwork_provenance TEXT,
    source TEXT,
    confidence REAL,
    updated_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS album_lookup_state (
    album_key TEXT PRIMARY KEY,
    device_profile_key TEXT NOT NULL,
    album_name_exact TEXT NOT NULL,
    skip_lookup INTEGER NOT NULL DEFAULT 0 CHECK(skip_lookup IN (0,1)),
    last_outcome TEXT,
    last_attempt_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS album_rejected_releases (
    album_key TEXT NOT NULL,
    musicbrainz_id TEXT NOT NULL,
    rejected_at TEXT NOT NULL,
    PRIMARY KEY (album_key, musicbrainz_id)
);

CREATE TABLE IF NOT EXISTS artist_enrichment (
    artist_key TEXT PRIMARY KEY,
    device_profile_key TEXT NOT NULL,
    artist_name_exact TEXT NOT NULL,
    musicbrainz_artist_id TEXT,
    sort_name TEXT,
    biography TEXT,
    source TEXT,
    confidence REAL,
    updated_at TEXT NOT NULL,
    note TEXT
);
"""


_LOOKUP_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS album_lookup_state (
    album_key TEXT PRIMARY KEY,
    device_profile_key TEXT NOT NULL,
    album_name_exact TEXT NOT NULL,
    skip_lookup INTEGER NOT NULL DEFAULT 0 CHECK(skip_lookup IN (0,1)),
    last_outcome TEXT,
    last_attempt_at TEXT,
    updated_at TEXT NOT NULL
)"""

_REJECTED_RELEASES_SCHEMA = """
CREATE TABLE IF NOT EXISTS album_rejected_releases (
    album_key TEXT NOT NULL,
    musicbrainz_id TEXT NOT NULL,
    rejected_at TEXT NOT NULL,
    PRIMARY KEY (album_key, musicbrainz_id)
)"""


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _require_nonempty(value: str, name: str):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a nonempty string")


def _same_path(left, right) -> bool:
    try:
        left_path = Path(left).expanduser().resolve()
        right_path = Path(right).expanduser().resolve()
    except OSError:
        return False
    if left_path == right_path:
        return True
    try:
        return os.path.samefile(left_path, right_path)
    except OSError:
        return False


def _within(path, directory) -> bool:
    try:
        path = Path(path).expanduser().resolve()
        directory = Path(directory).expanduser().resolve()
    except OSError:
        return False
    return path == directory or directory in path.parents


def database_aliases(path) -> Tuple[Path, ...]:
    """Return the supplied database path and its resolved target, if different.

    Symlink aliases are common in user setups.  Sidecars derived only from the
    supplied name would miss the real database's ``-wal``/``-shm``/``-journal``
    files, so both names are protected.
    """
    base = Path(path).expanduser()
    aliases = [base]
    try:
        absolute = Path(os.path.abspath(str(base)))
        resolved = base.resolve(strict=False)
    except OSError:
        return tuple(aliases)
    if resolved != absolute and resolved != base:
        aliases.append(resolved)
    return tuple(aliases)


def sqlite_sidecar_paths(path) -> Tuple[Path, ...]:
    """Return a SQLite database path and its common sidecar files.

    SQLite may create ``-wal``, ``-shm`` and ``-journal`` files next to a
    database.  They are part of the live database state and must be protected
    just like the database file itself.  Paths are returned for both the
    supplied name and its resolved target so symlink aliases cannot bypass the
    protection.
    """
    paths = []
    for alias in database_aliases(path):
        paths.extend((
            alias,
            Path(str(alias) + "-wal"),
            Path(str(alias) + "-shm"),
            Path(str(alias) + "-journal"),
        ))
    seen = set()
    result = []
    for candidate in paths:
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            result.append(candidate)
    return tuple(result)


def is_hardlinked_database(path) -> bool:
    """Return True when a database path has more than one hard link.

    Hard-link aliases cannot be resolved to their other names portably, so
    writable artwork operations refuse them conservatively.
    """
    try:
        return Path(path).expanduser().stat().st_nlink > 1
    except OSError:
        return False


def album_key(device_profile_key: str, album_name_exact: str) -> str:
    """Legacy name-only key; prefer ``album_identity_key`` for new artwork."""
    _require_nonempty(device_profile_key, "device_profile_key")
    _require_nonempty(album_name_exact, "album_name_exact")
    payload = f"{device_profile_key}\x1f{album_name_exact}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def album_identity_key(device_profile_key: str, album_name_exact: str,
                       album_artists: Iterable[str] = (),
                       track_artists: Iterable[str] = (),
                       track_count: int = 0) -> str:
    """Conservative identity fingerprint from available catalogue evidence."""
    _require_nonempty(device_profile_key, "device_profile_key")
    _require_nonempty(album_name_exact, "album_name_exact")
    if type(track_count) is not int or track_count < 0:
        raise ValueError("track_count must be a non-negative integer")
    payload = {
        "version": 1,
        "profile": device_profile_key,
        "album": album_name_exact,
        "album_artists": sorted({
            value for value in album_artists if isinstance(value, str) and value
        }),
        "track_artists": sorted({
            value for value in track_artists if isinstance(value, str) and value
        }),
        "track_count": track_count,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def artist_key(device_profile_key: str, artist_name_exact: str) -> str:
    _require_nonempty(device_profile_key, "device_profile_key")
    _require_nonempty(artist_name_exact, "artist_name_exact")
    payload = f"{device_profile_key}\x1f{artist_name_exact}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# Only these decoders ever see cover data. Anything else is refused before
# decoding, so flaws in Pillow's rarely used formats cannot be reached.
ALLOWED_FORMATS = ("JPEG", "PNG")


def _pillow_modules():
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as exc:
        raise ArtworkDependencyError(
            "Pillow is required for artwork import, validation and thumbnail "
            "generation; install requirements-artwork.txt"
        ) from exc
    return Image, UnidentifiedImageError


def inspect_image(data: bytes, *, max_dimension: int = DEFAULT_MAX_DIMENSION,
                  max_pixels: int = DEFAULT_MAX_PIXELS) -> ImageInfo:
    """Fully validate/decode a JPEG or PNG using Pillow."""
    if not isinstance(data, (bytes, bytearray)):
        raise ArtworkValidationError("image data must be bytes")
    if not data:
        raise ArtworkValidationError("empty image")
    Image, UnidentifiedImageError = _pillow_modules()
    try:
        with Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS) as probe:
            width, height = probe.size
            image_format = probe.format
            if not 0 < width <= max_dimension or not 0 < height <= max_dimension:
                raise ArtworkValidationError("image dimensions out of range")
            if width * height > max_pixels:
                raise ArtworkValidationError("image exceeds the total-pixel limit")
            probe.verify()
        with Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS) as decoded:
            decoded.load()
            if decoded.size != (width, height):
                raise ArtworkValidationError("image dimensions changed while decoding")
            image_format = decoded.format or image_format
    except ArtworkValidationError:
        raise
    except UnidentifiedImageError as exc:
        raise ArtworkValidationError(
            "only PNG and JPEG images are supported"
        ) from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise ArtworkValidationError(f"invalid image: {exc}") from exc
    except Exception as exc:
        raise ArtworkValidationError(f"invalid image: {exc}") from exc
    if image_format == "PNG":
        return ImageInfo("image/png", ".png", width, height)
    if image_format == "JPEG":
        return ImageInfo("image/jpeg", ".jpg", width, height)
    raise ArtworkValidationError("only PNG and JPEG images are supported")


def default_thumbnail_factory(data: bytes, media_type: str,
                              max_size: int) -> Optional[Tuple[bytes, str]]:
    """Generate a bounded thumbnail using Pillow."""
    Image, _ = _pillow_modules()
    with Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS) as image:
        image.load()
        resample = getattr(Image, "Resampling", Image).LANCZOS
        image.thumbnail((max_size, max_size), resample=resample)
        width, height = image.size
        if width > max_size or height > max_size:
            raise ArtworkValidationError("thumbnail dimensions exceed the limit")
        output = io.BytesIO()
        if media_type == "image/jpeg":
            image = image.convert("RGB")
            image.save(output, format="JPEG", quality=85)
            return output.getvalue(), "image/jpeg"
        image.save(output, format="PNG")
        return output.getvalue(), "image/png"


class ArtworkStore:
    """Separate SQLite metadata store plus content-addressed artwork files."""

    def __init__(self, path, artwork_dir, *, clock: Callable[[], datetime] = _default_clock,
                 thumbnail_factory: Optional[Callable] = None,
                 max_bytes: int = DEFAULT_MAX_BYTES,
                 max_dimension: int = DEFAULT_MAX_DIMENSION,
                 max_pixels: int = DEFAULT_MAX_PIXELS,
                 thumbnail_max_size: int = DEFAULT_THUMBNAIL_SIZE,
                 protected_paths: Iterable = ()):
        if not isinstance(path, (str, os.PathLike)):
            raise ValueError("An artwork database path is required")
        if not isinstance(artwork_dir, (str, os.PathLike)):
            raise ValueError("An artwork directory is required")
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        if type(max_dimension) is not int or max_dimension <= 0:
            raise ValueError("max_dimension must be a positive integer")
        if type(max_pixels) is not int or max_pixels <= 0:
            raise ValueError("max_pixels must be a positive integer")
        if type(thumbnail_max_size) is not int or thumbnail_max_size <= 0:
            raise ValueError("thumbnail_max_size must be a positive integer")
        self.path = Path(path)
        self.artwork_dir = Path(artwork_dir)
        self._clock = clock
        self._thumbnail_factory = thumbnail_factory or default_thumbnail_factory
        self.max_bytes = max_bytes
        self.max_dimension = max_dimension
        self.max_pixels = max_pixels
        self.thumbnail_max_size = thumbnail_max_size
        protected = []
        for value in protected_paths:
            protected.extend(sqlite_sidecar_paths(value))
        self._protected_paths = tuple(protected)
        self._own_paths = sqlite_sidecar_paths(self.path)
        self._connection: Optional[sqlite3.Connection] = None
        self._read_only = False
        self._read_only_temp_dir: Optional[Path] = None
        self._lock = threading.RLock()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise ArtworkError("ArtworkStore is not open")
        return self._connection

    @property
    def schema_version(self) -> int:
        return int(self.connection.execute("PRAGMA user_version").fetchone()[0])

    def now(self) -> str:
        return _iso(self._clock())

    def _is_protected_by_caller(self, path) -> bool:
        return any(_same_path(path, protected) for protected in self._protected_paths)

    def _is_forbidden(self, path) -> bool:
        if any(_same_path(path, own) for own in self._own_paths):
            return True
        return self._is_protected_by_caller(path)

    def is_export_protected(self, path) -> bool:
        if self._is_forbidden(path) or _within(path, self.artwork_dir):
            return True
        return any(_same_path(path, asset) for asset in self.asset_paths())

    def asset_paths(self):
        if self._connection is None:
            return ()
        rows = self.connection.execute(
            "SELECT stored_name, thumbnail_name FROM artwork_assets"
        ).fetchall()
        paths = []
        for row in rows:
            paths.append(self.artwork_dir / row["stored_name"])
            if row["thumbnail_name"]:
                paths.append(self.artwork_dir / row["thumbnail_name"])
        return tuple(paths)

    def _validate_existing_database(self):
        if not self.path.exists() or self.path.stat().st_size == 0:
            return
        connection = None
        try:
            connection = sqlite3.connect(
                f"file:{self.path}?mode=ro", uri=True,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            application_id = int(
                connection.execute("PRAGMA application_id").fetchone()[0]
            )
            user_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            tables = connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'"
            ).fetchone()[0]
        except sqlite3.Error as exc:
            raise ArtworkError(
                "existing artwork path is not a usable SQLite database"
            ) from exc
        finally:
            if connection is not None:
                connection.close()
        if application_id == ARTWORK_APPLICATION_ID:
            return
        if application_id == LIBRARY_APPLICATION_ID:
            raise ArtworkError(
                "refusing to use the Stream SR11 catalogue database as the "
                "artwork database"
            )
        if application_id != 0:
            raise ArtworkError(
                "refusing an unrelated SQLite database as the artwork database"
            )
        if user_version == 0 and tables == 0:
            return
        raise ArtworkError(
            "existing database has no Stream SR11 artwork application id"
        )

    def open(self, *, create: bool = True, read_only: bool = False):
        with self._lock:
            if self._connection is not None:
                return self
            if self._is_protected_by_caller(self.path):
                raise ArtworkError("artwork database path is protected")
            if any(_same_path(self.artwork_dir, own) for own in self._own_paths):
                raise ArtworkError(
                    "artwork cache path conflicts with the artwork database "
                    "or its sidecar files"
                )
            if self.artwork_dir.exists() and not self.artwork_dir.is_dir():
                raise ArtworkError("artwork cache path is not a directory")
            if read_only:
                return self._open_read_only()
            if not self.path.exists() and not create:
                raise ArtworkStoreMissingError(f"artwork database not found: {self.path}")
            if (str(self.path) != ":memory:" and self.path.exists()
                    and is_hardlinked_database(self.path)):
                raise ArtworkError(
                    "refusing a hardlinked artwork database path; use the "
                    "canonical path"
                )
            self._validate_existing_database()
            if str(self.path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.artwork_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(self.artwork_dir, 0o700)
                except OSError:
                    pass
            connection = sqlite3.connect(
                str(self.path), isolation_level=None, check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            self._connection = connection
            self._read_only = False
            try:
                self._migrate()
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

    def open_read_only(self):
        """Open an existing artwork database without any write or migration."""
        return self.open(create=False, read_only=True)

    def _open_read_only(self):
        if str(self.path) == ":memory:" or not self.path.exists():
            raise ArtworkStoreMissingError(
                f"artwork database not found: {self.path}"
            )
        if self.path.stat().st_size == 0:
            raise ArtworkError("existing artwork database is empty")

        source_path = self.path
        try:
            resolved = self.path.resolve(strict=False)
        except OSError:
            resolved = self.path
        if resolved.exists():
            source_path = resolved
        immutable = True
        temp_dir = None
        sidecars = {
            suffix: Path(str(source_path) + suffix)
            for suffix in ("-wal", "-shm", "-journal")
        }
        pending = any(
            sidecars[suffix].exists()
            and sidecars[suffix].stat().st_size > 0
            for suffix in ("-wal", "-journal")
        )
        if pending:
            # A non-empty WAL or journal contains committed data.  Read a
            # temporary snapshot so the original database and sidecars are
            # never touched by a dry run.
            temp_dir = Path(tempfile.mkdtemp(prefix="streamsr11-artwork-ro-"))
            try:
                target = temp_dir / source_path.name
                shutil.copy2(source_path, target)
                for suffix, source in sidecars.items():
                    if source.exists():
                        shutil.copy2(source, Path(str(target) + suffix))
            except BaseException:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
            source_path = target
            immutable = False

        uri = source_path.as_uri() + "?mode=ro"
        if immutable:
            uri += "&immutable=1"
        connection = None
        try:
            connection = sqlite3.connect(
                uri, uri=True, isolation_level=None, check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            application_id = int(
                connection.execute("PRAGMA application_id").fetchone()[0]
            )
            if application_id == LIBRARY_APPLICATION_ID:
                raise ArtworkError(
                    "refusing to use the Stream SR11 catalogue database as the "
                    "artwork database"
                )
            if application_id != ARTWORK_APPLICATION_ID:
                raise ArtworkError(
                    "existing database has no Stream SR11 artwork application id"
                )
            version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            if version > ARTWORK_SCHEMA_VERSION:
                raise ArtworkError(
                    f"artwork schema {version} is newer than supported "
                    f"{ARTWORK_SCHEMA_VERSION}"
                )
            if version < ARTWORK_READ_COMPATIBLE_VERSION:
                raise ArtworkMigrationRequiredError(
                    f"artwork database schema {version} requires migration to "
                    f"{ARTWORK_SCHEMA_VERSION}; run an authorised write "
                    "operation before reading artwork"
                )
        except BaseException:
            if connection is not None:
                connection.close()
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        self._connection = connection
        self._read_only = True
        self._read_only_temp_dir = temp_dir
        return self

    def close(self):
        with self._lock:
            if self._connection is not None:
                if not self._read_only:
                    try:
                        self._connection.execute(
                            "PRAGMA wal_checkpoint(TRUNCATE)"
                        )
                    except sqlite3.Error:
                        pass
                self._connection.close()
                self._connection = None
            self._read_only = False
            if self._read_only_temp_dir is not None:
                shutil.rmtree(self._read_only_temp_dir, ignore_errors=True)
                self._read_only_temp_dir = None

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _migrate(self):
        version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if version > ARTWORK_SCHEMA_VERSION:
            raise ArtworkError(
                f"artwork schema {version} is newer than supported "
                f"{ARTWORK_SCHEMA_VERSION}"
            )
        if version == 0:
            self.connection.executescript(_SCHEMA)
            with self.transaction() as connection:
                connection.execute(
                    "INSERT OR IGNORE INTO artwork_schema_migrations("
                    "version, applied_at, description) VALUES (?, ?, ?)",
                    (ARTWORK_SCHEMA_VERSION, self.now(),
                     "local artwork cache, thumbnail hashes and enrichment metadata"),
                )
                connection.execute(
                    f"PRAGMA application_id = {ARTWORK_APPLICATION_ID}"
                )
                connection.execute(
                    f"PRAGMA user_version = {ARTWORK_SCHEMA_VERSION}"
                )
        else:
            if version == 1:
                with self.transaction() as connection:
                    connection.execute(
                        "ALTER TABLE artwork_assets ADD COLUMN thumbnail_sha256 TEXT"
                    )
                    connection.execute(
                        "INSERT OR IGNORE INTO artwork_schema_migrations("
                        "version, applied_at, description) VALUES (?, ?, ?)",
                        (2, self.now(), "add thumbnail content hashes"),
                    )
                    connection.execute("PRAGMA user_version = 2")
                version = 2
            if version != ARTWORK_SCHEMA_VERSION:
                raise ArtworkError(
                    f"no migration path from artwork schema {version}"
                )
        # The lookup-state tables are additive and optional: they are
        # created without changing user_version, so builds that predate them
        # keep opening the same database (they simply ignore the tables).
        with self.transaction() as connection:
            connection.execute(_LOOKUP_STATE_SCHEMA)
            connection.execute(_REJECTED_RELEASES_SCHEMA)

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._read_only:
                raise ArtworkError("artwork store is open read-only")
            connection = self.connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    def import_album_artwork(self, *, device_profile_key: str,
                             album_name_exact: str, image_path,
                             album_identity: Optional[str] = None,
                             source: str = "user",
                             provenance: str = "user-selected",
                             original_name: Optional[str] = None,
                             note: Optional[str] = None,
                             user_selected: bool = True) -> ArtworkImportResult:
        image_path = Path(image_path).expanduser()
        try:
            stat = image_path.stat()
        except OSError as exc:
            raise ArtworkValidationError(f"cannot read image: {exc}") from exc
        if not image_path.is_file():
            raise ArtworkValidationError("image path is not a regular file")
        if stat.st_size > self.max_bytes:
            raise ArtworkValidationError("image exceeds the size limit")
        try:
            data = image_path.read_bytes()
        except OSError as exc:
            raise ArtworkValidationError(f"cannot read image: {exc}") from exc
        return self.import_album_artwork_bytes(
            device_profile_key=device_profile_key,
            album_name_exact=album_name_exact,
            data=data,
            album_identity=album_identity,
            source=source,
            provenance=provenance,
            original_name=original_name or image_path.name,
            note=note,
            user_selected=user_selected,
        )

    def import_album_artwork_bytes(self, *, device_profile_key: str,
                                   album_name_exact: str, data,
                                   album_identity: Optional[str] = None,
                                   source: str = "user",
                                   provenance: str = "user-selected",
                                   original_name: str = "embedded-artwork",
                                   note: Optional[str] = None,
                                   user_selected: bool = True) -> ArtworkImportResult:
        """Import artwork from bytes, preserving the original data unchanged."""
        if self._read_only:
            raise ArtworkError("artwork store is open read-only")
        _require_nonempty(device_profile_key, "device_profile_key")
        _require_nonempty(album_name_exact, "album_name_exact")
        if album_identity is not None:
            _require_nonempty(album_identity, "album_identity")
        if not isinstance(source, str) or not source:
            raise ValueError("source must be a nonempty string")
        if not isinstance(provenance, str) or not provenance:
            raise ValueError("provenance must be a nonempty string")
        if not isinstance(original_name, str) or not original_name:
            raise ValueError("original_name must be a nonempty string")
        if type(user_selected) is not bool:
            raise ValueError("user_selected must be a boolean")
        if not isinstance(data, (bytes, bytearray)):
            raise ArtworkValidationError("image data must be bytes")
        data = bytes(data)
        if not data:
            raise ArtworkValidationError("empty image")
        if len(data) > self.max_bytes:
            raise ArtworkValidationError("image exceeds the size limit")
        return self._import_album_artwork_data(
            data,
            device_profile_key=device_profile_key,
            album_name_exact=album_name_exact,
            album_identity=album_identity,
            source=source,
            provenance=provenance,
            original_name=original_name,
            note=note,
            user_selected=user_selected,
        )

    def _import_album_artwork_data(self, data: bytes, *, device_profile_key: str,
                                   album_name_exact: str,
                                   album_identity: Optional[str],
                                   source: str, provenance: str,
                                   original_name: str,
                                   note: Optional[str],
                                   user_selected: bool = True) -> ArtworkImportResult:
        info = inspect_image(
            data, max_dimension=self.max_dimension, max_pixels=self.max_pixels,
        )
        digest = hashlib.sha256(data).hexdigest()
        key = album_identity or album_key(device_profile_key, album_name_exact)
        stored_name = f"{digest}{info.extension}"
        stored_path = self.artwork_dir / stored_name
        self._ensure_file(stored_path, data)

        thumbnail_data = None
        thumbnail_info = None
        thumbnail_error = None
        try:
            generated = self._thumbnail_factory(
                data, info.media_type, self.thumbnail_max_size,
            )
            if generated is not None:
                thumbnail_data, thumbnail_media_type = generated
                thumbnail_info = inspect_image(
                    thumbnail_data,
                    max_dimension=self.thumbnail_max_size,
                    max_pixels=self.thumbnail_max_size * self.thumbnail_max_size,
                )
                if thumbnail_info.media_type != thumbnail_media_type:
                    raise ArtworkValidationError("thumbnail media type mismatch")
        except Exception as exc:
            thumbnail_data = None
            thumbnail_info = None
            thumbnail_error = f"{type(exc).__name__}: {exc}"

        thumbnail_name = None
        thumbnail_digest = None
        if thumbnail_data is not None and thumbnail_info is not None:
            thumbnail_digest = hashlib.sha256(thumbnail_data).hexdigest()
            thumbnail_name = f"{digest}.thumb{thumbnail_info.extension}"
            self._ensure_file(self.artwork_dir / thumbnail_name, thumbnail_data)

        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT id FROM artwork_assets WHERE sha256 = ?", (digest,),
            ).fetchone()
            if existing is None:
                cursor = connection.execute(
                    """
                    INSERT INTO artwork_assets(
                        sha256, media_type, width, height, byte_size,
                        stored_name, thumbnail_name, thumbnail_sha256,
                        thumbnail_media_type, thumbnail_width,
                        thumbnail_height, source, original_name, provenance,
                        imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        digest, info.media_type, info.width, info.height,
                        len(data), stored_name, thumbnail_name,
                        thumbnail_digest,
                        thumbnail_info.media_type if thumbnail_info else None,
                        thumbnail_info.width if thumbnail_info else None,
                        thumbnail_info.height if thumbnail_info else None,
                        source, original_name, provenance,
                        self.now(),
                    ),
                )
                asset_id = int(cursor.lastrowid)
            else:
                asset_id = int(existing["id"])
                if thumbnail_name is not None:
                    connection.execute(
                        "UPDATE artwork_assets SET thumbnail_name = ?, "
                        "thumbnail_sha256 = ?, thumbnail_media_type = ?, "
                        "thumbnail_width = ?, thumbnail_height = ? "
                        "WHERE id = ?",
                        (
                            thumbnail_name, thumbnail_digest,
                            thumbnail_info.media_type,
                            thumbnail_info.width, thumbnail_info.height,
                            asset_id,
                        ),
                    )
            previous = connection.execute(
                "SELECT asset_id, user_selected FROM album_artwork "
                "WHERE album_key = ?",
                (key,),
            ).fetchone()
            preserved = bool(
                previous is not None
                and int(previous["user_selected"]) == 1
                and not user_selected
            )
            if not preserved:
                connection.execute(
                    """
                    INSERT INTO album_artwork(
                        album_key, device_profile_key, album_name_exact,
                        asset_id, provenance, user_selected, selected_at, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(album_key) DO UPDATE SET
                        device_profile_key = excluded.device_profile_key,
                        album_name_exact = excluded.album_name_exact,
                        asset_id = excluded.asset_id,
                        provenance = excluded.provenance,
                        user_selected = excluded.user_selected,
                        selected_at = excluded.selected_at,
                        note = excluded.note
                    """,
                    (
                        key, device_profile_key, album_name_exact, asset_id,
                        provenance, 1 if user_selected else 0, self.now(), note,
                    ),
                )
        asset = self._asset_for_key(key)
        if asset is None:
            raise ArtworkError("artwork association was not stored")
        return ArtworkImportResult(
            asset=asset,
            thumbnail_generated=thumbnail_name is not None,
            replaced_existing=previous is not None and not preserved,
            thumbnail_error=thumbnail_error,
            preserved_existing=preserved,
        )

    def get_album_artwork(self, *, device_profile_key: str,
                          album_name_exact: str,
                          album_identity: Optional[str] = None) -> Optional[ArtworkAsset]:
        _require_nonempty(device_profile_key, "device_profile_key")
        _require_nonempty(album_name_exact, "album_name_exact")
        key = album_identity or album_key(device_profile_key, album_name_exact)
        return self._asset_for_key(key)

    def _asset_for_key(self, key: str) -> Optional[ArtworkAsset]:
        row = self.connection.execute(
            """
            SELECT aa.album_key, aa.asset_id, aa.provenance AS association_provenance,
                   aa.user_selected, aa.selected_at,
                   a.sha256, a.media_type, a.width, a.height, a.byte_size,
                   a.stored_name, a.thumbnail_name, a.thumbnail_sha256,
                   a.thumbnail_media_type, a.thumbnail_width,
                   a.thumbnail_height, a.source, a.original_name,
                   a.provenance, a.imported_at
            FROM album_artwork aa
            JOIN artwork_assets a ON a.id = aa.asset_id
            WHERE aa.album_key = ?
            """,
            (key,),
        ).fetchone()
        if row is None:
            return None
        return ArtworkAsset(
            album_key=row["album_key"],
            asset_id=int(row["asset_id"]),
            sha256=row["sha256"],
            media_type=row["media_type"],
            width=int(row["width"]),
            height=int(row["height"]),
            byte_size=int(row["byte_size"]),
            stored_path=self.artwork_dir / row["stored_name"],
            thumbnail_path=(
                self.artwork_dir / row["thumbnail_name"]
                if row["thumbnail_name"] else None
            ),
            thumbnail_sha256=row["thumbnail_sha256"],
            thumbnail_media_type=row["thumbnail_media_type"],
            thumbnail_width=row["thumbnail_width"],
            thumbnail_height=row["thumbnail_height"],
            source=row["source"],
            original_name=row["original_name"],
            provenance=row["provenance"],
            imported_at=row["imported_at"],
            user_selected=bool(row["user_selected"]),
            selected_at=row["selected_at"],
        )

    def read_asset_bytes(self, asset: ArtworkAsset, *, thumbnail: bool = False) -> bytes:
        path = asset.thumbnail_path if thumbnail else asset.stored_path
        if path is None:
            raise ArtworkNotFoundError("no thumbnail is available")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ArtworkCorruptError(f"cached artwork is unavailable: {exc}") from exc
        expected = asset.thumbnail_sha256 if thumbnail else asset.sha256
        if expected is None:
            raise ArtworkCorruptError(
                "cached thumbnail checksum is unavailable; reimport the artwork"
            )
        if hashlib.sha256(data).hexdigest() != expected:
            raise ArtworkCorruptError("cached artwork checksum mismatch")
        return data

    def list_album_artwork(self):
        rows = self.connection.execute(
            "SELECT album_key, device_profile_key, album_name_exact, asset_id, "
            "provenance, user_selected, selected_at FROM album_artwork "
            "ORDER BY album_name_exact, album_key"
        ).fetchall()
        return tuple(dict(row) for row in rows)

    def remove_album_artwork(self, *, device_profile_key: str,
                             album_name_exact: str,
                             album_identity: Optional[str] = None) -> bool:
        key = album_identity or album_key(device_profile_key, album_name_exact)
        with self.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM album_artwork WHERE album_key = ?", (key,),
            )
            return cursor.rowcount > 0

    # --- album lookup state (schema v3) ---------------------------------

    def _has_lookup_tables(self) -> bool:
        rows = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
            "('album_lookup_state', 'album_rejected_releases')"
        ).fetchall()
        return len(rows) == 2

    def get_album_lookup_state(self, key: str) -> Optional[dict]:
        """Skip flag and last online lookup outcome for one album, if any."""
        _require_nonempty(key, "album_key")
        if not self._has_lookup_tables():
            return None
        row = self.connection.execute(
            "SELECT album_key, device_profile_key, album_name_exact, "
            "skip_lookup, last_outcome, last_attempt_at, updated_at "
            "FROM album_lookup_state WHERE album_key = ?", (key,),
        ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["skip_lookup"] = bool(value["skip_lookup"])
        return value

    def _upsert_lookup_state(self, connection, *, key: str,
                             device_profile_key: str, album_name_exact: str):
        connection.execute(
            "INSERT OR IGNORE INTO album_lookup_state(album_key, "
            "device_profile_key, album_name_exact, skip_lookup, updated_at) "
            "VALUES (?, ?, ?, 0, ?)",
            (key, device_profile_key, album_name_exact, self.now()),
        )

    def set_album_skip_lookup(self, *, key: str, device_profile_key: str,
                              album_name_exact: str, skip: bool) -> None:
        """Mark an album so online lookups (bulk or single) leave it alone."""
        _require_nonempty(key, "album_key")
        _require_nonempty(device_profile_key, "device_profile_key")
        _require_nonempty(album_name_exact, "album_name_exact")
        with self.transaction() as connection:
            self._upsert_lookup_state(
                connection, key=key, device_profile_key=device_profile_key,
                album_name_exact=album_name_exact,
            )
            connection.execute(
                "UPDATE album_lookup_state SET skip_lookup = ?, updated_at = ? "
                "WHERE album_key = ?",
                (1 if skip else 0, self.now(), key),
            )

    def record_album_lookup_outcome(self, *, key: str, device_profile_key: str,
                                    album_name_exact: str, outcome: str,
                                    attempted_at: Optional[str] = None) -> None:
        _require_nonempty(key, "album_key")
        _require_nonempty(outcome, "outcome")
        when = attempted_at or self.now()
        with self.transaction() as connection:
            self._upsert_lookup_state(
                connection, key=key, device_profile_key=device_profile_key,
                album_name_exact=album_name_exact,
            )
            connection.execute(
                "UPDATE album_lookup_state SET last_outcome = ?, "
                "last_attempt_at = ?, updated_at = ? WHERE album_key = ?",
                (outcome, when, self.now(), key),
            )

    def reject_album_releases(self, *, key: str,
                              musicbrainz_ids: Iterable[str]) -> int:
        """Remember MusicBrainz releases/groups that are wrong for an album."""
        _require_nonempty(key, "album_key")
        ids = sorted({value for value in musicbrainz_ids
                      if isinstance(value, str) and value})
        if not ids:
            raise ValueError("at least one MusicBrainz id is required")
        now = self.now()
        with self.transaction() as connection:
            for value in ids:
                connection.execute(
                    "INSERT OR IGNORE INTO album_rejected_releases("
                    "album_key, musicbrainz_id, rejected_at) VALUES (?, ?, ?)",
                    (key, value, now),
                )
        return len(ids)

    def rejected_album_releases(self, key: str) -> frozenset:
        _require_nonempty(key, "album_key")
        if not self._has_lookup_tables():
            return frozenset()
        rows = self.connection.execute(
            "SELECT musicbrainz_id FROM album_rejected_releases "
            "WHERE album_key = ?", (key,),
        ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def remove_album_enrichment(self, key: str) -> bool:
        _require_nonempty(key, "album_key")
        with self.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM album_enrichment WHERE album_key = ?", (key,),
            )
            return cursor.rowcount > 0

    def clear_album_rejections(self, key: str) -> int:
        _require_nonempty(key, "album_key")
        with self.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM album_rejected_releases WHERE album_key = ?",
                (key,),
            )
            return cursor.rowcount

    def get_album_enrichment(self, key: str) -> Optional[AlbumEnrichment]:
        row = self.connection.execute(
            "SELECT * FROM album_enrichment WHERE album_key = ?", (key,),
        ).fetchone()
        return AlbumEnrichment(**dict(row)) if row is not None else None

    def upsert_album_enrichment(self, enrichment: AlbumEnrichment) -> AlbumEnrichment:
        self._validate_album_enrichment(enrichment)
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO album_enrichment(
                    album_key, device_profile_key, album_name_exact,
                    release_year, edition, label, musicbrainz_release_id,
                    musicbrainz_release_group_id, artist_display,
                    artwork_provenance, source, confidence, updated_at, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(album_key) DO UPDATE SET
                    device_profile_key = excluded.device_profile_key,
                    album_name_exact = excluded.album_name_exact,
                    release_year = excluded.release_year,
                    edition = excluded.edition,
                    label = excluded.label,
                    musicbrainz_release_id = excluded.musicbrainz_release_id,
                    musicbrainz_release_group_id = excluded.musicbrainz_release_group_id,
                    artist_display = excluded.artist_display,
                    artwork_provenance = excluded.artwork_provenance,
                    source = excluded.source,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at,
                    note = excluded.note
                """,
                (
                    enrichment.album_key, enrichment.device_profile_key,
                    enrichment.album_name_exact, enrichment.release_year,
                    enrichment.edition, enrichment.label,
                    enrichment.musicbrainz_release_id,
                    enrichment.musicbrainz_release_group_id,
                    enrichment.artist_display, enrichment.artwork_provenance,
                    enrichment.source, enrichment.confidence,
                    enrichment.updated_at or self.now(), enrichment.note,
                ),
            )
        return self.get_album_enrichment(enrichment.album_key)

    def get_artist_enrichment(self, key: str) -> Optional[ArtistEnrichment]:
        row = self.connection.execute(
            "SELECT * FROM artist_enrichment WHERE artist_key = ?", (key,),
        ).fetchone()
        return ArtistEnrichment(**dict(row)) if row is not None else None

    def upsert_artist_enrichment(self, enrichment: ArtistEnrichment) -> ArtistEnrichment:
        self._validate_artist_enrichment(enrichment)
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO artist_enrichment(
                    artist_key, device_profile_key, artist_name_exact,
                    musicbrainz_artist_id, sort_name, biography, source,
                    confidence, updated_at, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(artist_key) DO UPDATE SET
                    device_profile_key = excluded.device_profile_key,
                    artist_name_exact = excluded.artist_name_exact,
                    musicbrainz_artist_id = excluded.musicbrainz_artist_id,
                    sort_name = excluded.sort_name,
                    biography = excluded.biography,
                    source = excluded.source,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at,
                    note = excluded.note
                """,
                (
                    enrichment.artist_key, enrichment.device_profile_key,
                    enrichment.artist_name_exact,
                    enrichment.musicbrainz_artist_id, enrichment.sort_name,
                    enrichment.biography, enrichment.source,
                    enrichment.confidence, enrichment.updated_at or self.now(),
                    enrichment.note,
                ),
            )
        return self.get_artist_enrichment(enrichment.artist_key)

    @staticmethod
    def _validate_album_enrichment(value: AlbumEnrichment):
        if not isinstance(value, AlbumEnrichment):
            raise ValueError("an AlbumEnrichment is required")
        _require_nonempty(value.album_key, "album_key")
        _require_nonempty(value.device_profile_key, "device_profile_key")
        _require_nonempty(value.album_name_exact, "album_name_exact")
        if value.release_year is not None and (
                type(value.release_year) is not int
                or not 1000 <= value.release_year <= 9999):
            raise ValueError("release_year must be a four-digit year")
        if value.confidence is not None and not 0 <= value.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")

    @staticmethod
    def _validate_artist_enrichment(value: ArtistEnrichment):
        if not isinstance(value, ArtistEnrichment):
            raise ValueError("an ArtistEnrichment is required")
        _require_nonempty(value.artist_key, "artist_key")
        _require_nonempty(value.device_profile_key, "device_profile_key")
        _require_nonempty(value.artist_name_exact, "artist_name_exact")
        if value.confidence is not None and not 0 <= value.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")

    def _ensure_file(self, path: Path, data: bytes):
        if self._read_only:
            raise ArtworkError("artwork store is open read-only")
        if self._is_forbidden(path):
            raise ArtworkError("refusing to overwrite a protected path")
        if path.exists():
            try:
                if hashlib.sha256(path.read_bytes()).hexdigest() == hashlib.sha256(data).hexdigest():
                    return
            except OSError:
                pass
        self._atomic_write(path, data)

    @staticmethod
    def _atomic_write(path: Path, data: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        fd, temp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent),
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
