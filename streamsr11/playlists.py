"""The owner's saved playlists, kept only on this Mac.

Playlists live in their own SQLite file next to favourites.  Catalogue ids
change when the library is scanned again, so each song is kept by its title,
artist, album and recording details, and matched to the current catalogue when
a playlist is shown.  A song that is not in the current library is kept for
when it returns.  Nothing here sends a device command: playing a playlist uses
the queue's own replace and play steps.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import threading
from typing import Callable, Optional

from .user_library import entry_key


SCHEMA_VERSION = 1
MAX_NAME = 200
MAX_PLAYLISTS = 1000
# Queueing a much longer list would keep the SR11 busy for a long time.
MAX_SONGS = 2000


class PlaylistError(RuntimeError):
    """Playlists could not be read or saved."""


class PlaylistNotFound(LookupError):
    """No playlist, or no song in it, has that id."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def clean_name(name) -> str:
    if not isinstance(name, str):
        raise ValueError("a playlist needs a name")
    name = " ".join(name.split())
    if not name:
        raise ValueError("a playlist needs a name")
    if len(name) > MAX_NAME:
        raise ValueError(f"a playlist name can have at most {MAX_NAME} letters")
    return name


@dataclass(frozen=True)
class Recording:
    fingerprint: Optional[str]
    device_track_id: int
    disc: Optional[int]
    number: Optional[int]
    duration: Optional[int]
    path_hash: Optional[str]
    snapshot_only: bool = False

    @classmethod
    def from_track(cls, track, fingerprint):
        # Use scanned metadata, not details learned later during playback.
        path_hash = (hashlib.sha256(track.file_path.encode()).hexdigest()
                     if track.file_path else None)
        return cls(fingerprint, track.device_track_id, track.disc_number,
                   track.track_number, track.duration_ms, path_hash)

    def matches(self, other):
        # Never substitute a different take just because it is now the only one.
        return all(saved is None or saved == current for saved, current in (
            (self.disc, other.disc), (self.number, other.number),
            (self.duration, other.duration), (self.path_hash, other.path_hash),
        ))


@dataclass(frozen=True)
class SavedSong:
    entry: int
    title: str
    artist: Optional[str]
    album: Optional[str]
    recording: Optional[Recording] = None

    def resolve(self, candidates):
        saved = self.recording
        if saved is None:  # Build 16 stored names only.
            return candidates[0][0] if len(candidates) == 1 else None
        matches = []
        for summary, current in candidates:
            if not saved.matches(current):
                continue
            if saved.fingerprint and saved.fingerprint == current.fingerprint:
                if saved.device_track_id == current.device_track_id:
                    return summary
            elif not saved.snapshot_only:
                matches.append(summary)
        return matches[0] if len(matches) == 1 else None

    @property
    def key(self) -> tuple:
        return entry_key("track", self.title, self.artist, self.album)


class PlaylistStore:
    """Small SQLite store: playlists and the songs in them, in order."""

    def __init__(self, path, *, clock: Callable[[], str] = _now_iso):
        self.path = Path(path).expanduser()
        self._clock = clock
        self._lock = threading.RLock()
        self._connection: Optional[sqlite3.Connection] = None

    def open(self) -> "PlaylistStore":
        with self._lock:
            if self._connection is not None:
                return self
            connection = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(
                    str(self.path), isolation_level=None,
                    check_same_thread=False,
                )
                connection.row_factory = sqlite3.Row
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise PlaylistError(
                        "playlists were saved by a newer Stream SR11 version"
                    )
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("PRAGMA foreign_keys = ON")
                connection.executescript(
                    f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS playlists (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS playlist_songs (
                        entry INTEGER PRIMARY KEY AUTOINCREMENT,
                        playlist_id INTEGER NOT NULL
                            REFERENCES playlists(id) ON DELETE CASCADE,
                        position INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        artist TEXT,
                        album TEXT
                    );
                    -- Optional child rows keep the original v1 store readable
                    -- by older builds and preserve existing entry ids and order.
                    CREATE TABLE IF NOT EXISTS playlist_recordings (
                        entry INTEGER PRIMARY KEY REFERENCES playlist_songs(entry)
                            ON DELETE CASCADE,
                        fingerprint TEXT, device_track_id INTEGER NOT NULL,
                        disc INTEGER, number INTEGER, duration INTEGER,
                        path_hash TEXT, snapshot_only INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS playlist_songs_order
                        ON playlist_songs(playlist_id, position);
                    PRAGMA user_version = {SCHEMA_VERSION};
                    COMMIT;
                    """
                )
            except (OSError, sqlite3.Error) as exc:
                if connection is not None:
                    connection.close()
                raise PlaylistError(f"playlists are unavailable: {exc}") from exc
            except PlaylistError:
                connection.close()
                raise
            self._connection = connection
            return self

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def _execute(self, sql, values=()):
        with self._lock:
            if self._connection is None:
                raise PlaylistError("playlists are closed")
            try:
                return self._connection.execute(sql, values).fetchall()
            except sqlite3.Error as exc:
                raise PlaylistError(f"playlists are unavailable: {exc}") from exc

    def _change(self, steps):
        """Runs ``steps(execute)`` as one transaction."""
        with self._lock:
            if self._connection is None:
                raise PlaylistError("playlists are closed")
            connection = self._connection
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    result = steps(lambda sql, values=(): connection.execute(
                        sql, values).fetchall())
                except BaseException:
                    connection.execute("ROLLBACK")
                    raise
                connection.execute("COMMIT")
                return result
            except sqlite3.Error as exc:
                raise PlaylistError(f"playlists are unavailable: {exc}") from exc

    # --- playlists -----------------------------------------------------

    def playlists(self) -> list:
        """By name."""
        return [
            dict(row) for row in self._execute(
                """
                SELECT p.id, p.name, p.created_at, p.updated_at,
                       COUNT(s.entry) AS count
                FROM playlists p LEFT JOIN playlist_songs s
                    ON s.playlist_id = p.id
                GROUP BY p.id
                ORDER BY p.name COLLATE NOCASE, p.id
                """
            )
        ]

    def playlist(self, playlist_id: int) -> dict:
        rows = self._execute(
            "SELECT id, name, created_at, updated_at FROM playlists WHERE id = ?",
            (playlist_id,),
        )
        if not rows:
            raise PlaylistNotFound("this playlist no longer exists")
        return dict(rows[0])

    def create(self, name: str) -> int:
        name = clean_name(name)

        def steps(execute):
            count = execute("SELECT COUNT(*) FROM playlists")[0][0]
            if count >= MAX_PLAYLISTS:
                raise ValueError(f"there can be at most {MAX_PLAYLISTS} playlists")
            now = self._clock()
            execute(
                "INSERT INTO playlists(name, created_at, updated_at) "
                "VALUES (?, ?, ?)", (name, now, now),
            )
            return execute("SELECT last_insert_rowid()")[0][0]

        return self._change(steps)

    def rename(self, playlist_id: int, name: str) -> None:
        name = clean_name(name)
        self.playlist(playlist_id)
        self._execute(
            "UPDATE playlists SET name = ?, updated_at = ? WHERE id = ?",
            (name, self._clock(), playlist_id),
        )

    def delete(self, playlist_id: int) -> None:
        self.playlist(playlist_id)
        self._execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    # --- songs ---------------------------------------------------------

    def songs(self, playlist_id: int) -> list:
        return [
            SavedSong(row["entry"], row["title"], row["artist"], row["album"],
                      Recording(row["fingerprint"], row["device_track_id"], row["disc"],
                                row["number"], row["duration"], row["path_hash"],
                                bool(row["snapshot_only"]))
                      if row["device_track_id"] is not None else None)
            for row in self._execute(
                "SELECT s.entry, s.title, s.artist, s.album, r.fingerprint, "
                "r.device_track_id, r.disc, r.number, r.duration, r.path_hash, r.snapshot_only "
                "FROM playlist_songs s LEFT JOIN playlist_recordings r USING(entry) "
                "WHERE s.playlist_id = ? ORDER BY s.position, s.entry",
                (playlist_id,),
            )
        ]

    def add(self, playlist_id: int, songs) -> int:
        """Adds selected recordings at the end; returns the count."""
        songs = list(songs)
        if any(not song.title for song in songs):
            raise ValueError("a song needs a title")
        self.playlist(playlist_id)

        def steps(execute):
            rows = execute(
                "SELECT COUNT(*), COALESCE(MAX(position) + 1, 0) "
                "FROM playlist_songs WHERE playlist_id = ?", (playlist_id,),
            )
            count, start = rows[0][0], rows[0][1]
            if count + len(songs) > MAX_SONGS:
                raise ValueError(
                    f"a playlist can hold at most {MAX_SONGS:,} songs"
                )
            for offset, song in enumerate(songs):
                execute(
                    "INSERT INTO playlist_songs("
                    "playlist_id, position, title, artist, album) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (playlist_id, start + offset, song.title, song.artist, song.album),
                )
                r = song.recording
                if r is not None:
                    execute(
                        "INSERT INTO playlist_recordings(entry, fingerprint, device_track_id, "
                        "disc, number, duration, path_hash, snapshot_only) "
                        "VALUES (last_insert_rowid(), ?, ?, ?, ?, ?, ?, ?)",
                        (r.fingerprint, r.device_track_id, r.disc, r.number, r.duration,
                         r.path_hash, r.snapshot_only),
                    )
            self._touch(execute, playlist_id)
            return count + len(songs)

        return self._change(steps)

    def remove(self, playlist_id: int, entry: int) -> None:
        def steps(execute):
            found = execute(
                "SELECT 1 FROM playlist_songs WHERE playlist_id = ? AND entry = ?",
                (playlist_id, entry),
            )
            if not found:
                raise PlaylistNotFound("this song is no longer in the playlist")
            execute("DELETE FROM playlist_songs WHERE entry = ?", (entry,))
            self._touch(execute, playlist_id)

        self._change(steps)

    def move(self, playlist_id: int, entry: int, index: int) -> None:
        """Puts one song at ``index`` of the list as it is after taking it out."""
        def steps(execute):
            order = [row[0] for row in execute(
                "SELECT entry FROM playlist_songs WHERE playlist_id = ? "
                "ORDER BY position, entry", (playlist_id,),
            )]
            if entry not in order:
                raise PlaylistNotFound("this song is no longer in the playlist")
            order.remove(entry)
            order.insert(max(0, min(index, len(order))), entry)
            for position, item in enumerate(order):
                execute(
                    "UPDATE playlist_songs SET position = ? WHERE entry = ?",
                    (position, item),
                )
            self._touch(execute, playlist_id)

        self._change(steps)

    def _touch(self, execute, playlist_id):
        execute(
            "UPDATE playlists SET updated_at = ? WHERE id = ?",
            (self._clock(), playlist_id),
        )


class Playlists:
    """Playlists matched to the current catalogue."""

    def __init__(self, *, library, store: PlaylistStore):
        self.library = library
        self.store = store

    def close(self) -> None:
        self.store.close()

    def summaries(self) -> dict:
        return {"playlists": self.store.playlists()}

    def detail(self, playlist_id: int) -> dict:
        playlist = self.store.playlist(playlist_id)
        saved = self.store.songs(playlist_id)
        found = self.library.resolve_names(
            {("track", song.key): None for song in saved}, for_playlist=True,
        ) if saved else {}
        songs = []
        for song in saved:
            matches = found.get(("track", song.key), [])
            songs.append({
                "entry": song.entry,
                "title": song.title,
                "artist": song.artist,
                "album": song.album,
                "track": song.resolve(matches),
            })
        playlist["songs"] = songs
        playlist["count"] = len(songs)
        playlist["missing_count"] = sum(1 for song in songs if song["track"] is None)
        return playlist

    def create(self, name: str, track_ids=(), album_id=None) -> dict:
        songs = self._songs(track_ids, album_id)
        playlist_id = self.store.create(name)
        if songs:
            try:
                self.store.add(playlist_id, songs)
            except Exception:
                self.store.delete(playlist_id)
                raise
        return self.detail(playlist_id)

    def rename(self, playlist_id: int, name: str) -> dict:
        self.store.rename(playlist_id, name)
        return self.detail(playlist_id)

    def delete(self, playlist_id: int) -> dict:
        self.store.delete(playlist_id)
        return self.summaries()

    def add(self, playlist_id: int, track_ids=(), album_id=None) -> dict:
        songs = self._songs(track_ids, album_id)
        if not songs:
            raise ValueError("there are no songs to add")
        self.store.add(playlist_id, songs)
        return self.detail(playlist_id)

    def remove(self, playlist_id: int, entry: int) -> dict:
        self.store.remove(playlist_id, entry)
        return self.detail(playlist_id)

    def move(self, playlist_id: int, entry: int, index: int) -> dict:
        self.store.move(playlist_id, entry, index)
        return self.detail(playlist_id)

    def _songs(self, track_ids, album_id) -> list:
        if not track_ids and album_id is None:
            return []
        songs = []
        for selected, candidates in self.library.playlist_selection(track_ids, album_id):
            track, identity = next(pair for pair in candidates if pair[0]["id"] == selected)
            # If two copies are identical even by metadata, only the original
            # catalogue can tell us which device id the listener chose.
            if any(other["id"] != selected and identity.matches(recording)
                   for other, recording in candidates):
                identity = replace(identity, snapshot_only=True)
            songs.append(SavedSong(0, track["title"], track["artist"], track["album"],
                                   identity))
        return songs
