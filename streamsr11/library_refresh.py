"""Offline full-catalogue refresh over the public read-only browse methods.

A full refresh collects every supported catalogue context for one explicitly
identified device and storage generation before it publishes anything:

* All Songs (``all_songs``);
* the album, typed artist and genre listings (``albums``, ``artist_list``,
  ``genres``);
* the album, artist and genre track lists addressed by those display names
  (``album_tracks``, ``artist_tracks``, ``genre_tracks``).

Collection and publication are deliberately separate.  ``collect()`` returns a
``CatalogueCollection`` containing either one complete ``CatalogueSnapshot`` or
an explicit incomplete outcome.  ``refresh()`` submits that snapshot to the
existing ``MusicLibrary.import_catalogue`` transaction exactly once, and only
after every required context has been collected.  An incomplete attempt writes
nothing, so the previous complete generation remains current.

The browse API addresses album, artist and genre track lists by exact display
name only.  If a listing contains the same exact name twice, the SR11 gives no
way to ask for one of them.  The name is then requested once, every entry is
kept, and the importer marks them as ambiguous, so one repeated name never
costs the user the rest of the library.  ``duplicate_names`` reports them.
Album, artist and genre context names may contain UTF-8: passive
captures of the official app showed the album ``Bend\u2010Able Keepsakes``, the
artist ``Olle Sand\u00e9rus, Nils Hedmann, Sture Lindgren, Ivar Ekstrand & Egil
Johansen`` and the genre ``\u0414\u0436\u0430\u0437`` addressed by byte-counted
UTF-8 requests.  All three track-list contexts are therefore collected with
their exact names.  The ASCII-only guard remains as a fail-closed safety net
for any future context whose request encoding is not yet verified.

Device and storage identity are caller-supplied.  This module opens no socket,
performs no retries, and never selects playback targets.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import partial
from typing import Callable, Optional, Tuple

from .library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationResult,
)
from .library_engine import MusicLibrary
from .library_import import (
    CatalogueSnapshot,
    ImportResult,
    ImportState,
)
from .library_store import DeviceProfile, StorageGeneration, iso_timestamp


class RefreshState(str, Enum):
    """Outcome of one full-catalogue refresh attempt."""

    COMPLETE = "complete"
    UNCHANGED = "unchanged"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FAILED = "failed"
    # No publication: a context display name contains non-ASCII characters and
    # that context's request encoding is still ASCII-only.  No current track
    # context triggers this; it remains a fail-closed safety net.
    UNSUPPORTED_ENCODING = "unsupported_encoding"


@dataclass(frozen=True)
class CatalogueCollection:
    """One collection attempt, before any publication decision."""

    state: RefreshState
    snapshot: Optional[CatalogueSnapshot]
    contexts: Tuple[str, ...]
    duplicate_names: Tuple[Tuple[str, str], ...] = ()
    failed_context: Optional[str] = None
    reason: Optional[str] = None
    error: Optional[str] = None
    transport_interrupted: bool = False

    @property
    def complete(self) -> bool:
        return self.state is RefreshState.COMPLETE

    @property
    def unsupported_encoding(self) -> bool:
        return self.state is RefreshState.UNSUPPORTED_ENCODING


@dataclass(frozen=True)
class RefreshResult:
    """Outcome of one full-catalogue refresh, including publication."""

    state: RefreshState
    reason: Optional[str]
    generation_id: Optional[int]
    previous_generation_id: Optional[int]
    import_result: Optional[ImportResult]
    collection: CatalogueCollection
    duplicate_names: Tuple[Tuple[str, str], ...] = ()
    failed_context: Optional[str] = None
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.state in (RefreshState.COMPLETE, RefreshState.UNCHANGED)

    @property
    def complete(self) -> bool:
        return self.state in (RefreshState.COMPLETE, RefreshState.UNCHANGED)

    @property
    def published(self) -> bool:
        return self.state is RefreshState.COMPLETE

    @property
    def unchanged(self) -> bool:
        return self.state is RefreshState.UNCHANGED

    @property
    def unsupported_encoding(self) -> bool:
        return self.state is RefreshState.UNSUPPORTED_ENCODING

    @property
    def snapshot(self) -> Optional[CatalogueSnapshot]:
        return self.collection.snapshot

    @property
    def contexts(self) -> Tuple[str, ...]:
        return self.collection.contexts


_IMPORT_STATE_MAP = {
    ImportState.COMPLETE: RefreshState.COMPLETE,
    ImportState.UNCHANGED: RefreshState.UNCHANGED,
    ImportState.PARTIAL: RefreshState.PARTIAL,
    ImportState.CANCELLED: RefreshState.CANCELLED,
    ImportState.FAILED: RefreshState.FAILED,
    # A full refresh always supplies the richer contexts, so the All Songs-only
    # guard should never emit this.  Fail closed rather than claim success.
    ImportState.FULL_REFRESH_REQUIRED: RefreshState.FAILED,
}

_REQUIRED_BROWSE_METHODS = (
    "all_songs",
    "albums",
    "artist_list",
    "genres",
    "album_tracks",
    "artist_tracks",
    "genre_tracks",
)

_LISTING_KINDS = (
    ("albums", "album", Album, BrowseContext.ALBUM),
    ("artist_list", "artist", Artist, BrowseContext.ARTIST),
    ("genres", "genre", Genre, BrowseContext.GENRE),
)

# UTF-8 request encoding is capture-backed for album (``0413``), artist
# (``0412``) and genre (``0414``) track lists, so no current context is
# ASCII-only.  The guard stays as a fail-closed safety net for any future
# track context added before its request encoding is verified.
_ASCII_ONLY_TRACK_CONTEXTS = frozenset()


class FullCatalogueRefresh:
    """Collect all supported catalogue contexts and publish one snapshot."""

    def __init__(self, library: Optional[MusicLibrary], *, device: DeviceProfile,
                 storage: StorageGeneration,
                 source: str = "full_catalogue_refresh"):
        # Without a library only ``collect`` works; nothing can be published.
        if library is not None and not isinstance(library, MusicLibrary):
            raise ValueError("A MusicLibrary is required")
        if not isinstance(device, DeviceProfile):
            raise ValueError("device must be a DeviceProfile")
        if not isinstance(storage, StorageGeneration):
            raise ValueError("storage must be a StorageGeneration")
        if not isinstance(source, str) or not source or "\x00" in source:
            raise ValueError("source must be a nonempty string")
        self.library = library
        self.device = device
        self.storage = storage
        self.source = source

    def refresh(self, browse, *, cancel: Optional[Callable[[], bool]] = None,
                page_delay: float = 0.05,
                progress: Optional[Callable[..., None]] = None,
                **browse_kwargs) -> RefreshResult:
        """Collect the full catalogue and publish one snapshot if complete.

        ``browse`` is normally a ``LocalSession``.  Only its public read-only
        methods are used.  ``cancel`` is forwarded to every browse call and is
        also checked between contexts.  An incomplete or failed collection
        returns an explicit outcome without starting an import or publishing a
        generation.
        """
        if self.library is None:
            raise ValueError("A MusicLibrary is required to publish")
        collection = self.collect(
            browse, cancel=cancel, page_delay=page_delay, progress=progress,
            **browse_kwargs,
        )
        if collection.snapshot is None:
            preserved = self._current_generation_id()
            return RefreshResult(
                state=collection.state,
                reason=collection.reason,
                generation_id=preserved,
                previous_generation_id=preserved,
                import_result=None,
                collection=collection,
                duplicate_names=collection.duplicate_names,
                failed_context=collection.failed_context,
                error=collection.error,
            )

        imported = self.library.import_catalogue(collection.snapshot)
        state = _IMPORT_STATE_MAP.get(imported.state, RefreshState.FAILED)
        if imported.generation_id is not None:
            generation_id = imported.generation_id
            previous_generation_id = imported.previous_generation_id
        else:
            generation_id = self._current_generation_id()
            previous_generation_id = generation_id
        return RefreshResult(
            state=state,
            reason=imported.reason,
            generation_id=generation_id,
            previous_generation_id=previous_generation_id,
            import_result=imported,
            collection=collection,
            duplicate_names=collection.duplicate_names,
            failed_context=collection.failed_context,
            error=imported.error,
        )

    def collect(self, browse, *, cancel: Optional[Callable[[], bool]] = None,
                page_delay: float = 0.05,
                progress: Optional[Callable[..., None]] = None,
                **browse_kwargs) -> CatalogueCollection:
        """Collect every supported context without publishing anything."""
        self._validate_browse(browse)
        if cancel is not None and not callable(cancel):
            raise ValueError("cancel must be callable")
        if progress is not None and not callable(progress):
            raise ValueError("progress must be callable")

        kwargs = dict(browse_kwargs)
        kwargs["page_delay"] = page_delay
        kwargs["cancel"] = cancel
        if progress is not None:
            kwargs["progress"] = progress

        contexts = []

        all_songs = self._retrieve(
            "all_songs", BrowseContext.ALL_SONGS,
            browse.all_songs, kwargs, cancel, contexts,
        )
        if isinstance(all_songs, CatalogueCollection):
            return all_songs
        contexts.append("all_songs")

        listings = {}
        duplicate_names = []
        for method_name, kind, row_type, expected in _LISTING_KINDS:
            label = {
                "albums": "albums",
                "artist_list": "artists",
                "genres": "genres",
            }[method_name]
            result = self._retrieve(
                label, expected, getattr(browse, method_name), kwargs,
                cancel, contexts,
            )
            if isinstance(result, CatalogueCollection):
                return result
            if any(not isinstance(row, row_type) for row in result.rows):
                return self._outcome(
                    RefreshState.FAILED, contexts,
                    failed_context=label,
                    reason=f"{label} listing contained an unexpected row type",
                    error=f"{label} rows must be {row_type.__name__}",
                )
            duplicate_names.extend(_duplicate_names(result.rows, kind))
            listings[kind] = result
            contexts.append(label)

        album_tracks = self._collect_tracks(
            browse.album_tracks, BrowseContext.ALBUM_TRACKS,
            listings["album"], "album_tracks", kwargs, cancel, contexts,
        )
        if isinstance(album_tracks, CatalogueCollection):
            return album_tracks

        artist_tracks = self._collect_tracks(
            browse.artist_tracks, BrowseContext.ARTIST_TRACKS,
            listings["artist"], "artist_tracks", kwargs, cancel, contexts,
        )
        if isinstance(artist_tracks, CatalogueCollection):
            return artist_tracks

        genre_tracks = self._collect_tracks(
            browse.genre_tracks, BrowseContext.GENRE_TRACKS,
            listings["genre"], "genre_tracks", kwargs, cancel, contexts,
        )
        if isinstance(genre_tracks, CatalogueCollection):
            return genre_tracks

        # A cancellation observed during the final browse call is still
        # pending here; do not begin publication with it outstanding.
        if cancel is not None and cancel():
            return self._outcome(
                RefreshState.CANCELLED, contexts,
                reason="cancelled after collection before publication",
            )

        snapshot = CatalogueSnapshot(
            device=self.device,
            storage=self.storage,
            all_songs=all_songs,
            albums=listings["album"],
            artists=listings["artist"],
            genres=listings["genre"],
            album_tracks=album_tracks,
            artist_tracks=artist_tracks,
            genre_tracks=genre_tracks,
            source=self.source,
            observed_at=(
                self.library.store.now() if self.library is not None
                else iso_timestamp(datetime.now(timezone.utc))
            ),
        )
        return CatalogueCollection(
            state=RefreshState.COMPLETE,
            snapshot=snapshot,
            contexts=tuple(contexts),
            duplicate_names=tuple(duplicate_names),
        )

    def _collect_tracks(self, browse, expected, listing, label, kwargs,
                        cancel, contexts):
        mapping = {}
        counts = {}
        for row in listing.rows:
            counts.setdefault(row.name, []).append(getattr(row, "count", None))
        for name, listed in counts.items():
            if not name:
                # Nothing to ask for; its tracks are still in All Songs.
                continue
            if cancel is not None and cancel():
                return self._outcome(
                    RefreshState.CANCELLED, contexts,
                    failed_context=f"{label}:{name}",
                    reason=f"cancelled before {label}:{name}",
                )
            if (isinstance(name, str) and not name.isascii()
                    and expected in _ASCII_ONLY_TRACK_CONTEXTS):
                # No current track context is ASCII-only: album, artist and
                # genre UTF-8 request encoding are capture-backed.  This
                # guard remains a fail-closed safety net for a future context
                # added before its encoding is verified; it fails before any
                # request instead of guessing, and no generation is published.
                return self._outcome(
                    RefreshState.UNSUPPORTED_ENCODING, contexts,
                    failed_context=f"{label}:{name}",
                    reason=(
                        f"{label} context name {name!r} contains non-ASCII "
                        "characters; this context's request encoding is "
                        "unverified, so this catalogue cannot be collected "
                        "completely"
                    ),
                )
            result = self._retrieve(
                f"{label}:{name}", expected,
                partial(browse, name), kwargs, cancel, contexts,
            )
            if isinstance(result, CatalogueCollection):
                return result
            known = [count for count in listed if count is not None]
            # A repeated name may return one entry's tracks or all of them.
            accepted = {*known, sum(known)}
            if known and len(result.rows) not in accepted:
                count = known[0] if len(known) == 1 else sum(known)
                return self._outcome(
                    RefreshState.PARTIAL, contexts,
                    failed_context=f"{label}:{name}",
                    reason=(
                        f"{label} listing reports {count} track(s) for "
                        f"{name!r} but {label}:{name} returned "
                        f"{len(result.rows)} row(s)"
                    ),
                )
            mapping[name] = result
            contexts.append(f"{label}:{name}")
        return mapping

    def _retrieve(self, label, expected, browse, kwargs, cancel, contexts):
        """Call one public browse method and validate its result."""
        if cancel is not None and cancel():
            return self._outcome(
                RefreshState.CANCELLED, contexts, failed_context=label,
                reason=f"cancelled before {label}",
            )
        try:
            result = browse(**kwargs)
        except Exception as exc:  # collection failure before any publication
            return self._outcome(
                RefreshState.FAILED, contexts, failed_context=label,
                reason=f"collection failed during {label}",
                error=f"{type(exc).__name__}: {exc}",
                transport_interrupted=isinstance(exc, (ConnectionError, TimeoutError)),
            )
        if not isinstance(result, PaginationResult):
            return self._outcome(
                RefreshState.FAILED, contexts, failed_context=label,
                reason=f"{label} did not return a PaginationResult",
                error=f"{label} returned {type(result).__name__}",
            )
        if result.context != expected:
            return self._outcome(
                RefreshState.FAILED, contexts, failed_context=label,
                reason=f"{label} returned context {result.context.value}",
                error=f"expected {expected.value}",
            )
        if not result.complete:
            reason = result.reason or "incomplete catalogue result"
            state = (
                RefreshState.CANCELLED
                if "cancel" in reason.lower()
                else RefreshState.PARTIAL
            )
            return self._outcome(
                state, contexts, failed_context=label, reason=reason,
                transport_interrupted=reason == "timeout",
            )
        return result

    @staticmethod
    def _outcome(state, contexts, *, failed_context=None, reason=None,
                 error=None, duplicate_names=(), transport_interrupted=False):
        return CatalogueCollection(
            state=state,
            snapshot=None,
            contexts=tuple(contexts),
            duplicate_names=tuple(duplicate_names),
            failed_context=failed_context,
            reason=reason,
            error=error,
            transport_interrupted=transport_interrupted,
        )

    def _current_generation_id(self) -> Optional[int]:
        device_id = self.library.store.device_id(self.device.profile_key)
        if device_id is None:
            return None
        row = self.library.store.current_generation(device_id)
        return int(row["id"]) if row is not None else None

    @staticmethod
    def _validate_browse(browse):
        if browse is None:
            raise ValueError("browse is required")
        for name in _REQUIRED_BROWSE_METHODS:
            if not callable(getattr(browse, name, None)):
                raise ValueError(f"browse must provide a callable {name}()")


def _duplicate_names(rows, kind):
    seen = set()
    duplicates = []
    for row in rows:
        name = row.name
        if name in seen:
            pair = (kind, name)
            if pair not in duplicates:
                duplicates.append(pair)
        else:
            seen.add(name)
    return tuple(duplicates)


def refresh_catalogue(library: MusicLibrary, browse, *, device: DeviceProfile,
                      storage: StorageGeneration,
                      source: str = "full_catalogue_refresh",
                      cancel: Optional[Callable[[], bool]] = None,
                      page_delay: float = 0.05,
                      progress: Optional[Callable[..., None]] = None,
                      **browse_kwargs) -> RefreshResult:
    """Convenience wrapper around one ``FullCatalogueRefresh`` attempt."""
    return FullCatalogueRefresh(
        library, device=device, storage=storage, source=source,
    ).refresh(
        browse, cancel=cancel, page_delay=page_delay, progress=progress,
        **browse_kwargs,
    )


__all__ = [
    "CatalogueCollection",
    "FullCatalogueRefresh",
    "RefreshResult",
    "RefreshState",
    "refresh_catalogue",
]
