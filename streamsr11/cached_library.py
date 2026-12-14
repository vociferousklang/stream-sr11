"""Read-only cached-library and artwork queries for local clients.

The macOS application browses the published catalogue and artwork cache
offline.  This module never opens a device socket, starts a playback session or
writes to either store.  Album identity and artwork association are delegated to
the existing :mod:`streamsr11.library_query` and :mod:`streamsr11.artwork` code.
"""
from dataclasses import asdict
import logging
from pathlib import Path
import threading
from typing import Optional

from .artwork import (
    ArtworkError,
    ArtworkMigrationRequiredError,
    ArtworkStore,
    ArtworkStoreMissingError,
)
from .genre_groups import combined_groups
from .library_query import LibraryQuery
from .library_search import RELATED, FoldedText, SearchQuery
from .library_store import LibraryNotFoundError, LibraryStore
from .playlists import Recording
from .user_library import entry_key


MAX_PAGE = 1000
SEARCH_SCOPES = ("all", "albums", "artists", "genres", "tracks")


class CachedLibraryError(RuntimeError):
    """Base error for cached-library queries."""


class CachedLibraryUnavailable(CachedLibraryError):
    """The catalogue is missing, unreadable or has no usable profile."""


class CachedLibraryNotFound(CachedLibraryError):
    """A requested album, track or cached artwork is not present."""


class CachedLibraryStaleError(CachedLibraryError):
    """The catalogue generation changed while a request was in progress."""



class CachedLibrary:
    """Read-only view over one catalogue generation and its artwork store."""

    def __init__(self, catalogue_path, *, profile_key: str = "sr11",
                 artwork_db_path=None, artwork_dir=None, song_details=None,
                 rust_search=False):
        self.catalogue_path = Path(catalogue_path).expanduser()
        self.profile_key = profile_key
        self.artwork_db_path = (
            Path(artwork_db_path).expanduser() if artwork_db_path else None
        )
        self.artwork_dir = (
            Path(artwork_dir).expanduser() if artwork_dir else None
        )
        # Optional SongDetailsStore: what the SR11 said while songs played.
        self._song_details = song_details
        self._lock = threading.RLock()
        self._store: Optional[LibraryStore] = None
        self._query: Optional[LibraryQuery] = None
        self._artwork: Optional[ArtworkStore] = None
        self._error: Optional[str] = None
        self._artwork_error: Optional[str] = None
        self._stats = None
        self._profile_key = profile_key
        self._identity_cache = {}
        self._artwork_cache = {}
        self._album_display = None
        self._artist_display = None
        self._genre_display = None
        self._albums = None
        self._artists = None
        self._genres = None
        self._rust_search = rust_search
        self._ranker = None
        self._search_index = None
        self._name_index = None
        self._album_groups = None
        self._coverage_cache = None
        self._open()

    # --- lifecycle -----------------------------------------------------

    def _open(self):
        try:
            if not self.catalogue_path.is_file():
                raise CachedLibraryUnavailable("catalogue database not found")
            self._store = LibraryStore.open_read_only(self.catalogue_path)
            self._query = LibraryQuery(
                self._store, device_profile_key=self.profile_key,
            )
            self._stats = self._query.stats()
            self._profile_key = self._stats.device_profile_key
        except CachedLibraryUnavailable as exc:
            self._error = str(exc)
            self._close_store()
            return
        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
            self._close_store()
            return
        self._open_artwork()

    def _open_artwork(self):
        if self.artwork_db_path is None or self.artwork_dir is None:
            return
        if not self.artwork_db_path.is_file():
            return
        try:
            self._artwork = ArtworkStore(
                self.artwork_db_path, self.artwork_dir,
            ).open_read_only()
        except ArtworkStoreMissingError:
            self._artwork = None
        except ArtworkMigrationRequiredError as exc:
            self._artwork = None
            self._artwork_error = str(exc)
        except ArtworkError as exc:
            self._artwork = None
            self._artwork_error = str(exc)

    def _close_store(self):
        if self._store is not None:
            try:
                self._store.close()
            except Exception:
                pass
        self._store = None
        self._query = None

    def _clear_search(self):
        if self._ranker is not None:
            self._ranker.close()
            self._ranker = None
        self._search_index = None

    def _clear_generation_caches(self):
        """Drop all derived data together, including before a later reload."""
        self._albums = None
        self._artists = None
        self._genres = None
        self._clear_search()
        self._name_index = None
        self._album_groups = None
        self._album_display = None
        self._artist_display = None
        self._genre_display = None
        self._identity_cache.clear()
        self._artwork_cache.clear()
        self._coverage_cache = None

    def close(self):
        with self._lock:
            self._clear_generation_caches()
            self._stats = None
            if self._artwork is not None:
                try:
                    self._artwork.close()
                except Exception:
                    pass
                self._artwork = None
            self._close_store()

    def reload(self):
        """Open a library that was saved after this object was created.

        A library that is already open needs nothing: every request notices a
        newer generation by itself.
        """
        with self._lock:
            if self._query is not None:
                return
            self._error = None
            self._artwork_error = None
            self._open()

    def _require_open(self):
        if self._query is None or self._stats is None:
            raise CachedLibraryUnavailable(
                self._error or "catalogue is unavailable"
            )

    def _ensure_generation(self):
        """Refresh cached statistics and invalidate entities after a refresh."""
        self._require_open()
        current = self._query.current_generation_id()
        if self._stats is None or current != self._stats.generation_id:
            self._stats = self._query.stats()
            self._clear_generation_caches()

    def _check_generation(self, expected):
        if expected is None:
            return
        if self._query.current_generation_id() != expected:
            self._ensure_generation()
            raise CachedLibraryStaleError(
                "catalogue generation changed during the request; refresh and retry"
            )

    def current_generation_id(self) -> int:
        with self._lock:
            self._ensure_generation()
            return int(self._stats.generation_id)

    def recorded_host(self):
        with self._lock:
            self._require_open()
            try:
                return self._query.recorded_host()
            except Exception:
                return None

    # --- health and statistics ----------------------------------------

    def health(self) -> dict:
        with self._lock:
            if self._query is None:
                return {
                    "status": "unavailable",
                    "library_missing": not self.catalogue_path.exists(),
                    "error": self._error or "catalogue is unavailable",
                    "artwork": {
                        "available": False,
                        "error": self._artwork_error,
                    },
                }
            try:
                self._ensure_generation()
            except Exception as exc:
                return {
                    "status": "unavailable",
                    "error": f"{type(exc).__name__}: {exc}",
                    "artwork": {
                        "available": False,
                        "error": self._artwork_error,
                    },
                }
            stats = self._stats
            return {
                "status": "ok",
                "host_hint": self.recorded_host(),
                "catalogue": {
                    "available": True,
                    "profile_key": stats.device_profile_key,
                    "generation": stats.generation_ordinal,
                    "storage_ordinal": stats.storage_ordinal,
                    "storage_label": stats.storage_label,
                    "complete": stats.complete,
                    "is_current": stats.is_current,
                },
                "artwork": {
                    "available": self._artwork is not None,
                    "error": self._artwork_error,
                },
                "counts": {
                    "tracks": stats.track_count,
                    "albums": stats.album_count,
                    "artists": stats.artist_count,
                    "genres": stats.genre_count,
                },
            }

    def stats(self) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            stats = self._stats
            payload = {
                "profile_key": stats.device_profile_key,
                "generation": stats.generation_ordinal,
                "generation_id": stats.generation_id,
                "storage_ordinal": stats.storage_ordinal,
                "storage_label": stats.storage_label,
                "status": stats.status,
                "is_current": stats.is_current,
                "complete": stats.complete,
                "track_count": stats.track_count,
                "artist_count": stats.artist_count,
                "album_count": stats.album_count,
                "genre_count": stats.genre_count,
                "ambiguous_artist_names": stats.ambiguous_artist_names,
                "ambiguous_album_names": stats.ambiguous_album_names,
                "ambiguous_genre_names": stats.ambiguous_genre_names,
                "reported_total": stats.reported_total,
                "retrieved_count": stats.retrieved_count,
                "pages": stats.pages,
                "fingerprint": stats.fingerprint,
                "started_at": stats.started_at,
                "finished_at": stats.finished_at,
                "published_at": stats.published_at,
                "last_checked_at": stats.last_checked_at,
                "contexts": list(stats.contexts),
                "artwork": self._coverage(),
            }
            self._check_generation(generation)
            return payload

    def _coverage(self) -> dict:
        if self._coverage_cache is not None:
            return self._coverage_cache
        albums = self._all_albums()
        with_artwork = 0
        ambiguous = 0
        for album in albums:
            if album.ambiguous_name:
                ambiguous += 1
                continue
            if self._asset_for_album(album) is not None:
                with_artwork += 1
        total = len(albums)
        self._coverage_cache = {
            "available": self._artwork is not None,
            "error": self._artwork_error,
            "total_albums": total,
            "with_artwork": with_artwork,
            "without_artwork": total - with_artwork,
            "ambiguous_albums": ambiguous,
            "coverage_percent": (
                round(100.0 * with_artwork / total, 1) if total else 0.0
            ),
        }
        return self._coverage_cache

    # --- entity caches -------------------------------------------------

    def _generation_id(self) -> int:
        generation_id = self._stats.generation_id
        if generation_id is None:
            raise CachedLibraryUnavailable("no current catalogue generation")
        return int(generation_id)

    def _all_albums(self):
        if self._albums is None:
            items = []
            offset = 0
            while True:
                page = self._query.albums(limit=MAX_PAGE, offset=offset)
                items.extend(page.items)
                offset += len(page.items)
                if not page.has_more:
                    break
            self._albums = tuple(items)
        return self._albums

    def _all_artists(self):
        if self._artists is None:
            items = []
            offset = 0
            while True:
                page = self._query.artists(limit=MAX_PAGE, offset=offset)
                items.extend(page.items)
                offset += len(page.items)
                if not page.has_more:
                    break
            self._artists = tuple(items)
        return self._artists

    def _all_genres(self):
        if self._genres is None:
            items = []
            offset = 0
            while True:
                page = self._query.genres(limit=MAX_PAGE, offset=offset)
                items.extend(page.items)
                offset += len(page.items)
                if not page.has_more:
                    break
            self._genres = tuple(items)
        return self._genres

    def _album_display_map(self):
        if self._album_display is not None:
            return self._album_display
        generation_id = self._generation_id()
        rows = self._store.connection.execute(
            """
            SELECT t.album_id AS album_id,
                   t.album_artist_exact AS album_artist,
                   t.artist_exact AS artist,
                   COUNT(*) AS n,
                   SUM(COALESCE(t.duration_ms, 0)) AS duration
            FROM tracks t
            WHERE t.generation_id = ? AND t.album_id IS NOT NULL
            GROUP BY t.album_id, t.album_artist_exact, t.artist_exact
            """,
            (generation_id,),
        ).fetchall()
        grouped = {}
        for row in rows:
            grouped.setdefault(int(row["album_id"]), []).append(row)
        display = {}
        for album_id, group in grouped.items():
            album_artists = {
                row["album_artist"] for row in group if row["album_artist"]
            }
            artists = {row["artist"] for row in group if row["artist"]}
            if len(album_artists) == 1:
                artist = next(iter(album_artists))
            elif len(artists) == 1:
                artist = next(iter(artists))
            elif artists:
                artist = "Various Artists"
            else:
                artist = None
            duration = sum(int(row["duration"] or 0) for row in group)
            display[album_id] = {
                "artist": artist,
                "track_count": sum(int(row["n"]) for row in group),
                "duration_ms": duration or None,
            }
        self._album_display = display
        return display

    def _artist_display_map(self):
        if self._artist_display is not None:
            return self._artist_display
        generation_id = self._generation_id()
        rows = self._store.connection.execute(
            """
            SELECT artist_id, COUNT(*) AS n,
                   COUNT(DISTINCT album_id) AS albums
            FROM tracks
            WHERE generation_id = ? AND artist_id IS NOT NULL
            GROUP BY artist_id
            """,
            (generation_id,),
        ).fetchall()
        self._artist_display = {
            int(row["artist_id"]): {
                "track_count": int(row["n"]),
                "album_count": int(row["albums"]),
            }
            for row in rows
        }
        return self._artist_display

    def _genre_display_map(self):
        if self._genre_display is not None:
            return self._genre_display
        generation_id = self._generation_id()
        rows = self._store.connection.execute(
            """
            SELECT genre_id, COUNT(*) AS n,
                   COUNT(DISTINCT album_id) AS albums
            FROM tracks
            WHERE generation_id = ? AND genre_id IS NOT NULL
            GROUP BY genre_id
            """,
            (generation_id,),
        ).fetchall()
        self._genre_display = {
            int(row["genre_id"]): {
                "track_count": int(row["n"]),
                "album_count": int(row["albums"]),
            }
            for row in rows
        }
        return self._genre_display

    def _album_group_map(self):
        """Broad genre groups of every album, from its tracks' tags."""
        if self._album_groups is not None:
            return self._album_groups
        rows = self._store.connection.execute(
            """
            SELECT DISTINCT album_id, genre_exact FROM tracks
            WHERE generation_id = ? AND album_id IS NOT NULL
            """,
            (self._generation_id(),),
        ).fetchall()
        tags = {}
        for row in rows:
            tags.setdefault(int(row["album_id"]), []).append(row["genre_exact"])
        self._album_groups = {
            album_id: list(combined_groups(values))
            for album_id, values in tags.items()
        }
        return self._album_groups

    # --- names of favourites and plays ------------------------

    def _build_name_index(self):
        """Catalogue ids by name key, so saved names survive a refresh."""
        if self._name_index is not None:
            return self._name_index
        index = {}
        display = self._album_display_map()
        for album in self._all_albums():
            key = entry_key(
                "album", album.name, display.get(album.id, {}).get("artist"),
            )
            index.setdefault(("album", key), []).append(album.id)
        for artist in self._all_artists():
            index.setdefault(
                ("artist", entry_key("artist", artist.name)), [],
            ).append(artist.id)
        rows = self._store.connection.execute(
            """
            SELECT id, title_exact, artist_exact, album_exact
            FROM tracks WHERE generation_id = ?
            ORDER BY COALESCE(all_songs_position, 9223372036854775807), id
            """,
            (self._generation_id(),),
        ).fetchall()
        for row in rows:
            key = entry_key(
                "track", row["title_exact"], row["artist_exact"],
                row["album_exact"],
            )
            index.setdefault(("track", key), []).append(int(row["id"]))
        self._name_index = index
        return index

    def playlist_selection(self, track_ids, album_id):
        """Resolve selections and their same-name alternatives in one generation."""
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            ids = list(track_ids)
            if album_id is not None:
                ids.extend(item["id"] for item in self.album(album_id)["tracks"])
            keys = []
            for start in range(0, len(ids), 500):
                batch = ids[start:start + 500]
                rows = self._query.tracks_by_ids(batch)
                if len(rows) != len(batch):
                    raise CachedLibraryNotFound("track not found")
                keys.extend(("track", entry_key("track", t.title, t.artist, t.album))
                            for t in rows)
            found = self.resolve_names(dict.fromkeys(keys), for_playlist=True)
            self._check_generation(generation)
            return [(item_id, found[key]) for item_id, key in zip(ids, keys)]

    def resolve_names(self, wanted, *, for_playlist=False) -> dict:
        """Map ``(kind, key)`` pairs to summaries of the matching entries."""
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            index = self._build_name_index()
            ids = {
                item: index[item] for item in wanted if item in index
            }
            track_ids = [
                value for (kind, _), values in ids.items()
                if kind == "track" for value in values
            ]
            tracks = {}
            for start in range(0, len(track_ids), 500):
                for track in self._query.tracks_by_ids(
                    track_ids[start:start + 500],
                ):
                    summary = self._track_summary(track)
                    if for_playlist:
                        # Keep private matching data separate from API summaries.
                        identity = Recording.from_track(track, self._stats.fingerprint)
                        tracks[track.id] = (summary, identity)
                    else:
                        tracks[track.id] = summary
            found = {}
            for (kind, key), values in ids.items():
                if kind == "album":
                    items = [
                        self._album_summary(self._query.album(value))
                        for value in values
                    ]
                elif kind == "artist":
                    items = [
                        self._artist_summary(self._query.artist(value))
                        for value in values
                    ]
                else:
                    items = [tracks[value] for value in values]
                found[(kind, key)] = items
            self._check_generation(generation)
            return found

    def favourite_names(self, kind: str, item_id: int):
        """``(name, artist, album)`` to save for one catalogue entry."""
        with self._lock:
            self._ensure_generation()
            if kind == "album":
                album = self._query.album(item_id)
                artist = self._album_display_map().get(album.id, {}).get("artist")
                return album.name, artist, None
            if kind == "artist":
                return self._query.artist(item_id).name, None, None
            if kind == "track":
                tracks = self._query.tracks_by_ids([item_id])
                if not tracks:
                    raise CachedLibraryNotFound("track not found")
                return tracks[0].title, tracks[0].artist, tracks[0].album
            raise ValueError("kind must be 'album', 'artist' or 'track'")

    def album_summary(self, album_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            return self._album_summary(self._query.album(album_id))

    # --- artwork -------------------------------------------------------

    def _identity_for(self, album):
        if album.ambiguous_name:
            return None
        if album.id in self._identity_cache:
            return self._identity_cache[album.id]
        try:
            identity = self._query.album_identity(album.id)
        except LibraryNotFoundError:
            identity = None
        self._identity_cache[album.id] = identity
        return identity

    def album_identity_key(self, album_id: int):
        """Return the conservative artwork identity key for one album."""
        with self._lock:
            self._ensure_generation()
            album = self._query.album(album_id)
            identity = self._identity_for(album)
            return identity.key if identity is not None else None

    def invalidate_artwork_cache(self, album_id=None):
        """Drop cached asset/coverage data after an artwork write."""
        with self._lock:
            if album_id is None:
                self._artwork_cache.clear()
            else:
                self._artwork_cache.pop(album_id, None)
            self._coverage_cache = None

    def reload_artwork(self):
        """Reopen the read-only artwork store after external writes."""
        with self._lock:
            if self._artwork is not None:
                try:
                    self._artwork.close()
                except Exception:
                    pass
                self._artwork = None
            self._artwork_error = None
            self._artwork_cache.clear()
            self._coverage_cache = None
            self._open_artwork()

    def _asset_for_album(self, album):
        if self._artwork is None:
            return None
        if album.id in self._artwork_cache:
            return self._artwork_cache[album.id]
        identity = self._identity_for(album)
        asset = None
        if identity is not None:
            try:
                asset = self._artwork.get_album_artwork(
                    device_profile_key=self._profile_key,
                    album_name_exact=album.name,
                    album_identity=identity.key,
                )
            except ArtworkError:
                asset = None
        self._artwork_cache[album.id] = asset
        return asset

    def _artwork_ref(self, album) -> dict:
        asset = self._asset_for_album(album)
        if asset is None:
            return {
                "available": False,
                "thumbnail_url": None,
                "sha256": None,
                "width": None,
                "height": None,
            }
        return {
            "available": True,
            "thumbnail_url": f"/v1/local/artwork/{album.id}",
            "sha256": asset.sha256,
            "width": asset.thumbnail_width,
            "height": asset.thumbnail_height,
        }

    def artwork_thumbnail(self, album_id: int):
        """Return ``(bytes, media_type, sha256)`` for a cached thumbnail."""
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            album = self._query.album(album_id)
            asset = self._asset_for_album(album)
            if asset is None or asset.thumbnail_path is None:
                raise CachedLibraryNotFound(
                    "no cached thumbnail is available for this album"
                )
            try:
                data = self._artwork.read_asset_bytes(asset, thumbnail=True)
            except ArtworkError as exc:
                raise CachedLibraryNotFound(
                    f"cached thumbnail is unavailable: {exc}"
                ) from exc
            self._check_generation(generation)
            return (
                data,
                asset.thumbnail_media_type or "image/png",
                asset.thumbnail_sha256,
            )

    # --- summaries -----------------------------------------------------

    def _album_summary(self, album) -> dict:
        display = self._album_display_map().get(album.id, {})
        return {
            "id": album.id,
            "name": album.name,
            "artist": display.get("artist"),
            "track_count": display.get(
                "track_count", album.device_count or 0,
            ),
            "duration_ms": display.get("duration_ms"),
            "ambiguous": bool(album.ambiguous_name),
            "artwork": self._artwork_ref(album),
            "genre_groups": self._album_group_map().get(album.id, []),
        }

    def _artist_summary(self, artist) -> dict:
        display = self._artist_display_map().get(artist.id, {})
        return {
            "id": artist.id,
            "name": artist.name,
            "track_count": display.get(
                "track_count", artist.device_count or 0,
            ),
            "album_count": display.get("album_count", 0),
            "ambiguous": bool(artist.ambiguous_name),
        }

    def _genre_summary(self, genre) -> dict:
        display = self._genre_display_map().get(genre.id, {})
        return {
            "id": genre.id,
            "name": genre.name,
            "track_count": display.get(
                "track_count", genre.device_count or 0,
            ),
            "album_count": display.get("album_count", 0),
            "ambiguous": bool(genre.ambiguous_name),
        }

    def _learned_details(self, track) -> dict:
        if self._song_details is None:
            return {}
        key = entry_key("track", track.title, track.artist, track.album)
        if not self._song_details.has(key):
            return {}
        same_name = self._build_name_index().get(("track", key), ())
        return self._song_details.lookup(
            key, track.device_track_id, only_copy=len(same_name) == 1,
        )

    def _track_summary(self, track) -> dict:
        summary = {
            "id": track.id,
            "generation_id": self._stats.generation_id,
            "device_profile_key": self._stats.device_profile_key,
            "device_track_id": track.device_track_id,
            "album_id": track.album_id,
            "artist_id": track.artist_id,
            "title": track.title,
            "artist": track.artist,
            "album": track.album,
            "genre": track.genre,
            "album_artist": track.album_artist,
            "duration_ms": track.duration_ms,
            "track_number": track.track_number,
            "disc_number": track.disc_number,
            "sample_rate_hz": track.sample_rate_hz,
            "bit_depth": track.bit_depth,
            "bit_rate_kbps": track.bit_rate_kbps,
            "channel_count": track.channel_count,
            "is_sacd": track.is_sacd,
            "is_cue": track.is_cue,
            "is_dsd": track.is_dsd,
            "file_format": track.file_format,
        }
        for name, value in self._learned_details(track).items():
            if summary[name] is None:
                summary[name] = value
        return summary

    def selection_preview(self, device_track_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            preview = self._query.selection_preview(device_track_id)
            self._check_generation(generation)
            return {
                "device_profile_key": preview.device_profile_key,
                "generation_id": preview.generation_id,
                "title": preview.title,
                "device_track_id": preview.device_track_id,
                "all_songs_position": preview.all_songs_position,
                "all_songs_total": preview.all_songs_total,
                "verified": preview.verified,
            }

    def queue_tracks(self, device_track_ids):
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            rows = self._query.queue_tracks(device_track_ids)
            result = {key: (self._track_summary(track), asdict(preview))
                      for key, (track, preview) in rows.items()}
            self._check_generation(generation)
            return result

    def track_by_device_id(self, device_track_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            track = self._query.track_by_device_id(device_track_id)
            self._check_generation(generation)
            return self._track_summary(track)

    # --- public queries ------------------------------------------------

    def albums(self, *, limit: int = 100, offset: int = 0,
               sort: str = "name", search: Optional[str] = None) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            if sort not in ("name", "catalogue"):
                raise ValueError("sort must be 'name' or 'catalogue'")
            if search:
                page = self._query.search_albums(
                    search, limit=MAX_PAGE, offset=0,
                )
                items = list(page.items)
            else:
                items = list(self._all_albums())
            if sort == "name":
                items.sort(key=lambda item: (
                    item.name_normalized or item.name.casefold(),
                    item.name, item.id,
                ))
            total = len(items)
            window = items[offset:offset + limit]
            self._check_generation(generation)
            return {
                "items": [self._album_summary(item) for item in window],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    def album(self, album_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            album = self._query.album(album_id)
            if album.ambiguous_name:
                # The SR11 cannot say which of the albums with this name a
                # track belongs to, so show everything it lists under it.
                tracks = self._named_album_tracks(album.name)
            else:
                tracks = self._album_tracks(album_id)
            device_order = self._album_device_order(
                album.name, {track.id for track in tracks},
            )
            if device_order is not None:
                # The SR11's own album order (what Play Album plays). Used
                # whenever it covers exactly this album's tracks, because
                # many libraries carry no track numbers.
                tracks.sort(key=lambda track: device_order[track.id])
            else:
                tracks.sort(key=lambda track: (
                    track.disc_number or 0,
                    track.track_number or 0,
                    track.title_normalized or track.title.casefold(),
                    track.id,
                ))
            items = [self._track_summary(track) for track in tracks]
            lengths = [item["duration_ms"] for item in items]
            self._check_generation(generation)
            return {
                "album": self._album_summary(album),
                "tracks": items,
                # Only a complete total; songs never played have no length.
                "total_duration_ms": (
                    sum(lengths) if lengths and None not in lengths else None
                ),
            }

    def album_context_tracks(self, album_name: str, *, limit: int = 10000):
        """Return the verified album-context order and ambiguity flag.

        The display track list is sorted for presentation; the device's
        album-context order comes from ``track_positions`` and is the
        authoritative order for native album playback.
        """
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            items = []
            offset = 0
            ambiguous = False
            while True:
                page = self._query.context_tracks(
                    "album_tracks", album_name, limit=1000, offset=offset,
                )
                items.extend(page.items)
                ambiguous = ambiguous or bool(page.ambiguous)
                offset += len(page.items)
                if not page.has_more:
                    break
            self._check_generation(generation)
            return [self._track_summary(item) for item in items], ambiguous

    def _album_device_order(self, album_name: str, track_ids):
        """Map track id to the device's album-context position, or None.

        Returns None when the context is ambiguous (duplicate album names),
        missing, or does not contain exactly this album's tracks once each.
        """
        if not album_name or not track_ids:
            return None
        items = []
        offset = 0
        while True:
            page = self._query.context_tracks(
                "album_tracks", album_name, limit=1000, offset=offset,
            )
            if page.ambiguous:
                return None
            items.extend(page.items)
            offset += len(page.items)
            if not page.has_more or not page.items:
                break
        ids = [item.id for item in items]
        if len(ids) != len(set(ids)) or set(ids) != set(track_ids):
            return None
        return {track_id: index for index, track_id in enumerate(ids)}

    def _named_album_tracks(self, album_name: str):
        items = []
        while True:
            page = self._query.context_tracks(
                "album_tracks", album_name, limit=MAX_PAGE, offset=len(items),
            )
            items.extend(page.items)
            if not page.has_more or not page.items:
                return items

    def _album_tracks(self, album_id: int):
        items = []
        offset = 0
        while True:
            page = self._query.album_tracks(
                album_id, limit=MAX_PAGE, offset=offset,
            )
            items.extend(page.items)
            offset += len(page.items)
            if not page.has_more:
                break
        return items

    def artists(self, *, limit: int = 100, offset: int = 0,
                sort: str = "name", search: Optional[str] = None) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            if sort not in ("name", "catalogue"):
                raise ValueError("sort must be 'name' or 'catalogue'")
            if search:
                page = self._query.search_artists(
                    search, limit=MAX_PAGE, offset=0,
                )
                items = list(page.items)
            else:
                items = list(self._all_artists())
            if sort == "name":
                items.sort(key=lambda item: (
                    item.name_normalized or item.name.casefold(),
                    item.name, item.id,
                ))
            total = len(items)
            window = items[offset:offset + limit]
            self._check_generation(generation)
            return {
                "items": [self._artist_summary(item) for item in window],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    def artist(self, artist_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            artist = self._query.artist(artist_id)
            album_ids = self._album_ids_for("artist_id", artist_id)
            albums = []
            for album_id in album_ids:
                try:
                    album = self._query.album(album_id)
                except LibraryNotFoundError:
                    continue
                albums.append(self._album_summary(album))
            albums.sort(key=lambda item: (
                item["name"].casefold(), item["name"], item["id"],
            ))
            page = self._query.artist_tracks(
                artist_id, limit=MAX_PAGE, offset=0,
            )
            self._check_generation(generation)
            return {
                "artist": self._artist_summary(artist),
                "albums": albums,
                "tracks": [
                    self._track_summary(track) for track in page.items
                ],
                "tracks_total": page.total,
            }

    def genres(self, *, limit: int = 100, offset: int = 0,
               sort: str = "name", search: Optional[str] = None) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            if sort not in ("name", "catalogue"):
                raise ValueError("sort must be 'name' or 'catalogue'")
            if search:
                page = self._query.search_genres(
                    search, limit=MAX_PAGE, offset=0,
                )
                items = list(page.items)
            else:
                items = list(self._all_genres())
            if sort == "name":
                items.sort(key=lambda item: (
                    item.name_normalized or item.name.casefold(),
                    item.name, item.id,
                ))
            total = len(items)
            window = items[offset:offset + limit]
            self._check_generation(generation)
            return {
                "items": [self._genre_summary(item) for item in window],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    def genre(self, genre_id: int) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            genre = self._query.genre(genre_id)
            album_ids = self._album_ids_for("genre_id", genre_id)
            albums = []
            for album_id in album_ids:
                try:
                    album = self._query.album(album_id)
                except LibraryNotFoundError:
                    continue
                albums.append(self._album_summary(album))
            albums.sort(key=lambda item: (
                item["name"].casefold(), item["name"], item["id"],
            ))
            page = self._query.genre_tracks(
                genre_id, limit=MAX_PAGE, offset=0,
            )
            self._check_generation(generation)
            return {
                "genre": self._genre_summary(genre),
                "albums": albums,
                "tracks": [
                    self._track_summary(track) for track in page.items
                ],
                "tracks_total": page.total,
            }

    def _album_ids_for(self, column: str, entity_id: int):
        if column not in ("artist_id", "genre_id"):
            raise ValueError("unsupported entity filter")
        rows = self._store.connection.execute(
            f"""
            SELECT DISTINCT album_id
            FROM tracks
            WHERE generation_id = ? AND {column} = ?
              AND album_id IS NOT NULL
            ORDER BY album_id
            """,
            (self._generation_id(), entity_id),
        ).fetchall()
        return [int(row["album_id"]) for row in rows]

    def tracks(self, *, limit: int = 200, offset: int = 0,
               sort: str = "title", search: Optional[str] = None,
               album_id: Optional[int] = None,
               artist_id: Optional[int] = None,
               genre_id: Optional[int] = None) -> dict:
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            if sort not in ("title", "catalogue"):
                raise ValueError("sort must be 'title' or 'catalogue'")
            if search:
                page = self._query.search_tracks(
                    search, limit=limit, offset=offset,
                )
            else:
                page = self._query.tracks(
                    limit=limit, offset=offset,
                    album_id=album_id, artist_id=artist_id,
                    genre_id=genre_id, order=sort,
                )
            self._check_generation(generation)
            return {
                "items": [
                    self._track_summary(track) for track in page.items
                ],
                "total": page.total,
                "limit": page.limit,
                "offset": page.offset,
            }

    def _search_tracks(self):
        """Use the same stable order for native search and the reference path."""
        return self._store.connection.execute(
            """
            SELECT id, album_id, title_exact, artist_exact,
                   album_artist_exact, album_exact
            FROM tracks WHERE generation_id = ?
            ORDER BY COALESCE(all_songs_position, 9223372036854775807), id
            """,
            (self._generation_id(),),
        )

    def _build_search_index(self):
        """Folded names for the current generation, built once and reused."""
        if self._search_index is not None:
            return self._search_index
        folded = {}

        def fold(value):
            if value not in folded:
                folded[value] = FoldedText.of(value)
            return folded[value]

        rows = self._search_tracks()
        tracks = []
        album_artists = {}
        for row in rows:
            artists = {
                name: None for name in (
                    row["artist_exact"], row["album_artist_exact"],
                ) if name
            }
            if row["album_id"] is not None:
                album_artists.setdefault(
                    int(row["album_id"]), {},
                ).update(artists)
            related = tuple(fold(name) for name in artists)
            if row["album_exact"]:
                related += (fold(row["album_exact"]),)
            tracks.append((int(row["id"]), fold(row["title_exact"]), related))
        display = self._album_display_map()
        albums = []
        for album in self._all_albums():
            names = album_artists.get(album.id, {})
            main = display.get(album.id, {}).get("artist")
            if main not in names:
                main = None  # the "Various Artists" label is not a tag
            others = [name for name in names if name != main]
            albums.append((
                album, fold(album.name), fold(main) if main else None,
                tuple(fold(name) for name in others),
            ))
        self._search_index = {
            "tracks": tuple(tracks),
            "albums": tuple(albums),
            "artists": tuple(
                (item, fold(item.name)) for item in self._all_artists()
            ),
            "genres": tuple(
                (item, fold(item.name)) for item in self._all_genres()
            ),
        }
        return self._search_index

    @staticmethod
    def _album_rank(query, name, main, others):
        rank = query.rank(name, (main,) if main else ())
        if rank is not None:
            return rank
        # Albums where the artist only appears on some tracks come last. Each
        # artist is tried alone, so words cannot be gathered from two people.
        ranks = [
            value for value in (query.rank(name, (other,)) for other in others)
            if value is not None
        ]
        return min(ranks) + RELATED if ranks else None

    def search(self, query: str, *, limit: int = 20, offset: int = 0,
               scope: str = "all") -> dict:
        """Forgiving, ranked search; see :mod:`streamsr11.library_search`.

        Every group is always present.  With a narrower ``scope`` the other
        groups are empty and their totals are zero.
        """
        if scope not in SEARCH_SCOPES:
            raise ValueError("unsupported search scope")
        # Same length, NUL and blank-text rules as the literal searches.
        LibraryQuery._normalize_query(query)
        LibraryQuery._validate_page(limit, offset)
        with self._lock:
            self._ensure_generation()
            generation = self._stats.generation_id
            parsed = SearchQuery(query)
            window = slice(offset, offset + limit)
            native = None
            if self._rust_search:
                from .rust_search import Ranker, fallback_reason
                try:
                    if self._ranker is None:
                        self._ranker = Ranker(
                            self._all_albums(), self._all_artists(), self._all_genres(),
                            self._album_display_map(), self._search_tracks(),
                        )
                    native = self._ranker.search(parsed, scope, offset, limit)
                except (OSError, ValueError) as exc:
                    # Discard the whole reply. Never combine pages from different engines.
                    stderr = self._ranker.close() if self._ranker is not None else ""
                    self._ranker = None
                    self._rust_search = False
                    cause = fallback_reason(exc, stderr)
                    logging.getLogger(__name__).warning(
                        "Rust search unavailable (%s). Using Python for this library session.",
                        cause,
                    )

            if native is None:
                index = self._build_search_index()

            def ranked(kind, rank):
                """Matches best first, then by name, then library order."""
                if native is not None:
                    return native[kind]
                if scope not in ("all", kind):
                    return 0, []
                found = []
                for position, entry in enumerate(index[kind]):
                    value = rank(entry)
                    if value is not None:
                        found.append((
                            value, entry[1].without_article, position, entry[0],
                        ))
                found.sort(key=lambda item: item[:3])
                return len(found), [item[3] for item in found[window]]

            albums_total, albums = ranked(
                "albums", lambda entry: self._album_rank(parsed, *entry[1:]),
            )
            artists_total, artists = ranked("artists", lambda entry: parsed.rank(entry[1]))
            genres_total, genres = ranked("genres", lambda entry: parsed.rank(entry[1]))
            tracks_total, tracks = ranked(
                "tracks", lambda entry: parsed.rank(entry[1], entry[2]),
            )
            result = {
                "query": query,
                "albums": [self._album_summary(item) for item in albums],
                "artists": [
                    self._artist_summary(item) for item in artists
                ],
                "genres": [self._genre_summary(item) for item in genres],
                "tracks": [
                    self._track_summary(item)
                    for item in self._query.tracks_by_ids(tracks)
                ],
                "totals": {
                    "albums": albums_total,
                    "artists": artists_total,
                    "genres": genres_total,
                    "tracks": tracks_total,
                },
            }
            self._check_generation(generation)
            return result
