"""Read-only library models and schema validation for Tonearm for SR11.

These structures are intentionally independent of persistence and playback
selection. They preserve device-reported metadata and identifiers so a future
library engine can reuse them.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional, Tuple

from .protocol import ProtocolError


class BrowseContext(str, Enum):
    ALL_SONGS = "all_songs"
    ARTIST = "artist"
    ARTIST_TRACKS = "artist_tracks"
    ALBUM = "album"
    ALBUM_TRACKS = "album_tracks"
    GENRE = "genre"
    GENRE_TRACKS = "genre_tracks"
    FOLDER = "folder"


@dataclass(frozen=True)
class Track:
    id: int
    title: str
    artist: str
    album: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Artist:
    name: str
    count: int
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Album:
    name: str
    count: int
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Genre:
    name: str
    count: int
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PaginationDiagnostics:
    page_sizes: Tuple[int, ...] = ()
    offsets: Tuple[int, ...] = ()
    duplicate_ids: Tuple[int, ...] = ()
    repeated_page: bool = False
    elapsed_seconds: float = 0.0
    stopped_reason: Optional[str] = None


@dataclass(frozen=True)
class LibraryCompleteness:
    complete: bool
    reason: Optional[str]
    reported_total: Optional[int]
    retrieved_count: int


@dataclass(frozen=True)
class PaginationResult:
    context: BrowseContext
    rows: Tuple[Any, ...]
    reported_total: Optional[int]
    retrieved_count: int
    pages: int
    complete: bool
    reason: Optional[str]
    diagnostics: PaginationDiagnostics

    @property
    def completeness(self) -> LibraryCompleteness:
        return LibraryCompleteness(
            complete=self.complete,
            reason=self.reason,
            reported_total=self.reported_total,
            retrieved_count=self.retrieved_count,
        )

    @property
    def partial(self) -> bool:
        return not self.complete


@dataclass(frozen=True)
class PageResult:
    """One isolated, schema-validated page for a requested position.

    This is deliberately separate from ``PaginationResult`` and is not used by
    the playback-selection path. An isolated page can validate its own total,
    page size, row schema and target row, but it is not proof that the entire
    catalogue is unchanged or that sequential pagination would return the same
    rows.
    """

    context: BrowseContext
    offset: int
    row_index: int
    reported_total: int
    expected_page_size: int
    rows: Tuple[Track, ...]
    target: Track
    page_complete: bool
    isolated: bool = True
    note: str = "Isolated page retrieval; not proof that the full catalogue is unchanged"


def _require_mapping(row: Any, kind: str) -> Mapping[str, Any]:
    if not isinstance(row, dict):
        raise ProtocolError(f"Expected {kind} object")
    return row


def _require_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ProtocolError(f"Expected string {field_name}")
    return value


def _require_int(value: Any, field_name: str) -> int:
    if type(value) is not int:
        raise ProtocolError(f"Expected integer {field_name}")
    return value


def parse_track_row(row: Any, *, album: Optional[str] = None) -> Track:
    data = _require_mapping(row, "track")
    track_id = _require_int(data.get("id"), "track id")
    title = _require_str(data.get("title"), "track title")
    artist = _require_str(data.get("artist"), "track artist")
    response_album = data.get("album", album)
    if response_album is not None and not isinstance(response_album, str):
        raise ProtocolError("Expected string album")
    return Track(
        id=track_id,
        title=title,
        artist=artist,
        album=response_album,
        metadata=dict(data),
    )


def parse_artist_row(row: Any) -> Artist:
    data = _require_mapping(row, "artist")
    return Artist(
        name=_require_str(data.get("name"), "artist name"),
        count=_require_int(data.get("count"), "artist count"),
        metadata=dict(data),
    )


def parse_album_row(row: Any) -> Album:
    data = _require_mapping(row, "album")
    return Album(
        name=_require_str(data.get("name"), "album name"),
        count=_require_int(data.get("count"), "album count"),
        metadata=dict(data),
    )


def parse_genre_row(row: Any) -> Genre:
    data = _require_mapping(row, "genre")
    return Genre(
        name=_require_str(data.get("name"), "genre name"),
        count=_require_int(data.get("count"), "genre count"),
        metadata=dict(data),
    )
