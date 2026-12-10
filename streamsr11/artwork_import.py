"""Bulk local artwork import for the Stream SR11 music library.

Audio tags and embedded pictures are read with Mutagen; folder artwork is
discovered by filename.  Images are validated and stored through the existing
:class:`streamsr11.artwork.ArtworkStore`.  Source audio files, tags, directories
and embedded artwork are never modified.

Mutagen and Pillow are imported lazily so core playback and catalogue modules
remain independent of the artwork dependencies.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import Iterable, Optional, Tuple

from .artwork import (
    DEFAULT_MAX_BYTES,
    ArtworkDependencyError,
    ArtworkError,
    ArtworkValidationError,
    inspect_image,
)
from .library_import import normalize_text
from .library_query import LibraryQuery


AUDIO_EXTENSIONS = (".flac", ".mp3")
UNSUPPORTED_AUDIO_EXTENSIONS = (
    ".m4a", ".aac", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".ape",
    ".wv", ".dsf", ".dff", ".wma", ".alac",
)
FOLDER_ARTWORK_STEMS = ("cover", "folder", "front")
FOLDER_ARTWORK_EXTENSIONS = (".jpg", ".jpeg", ".png")
FRONT_COVER_TYPE = 3


class ArtworkImportError(ArtworkError):
    """A bulk artwork import input or operation failed."""


@dataclass(frozen=True)
class EmbeddedPicture:
    data: bytes
    mime: str
    kind: str
    width: Optional[int]
    height: Optional[int]
    origin: str


@dataclass(frozen=True)
class AudioFileTags:
    path: Path
    album: Optional[str]
    album_artist: Optional[str]
    artist: Optional[str]
    title: Optional[str]
    pictures: Tuple[EmbeddedPicture, ...]


@dataclass(frozen=True)
class AlbumCandidate:
    directory: Path
    album_name: str
    album_artists: Tuple[str, ...]
    track_artists: Tuple[str, ...]
    track_titles: Tuple[str, ...]
    track_count: int
    embedded_pictures: Tuple[EmbeddedPicture, ...]
    folder_files: Tuple[Path, ...]
    source_files: Tuple[Path, ...]
    issues: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ScanResult:
    candidates: Tuple[AlbumCandidate, ...]
    unsupported_files: Tuple[str, ...]
    unreadable_files: Tuple[dict, ...]


@dataclass(frozen=True)
class ArtworkChoice:
    data: bytes
    media_type: str
    width: int
    height: int
    kind: str
    original_name: str
    provenance: str


@dataclass(frozen=True)
class ArtworkSelection:
    choice: Optional[ArtworkChoice]
    embedded_found: bool
    folder_found: bool
    conflict: Optional[str] = None
    invalid: Optional[str] = None


@dataclass(frozen=True)
class MatchResult:
    status: str
    album: Optional[object]
    identity: Optional[object]
    reason: Optional[str]
    evidence: dict


def _mutagen_modules():
    try:
        from mutagen.flac import FLAC
        from mutagen.id3 import ID3, ID3NoHeaderError
    except ImportError as exc:
        raise ArtworkDependencyError(
            "Mutagen is required for bulk artwork import; install "
            "requirements-artwork.txt"
        ) from exc
    return FLAC, ID3, ID3NoHeaderError


def _first_text(values) -> Optional[str]:
    if not values:
        return None
    value = values[0]
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    value = str(value)
    return value or None


def read_audio_tags(path) -> AudioFileTags:
    """Read album/artist/title tags and embedded pictures without writing."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".flac":
        return _read_flac_tags(path)
    if suffix == ".mp3":
        return _read_mp3_tags(path)
    raise ArtworkImportError(f"unsupported audio format: {suffix or path.name}")


def _read_flac_tags(path: Path) -> AudioFileTags:
    FLAC, _, _ = _mutagen_modules()
    try:
        audio = FLAC(path)
    except Exception as exc:
        raise ArtworkImportError(f"cannot read FLAC tags: {exc}") from exc
    pictures = []
    for picture in getattr(audio, "pictures", ()):  # pragma: no branch
        try:
            kind = "front" if int(picture.type) == FRONT_COVER_TYPE else "other"
        except (TypeError, ValueError):
            kind = "other"
        pictures.append(EmbeddedPicture(
            data=bytes(picture.data),
            mime=str(picture.mime or ""),
            kind=kind,
            width=getattr(picture, "width", None),
            height=getattr(picture, "height", None),
            origin=path.name,
        ))
    return AudioFileTags(
        path=path,
        album=_first_text(audio.get("album")),
        album_artist=_first_text(audio.get("albumartist")),
        artist=_first_text(audio.get("artist")),
        title=_first_text(audio.get("title")),
        pictures=tuple(pictures),
    )


def _read_mp3_tags(path: Path) -> AudioFileTags:
    _, ID3, ID3NoHeaderError = _mutagen_modules()
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    except Exception as exc:
        raise ArtworkImportError(f"cannot read MP3 tags: {exc}") from exc

    def text(frame_id: str) -> Optional[str]:
        frame = tags.get(frame_id)
        if frame is None:
            return None
        return _first_text(getattr(frame, "text", None))

    pictures = []
    for frame in tags.getall("APIC"):
        try:
            kind = "front" if int(frame.type) == FRONT_COVER_TYPE else "other"
        except (TypeError, ValueError):
            kind = "other"
        pictures.append(EmbeddedPicture(
            data=bytes(frame.data),
            mime=str(frame.mime or ""),
            kind=kind,
            width=None,
            height=None,
            origin=path.name,
        ))
    return AudioFileTags(
        path=path,
        album=text("TALB"),
        album_artist=text("TPE2"),
        artist=text("TPE1"),
        title=text("TIT2"),
        pictures=tuple(pictures),
    )


def _folder_priority(path: Path):
    stem = path.stem.casefold()
    extension = path.suffix.casefold()
    stem_rank = (FOLDER_ARTWORK_STEMS.index(stem)
                 if stem in FOLDER_ARTWORK_STEMS else len(FOLDER_ARTWORK_STEMS))
    extension_rank = (FOLDER_ARTWORK_EXTENSIONS.index(extension)
                      if extension in FOLDER_ARTWORK_EXTENSIONS
                      else len(FOLDER_ARTWORK_EXTENSIONS))
    return (stem_rank, extension_rank, path.name.casefold())


def find_folder_artwork(directory) -> Tuple[Path, ...]:
    directory = Path(directory)
    if not directory.is_dir():
        return ()
    found = []
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.casefold() not in FOLDER_ARTWORK_EXTENSIONS:
            continue
        if entry.stem.casefold() not in FOLDER_ARTWORK_STEMS:
            continue
        found.append(entry)
    return tuple(sorted(found, key=_folder_priority))


def _build_candidate(directory: Path, tags: Iterable[AudioFileTags]):
    tags = tuple(tags)
    album_names = sorted({tag.album for tag in tags if tag.album})
    if not album_names:
        return None, "missing album tag"
    if len(album_names) > 1:
        return None, "conflicting album tags: " + ", ".join(album_names)
    album_name = album_names[0]
    candidate = AlbumCandidate(
        directory=directory,
        album_name=album_name,
        album_artists=tuple(sorted({
            tag.album_artist for tag in tags if tag.album_artist
        })),
        track_artists=tuple(sorted({
            tag.artist for tag in tags if tag.artist
        })),
        track_titles=tuple(sorted({
            tag.title for tag in tags if tag.title
        })),
        track_count=len(tags),
        embedded_pictures=tuple(
            picture for tag in tags for picture in tag.pictures
        ),
        folder_files=find_folder_artwork(directory),
        source_files=tuple(tag.path for tag in tags),
    )
    return candidate, None


def scan_music_directory(music_dir) -> ScanResult:
    """Recursively scan a music directory without modifying it."""
    music_dir = Path(music_dir).expanduser()
    if not music_dir.is_dir():
        raise ArtworkImportError(f"music directory not found: {music_dir}")
    candidates = []
    unsupported = []
    unreadable = []
    for root, directories, filenames in os.walk(music_dir, followlinks=False):
        directories.sort()
        filenames.sort()
        audio_paths = []
        for name in filenames:
            path = Path(root) / name
            suffix = path.suffix.lower()
            if suffix in AUDIO_EXTENSIONS:
                audio_paths.append(path)
            elif suffix in UNSUPPORTED_AUDIO_EXTENSIONS:
                unsupported.append(str(path))
        if not audio_paths:
            continue
        tags = []
        for path in audio_paths:
            try:
                tags.append(read_audio_tags(path))
            except (ArtworkImportError, OSError) as exc:
                unreadable.append({"path": str(path), "error": str(exc)})
        if not tags:
            continue
        candidate, issue = _build_candidate(Path(root), tags)
        if candidate is None:
            unreadable.append({
                "path": str(Path(root)),
                "error": issue,
            })
            continue
        candidates.append(candidate)
    return ScanResult(
        candidates=tuple(candidates),
        unsupported_files=tuple(unsupported),
        unreadable_files=tuple(unreadable),
    )


def _distinct(pictures):
    seen = {}
    for picture in pictures:
        digest = hashlib.sha256(picture.data).hexdigest()
        seen.setdefault(digest, picture)
    return tuple(seen.values())


def select_artwork(candidate: AlbumCandidate) -> ArtworkSelection:
    """Choose embedded front cover first, then deterministic folder artwork."""
    front_covers = _distinct(
        picture for picture in candidate.embedded_pictures
        if picture.kind == "front"
    )
    embedded_found = bool(front_covers)
    folder_found = bool(candidate.folder_files)

    if len(front_covers) > 1:
        return ArtworkSelection(
            choice=None, embedded_found=True, folder_found=folder_found,
            conflict="conflicting embedded front-cover artwork",
        )

    invalid = None
    if front_covers:
        picture = front_covers[0]
        if len(picture.data) > DEFAULT_MAX_BYTES:
            invalid = (
                f"embedded artwork in {picture.origin}: image exceeds the size "
                "limit"
            )
        else:
            try:
                info = inspect_image(picture.data)
            except ArtworkValidationError as exc:
                invalid = f"embedded artwork in {picture.origin}: {exc}"
            else:
                return ArtworkSelection(
                    choice=ArtworkChoice(
                        data=picture.data,
                        media_type=info.media_type,
                        width=info.width,
                        height=info.height,
                        kind="embedded",
                        original_name=f"{picture.origin}#front-cover",
                        provenance="embedded-front-cover",
                    ),
                    embedded_found=True,
                    folder_found=folder_found,
                )

    folder_pictures = []
    for path in candidate.folder_files:
        try:
            if path.stat().st_size > DEFAULT_MAX_BYTES:
                invalid = invalid or (
                    f"folder artwork {path.name}: image exceeds the size limit"
                )
                continue
            data = path.read_bytes()
        except OSError as exc:
            invalid = invalid or f"folder artwork {path.name}: {exc}"
            continue
        folder_pictures.append((path, data, hashlib.sha256(data).hexdigest()))
    distinct_folder = {digest for _, _, digest in folder_pictures}
    if len(distinct_folder) > 1:
        return ArtworkSelection(
            choice=None, embedded_found=embedded_found, folder_found=True,
            conflict="conflicting folder artwork",
        )
    if folder_pictures:
        path, data, _ = folder_pictures[0]
        try:
            info = inspect_image(data)
        except ArtworkValidationError as exc:
            invalid = invalid or f"folder artwork {path.name}: {exc}"
        else:
            return ArtworkSelection(
                choice=ArtworkChoice(
                    data=data,
                    media_type=info.media_type,
                    width=info.width,
                    height=info.height,
                    kind="folder",
                    original_name=path.name,
                    provenance="folder-artwork",
                ),
                embedded_found=embedded_found,
                folder_found=True,
                invalid=invalid,
            )
    return ArtworkSelection(
        choice=None, embedded_found=embedded_found, folder_found=folder_found,
        invalid=invalid,
    )


def _all_albums(query: LibraryQuery):
    albums = []
    offset = 0
    while True:
        page = query.albums(limit=1000, offset=offset)
        albums.extend(page.items)
        offset += len(page.items)
        if not page.has_more:
            break
    return albums


def _all_album_tracks(query: LibraryQuery, album_id: int):
    tracks = []
    offset = 0
    while True:
        page = query.album_tracks(album_id, limit=1000, offset=offset)
        tracks.extend(page.items)
        offset += len(page.items)
        if not page.has_more:
            break
    return tracks


def _normalized(values) -> set:
    return {normalize_text(value) for value in values if value}


def match_album(query: LibraryQuery, candidate: AlbumCandidate) -> MatchResult:
    """Match one local candidate to the current catalogue conservatively."""
    normalized_album = normalize_text(candidate.album_name)
    name_matches = [
        album for album in _all_albums(query)
        if album.name_normalized == normalized_album
    ]
    if not name_matches:
        return MatchResult(
            "unmatched", None, None,
            f"no catalogue album named {candidate.album_name!r}", {},
        )
    if len(name_matches) > 1:
        return MatchResult(
            "ambiguous", None, None,
            "multiple catalogue albums share this normalized name", {},
        )
    album = name_matches[0]
    if album.ambiguous_name:
        return MatchResult(
            "ambiguous", None, None,
            "catalogue album name is ambiguous", {},
        )
    catalogue_tracks = _all_album_tracks(query, album.id)
    catalogue_album_artists = _normalized(
        track.album_artist for track in catalogue_tracks
    )
    catalogue_track_artists = _normalized(
        track.artist for track in catalogue_tracks
    )
    catalogue_titles = _normalized(track.title for track in catalogue_tracks)
    local_album_artists = _normalized(candidate.album_artists)
    local_track_artists = _normalized(candidate.track_artists)
    local_titles = _normalized(candidate.track_titles)

    album_artist_match = bool(local_album_artists & catalogue_album_artists)
    track_artist_overlap = len(local_track_artists & catalogue_track_artists)
    title_overlap = len(local_titles & catalogue_titles)
    evidence = {
        "album_artist_match": album_artist_match,
        "track_artist_overlap": track_artist_overlap,
        "title_overlap": title_overlap,
        "local_track_count": candidate.track_count,
        "catalogue_track_count": len(catalogue_tracks),
    }
    clear = (
        album_artist_match
        or (track_artist_overlap >= 1 and title_overlap >= 1)
        or title_overlap >= 2
    )
    if not clear:
        return MatchResult(
            "insufficient", album, None,
            "insufficient artist/title evidence", evidence,
        )
    identity = query.album_identity(album.id)
    return MatchResult("matched", album, identity, None, evidence)


def _album_coverage(query: LibraryQuery, store, profile_key: str) -> dict:
    albums = _all_albums(query)
    with_artwork = 0
    ambiguous = 0
    for album in albums:
        if album.ambiguous_name:
            ambiguous += 1
            continue
        identity = query.album_identity(album.id)
        if store is not None and store.get_album_artwork(
            device_profile_key=profile_key,
            album_name_exact=album.name,
            album_identity=identity.key,
        ) is not None:
            with_artwork += 1
    total = len(albums)
    return {
        "total_albums": total,
        "ambiguous_albums": ambiguous,
        "with_artwork": with_artwork,
        "without_artwork": total - with_artwork,
        "coverage_percent": (
            round(100.0 * with_artwork / total, 1) if total else 0.0
        ),
    }


def _entry(candidate: AlbumCandidate, match: MatchResult,
           selection: ArtworkSelection) -> dict:
    return {
        "directory": str(candidate.directory),
        "album_name": candidate.album_name,
        "track_count": candidate.track_count,
        "match_status": match.status,
        "match_reason": match.reason,
        "matched_album": match.album.name if match.album else None,
        "evidence": match.evidence,
        "embedded_artwork_found": selection.embedded_found,
        "folder_artwork_found": selection.folder_found,
        "artwork_source": selection.choice.kind if selection.choice else None,
        "artwork_original_name": (
            selection.choice.original_name if selection.choice else None
        ),
        "conflict": selection.conflict,
        "invalid": selection.invalid,
        "status": None,
        "artwork": None,
    }


def run_bulk_import(*, music_dir, query: LibraryQuery, store,
                    profile_key: str, apply: bool = False) -> dict:
    """Scan, match and optionally import local artwork.  Dry run by default."""
    if apply and store is None:
        raise ArtworkImportError("an artwork store is required to apply imports")
    scan = scan_music_directory(music_dir)
    entries = []
    groups = {}
    ambiguous = []
    unmatched = []
    insufficient = []

    for candidate in scan.candidates:
        match = match_album(query, candidate)
        selection = select_artwork(candidate)
        entry = _entry(candidate, match, selection)
        entries.append(entry)
        if match.status == "matched":
            groups.setdefault(match.identity.key, []).append(
                (candidate, match, selection, entry)
            )
        elif match.status == "ambiguous":
            entry["status"] = "ambiguous"
            ambiguous.append(entry)
        elif match.status == "unmatched":
            entry["status"] = "unmatched"
            unmatched.append(entry)
        elif match.status == "insufficient":
            entry["status"] = "insufficient_metadata"
            insufficient.append(entry)

    preserved_albums = 0
    eligible = []
    imported = []
    conflicts = []

    for identity_key, items in groups.items():
        album = items[0][1].album
        directories = [str(item[0].directory) for item in items]
        for _, _, _, entry in items:
            entry["group_album_identity"] = identity_key
            entry["group_directories"] = directories

        existing = None
        if store is not None:
            existing = store.get_album_artwork(
                device_profile_key=profile_key,
                album_name_exact=album.name,
                album_identity=identity_key,
            )
        if existing is not None:
            preserved_albums += 1
            for _, _, _, entry in items:
                entry["status"] = "preserved"
                entry["existing_sha256"] = existing.sha256
            continue

        group_conflicts = [item for item in items if item[2].conflict]
        choices = [item for item in items if item[2].choice is not None]
        distinct = {}
        for item in choices:
            digest = hashlib.sha256(item[2].choice.data).hexdigest()
            distinct.setdefault(digest, []).append(item)

        if group_conflicts or len(distinct) > 1:
            conflict_directories = sorted({
                str(item[0].directory) for item in items
            })
            hashes = sorted(distinct)
            reason = (
                "conflicting artwork across folders"
                if len(distinct) > 1
                else group_conflicts[0][2].conflict
            )
            for _, _, _, entry in items:
                entry["status"] = "conflict"
                entry["conflict"] = reason
                entry["conflict_directories"] = conflict_directories
                entry["conflict_hashes"] = hashes
            conflicts.append({
                "album_name": album.name,
                "album_identity": identity_key,
                "directories": conflict_directories,
                "hashes": hashes,
                "reason": reason,
            })
            continue

        if not choices:
            for _, _, selection, entry in items:
                if entry["status"] is None:
                    entry["status"] = (
                        "invalid_image" if selection.invalid else "no_artwork"
                    )
            continue

        chosen = choices[0]
        chosen_entry = chosen[3]
        chosen_entry["status"] = "eligible"
        eligible.append(chosen_entry)
        for item in choices:
            if item is chosen:
                continue
            item[3]["status"] = "duplicate_artwork"
            item[3]["duplicate_of"] = str(chosen[0].directory)
        for _, _, selection, entry in items:
            if entry["status"] is None:
                entry["status"] = (
                    "invalid_image" if selection.invalid else "no_artwork"
                )
        if apply:
            result = store.import_album_artwork_bytes(
                device_profile_key=profile_key,
                album_name_exact=album.name,
                album_identity=identity_key,
                data=chosen[2].choice.data,
                source="bulk-import",
                provenance=chosen[2].choice.provenance,
                original_name=chosen[2].choice.original_name,
                note=f"bulk import from {chosen[0].directory}",
            )
            chosen_entry["status"] = "imported"
            chosen_entry["artwork"] = {
                "sha256": result.asset.sha256,
                "media_type": result.asset.media_type,
                "width": result.asset.width,
                "height": result.asset.height,
                "thumbnail_generated": result.thumbnail_generated,
                "thumbnail_sha256": result.asset.thumbnail_sha256,
                "thumbnail_width": result.asset.thumbnail_width,
                "thumbnail_height": result.asset.thumbnail_height,
                "provenance": result.asset.provenance,
            }
            imported.append(chosen_entry)

    coverage = _album_coverage(query, store, profile_key)
    projected = coverage["with_artwork"] + (
        len(eligible) if not apply else 0
    )
    invalid_images = [entry for entry in entries if entry.get("invalid")]
    return {
        "dry_run": not apply,
        "music_dir": str(Path(music_dir).expanduser()),
        "profile_key": profile_key,
        "albums_scanned": len(scan.candidates),
        "matched_albums": len(groups),
        "matched_candidates": sum(
            1 for entry in entries if entry["match_status"] == "matched"
        ),
        "embedded_artwork_found": sum(
            1 for entry in entries if entry["embedded_artwork_found"]
        ),
        "folder_artwork_found": sum(
            1 for entry in entries if entry["folder_artwork_found"]
        ),
        "eligible_albums": len(eligible),
        "imported_albums": len(imported),
        "preserved_albums": preserved_albums,
        "ambiguous_albums": ambiguous,
        "unmatched_albums": unmatched,
        "insufficient_metadata": insufficient,
        "conflicting_artwork": conflicts,
        "invalid_images": invalid_images,
        "unsupported_files": list(scan.unsupported_files),
        "unreadable_files": list(scan.unreadable_files),
        "coverage": coverage,
        "projected_with_artwork": (
            coverage["with_artwork"] if apply else projected
        ),
        "albums": entries,
    }
