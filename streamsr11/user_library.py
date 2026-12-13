"""Owner's favourites and play history, kept only on this Mac.

Both live in their own SQLite file next to the catalogue.  Catalogue ids change
when the library is refreshed, so entries are stored by name and matched to the
current catalogue when they are shown.  Nothing here sends a device command,
writes to the SR11 or touches the catalogue, artwork or command journal.

The command journal records which command was confirmed but not which song
played, so the history comes from :class:`PlayRecorder`: it reads the
now-playing information the running service already has and notes a song once it
has really been playing for a while.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Callable, Optional
import unicodedata


# DLNA favourites live in a table of their own that older versions ignore,
# so adding it leaves the version, and the favourites before it, as they were.
SCHEMA_VERSION = 1
KINDS = ("album", "artist", "track")
DLNA_KINDS = ("album", "track")
# Names chosen by a DLNA server can be long paths.
DLNA_TEXT_LIMIT = 8192

# A song counts as played after this much listening, or half of a short song.
LISTEN_MS = 30_000
# Larger jumps between two looks are seeks or a sleeping Mac, not listening.
MAX_STEP_MS = 10_000
# A position back below this, after the song was counted, is a new play.
RESTART_MS = 5_000


class UserLibraryError(RuntimeError):
    """Favourites or play history could not be read or saved."""


def fold_name(value: Optional[str]) -> str:
    return unicodedata.normalize("NFC", value or "").casefold().strip()


def entry_key(kind: str, name: str, artist: Optional[str] = None,
              album: Optional[str] = None) -> tuple:
    """Name-based identity that survives a catalogue refresh."""
    if kind == "artist":
        return (fold_name(name),)
    if kind == "album":
        return (fold_name(name), fold_name(artist))
    if kind == "track":
        return (fold_name(name), fold_name(artist), fold_name(album))
    raise ValueError("kind must be 'album', 'artist' or 'track'")


@dataclass(frozen=True)
class Favourite:
    kind: str
    name: str
    artist: Optional[str]
    album: Optional[str]
    created_at: str

    @property
    def key(self) -> tuple:
        return entry_key(self.kind, self.name, self.artist, self.album)


@dataclass(frozen=True)
class Play:
    id: int
    played_at: str
    title: str
    artist: Optional[str]
    album: Optional[str]

    @property
    def key(self) -> tuple:
        return entry_key("track", self.title, self.artist, self.album)


@dataclass(frozen=True)
class DlnaFavourite:
    """A song or album on a DLNA server.

    ``list_id`` is the list a song was hearted in, which is played from it;
    for an album it is the album itself.
    """

    kind: str
    server_id: str
    object_id: str
    list_id: str
    server_name: str
    title: str
    artist: Optional[str] = None
    album: Optional[str] = None
    duration_ms: Optional[int] = None
    created_at: Optional[str] = None

    def __post_init__(self):
        if self.kind not in DLNA_KINDS:
            raise ValueError("kind must be 'album' or 'track'")
        for name in ("server_id", "object_id", "list_id", "server_name",
                     "title"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} is invalid")
        for name in ("server_id", "object_id", "list_id", "server_name",
                     "title", "artist", "album"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str)
                                      or len(value) > DLNA_TEXT_LIMIT):
                raise ValueError(f"{name} is invalid")
        if self.duration_ms is not None and (
                type(self.duration_ms) is not int or self.duration_ms < 0):
            raise ValueError("duration_ms is invalid")

    def public(self) -> dict:
        return {
            "kind": self.kind, "server": self.server_id,
            "id": self.object_id, "list": self.list_id,
            "server_name": self.server_name, "title": self.title,
            "artist": self.artist, "album": self.album,
            "duration_ms": self.duration_ms, "created_at": self.created_at,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class UserLibraryStore:
    """Small SQLite store for favourites and plays."""

    def __init__(self, path, *, clock: Callable[[], str] = _now_iso):
        self.path = Path(path).expanduser()
        self._clock = clock
        self._lock = threading.RLock()
        self._connection: Optional[sqlite3.Connection] = None

    def open(self) -> "UserLibraryStore":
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
                    raise UserLibraryError(
                        "favourites were saved by a newer Stream SR11 version"
                    )
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = FULL")
                connection.executescript(
                    f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS favourites (
                        kind TEXT NOT NULL
                            CHECK(kind IN ('album','artist','track')),
                        name_key TEXT NOT NULL,
                        name TEXT NOT NULL,
                        artist TEXT,
                        album TEXT,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(kind, name_key)
                    );
                    CREATE TABLE IF NOT EXISTS plays (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        played_at TEXT NOT NULL,
                        title TEXT NOT NULL,
                        artist TEXT,
                        album TEXT
                    );
                    CREATE TABLE IF NOT EXISTS dlna_favourites (
                        kind TEXT NOT NULL CHECK(kind IN ('album','track')),
                        server_id TEXT NOT NULL,
                        object_id TEXT NOT NULL,
                        list_id TEXT NOT NULL,
                        server_name TEXT NOT NULL,
                        title TEXT NOT NULL,
                        artist TEXT,
                        album TEXT,
                        duration_ms INTEGER,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(kind, server_id, object_id)
                    );
                    PRAGMA user_version = {SCHEMA_VERSION};
                    COMMIT;
                    """
                )
            except (OSError, sqlite3.Error) as exc:
                if connection is not None:
                    connection.close()
                raise UserLibraryError(
                    f"favourites and history are unavailable: {exc}"
                ) from exc
            except UserLibraryError:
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
                raise UserLibraryError("favourites and history are closed")
            try:
                return self._connection.execute(sql, values).fetchall()
            except sqlite3.Error as exc:
                raise UserLibraryError(
                    f"favourites and history are unavailable: {exc}"
                ) from exc

    # --- favourites ----------------------------------------------------

    def set_favourite(self, kind: str, name: str, *,
                      artist: Optional[str] = None,
                      album: Optional[str] = None,
                      favourite: bool = True) -> None:
        key = json.dumps(
            entry_key(kind, name, artist, album), ensure_ascii=False,
        )
        if favourite:
            self._execute(
                """
                INSERT INTO favourites(
                    kind, name_key, name, artist, album, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(kind, name_key) DO NOTHING
                """,
                (kind, key, name, artist, album, self._clock()),
            )
        else:
            self._execute(
                "DELETE FROM favourites WHERE kind = ? AND name_key = ?",
                (kind, key),
            )

    def favourites(self) -> list:
        """Newest first."""
        return [
            Favourite(
                row["kind"], row["name"], row["artist"], row["album"],
                row["created_at"],
            )
            for row in self._execute(
                "SELECT * FROM favourites ORDER BY created_at DESC, rowid DESC"
            )
        ]

    # --- DLNA favourites ------------------------------------------------
    #
    # A server names each song and list itself and keeps those names while
    # its own index is unchanged, so a DLNA favourite is the server's id and
    # the song's or list's id there.  It never matches a song on the SR11's
    # drive, whose favourites are kept by name in the table above.

    def set_dlna_favourite(self, favourite: "DlnaFavourite", *,
                           saved: bool = True) -> None:
        if saved:
            self._execute(
                """
                INSERT INTO dlna_favourites(
                    kind, server_id, object_id, list_id, server_name, title,
                    artist, album, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(kind, server_id, object_id) DO NOTHING
                """,
                (favourite.kind, favourite.server_id, favourite.object_id,
                 favourite.list_id, favourite.server_name, favourite.title,
                 favourite.artist, favourite.album, favourite.duration_ms,
                 self._clock()),
            )
        else:
            self._execute(
                "DELETE FROM dlna_favourites "
                "WHERE kind = ? AND server_id = ? AND object_id = ?",
                (favourite.kind, favourite.server_id, favourite.object_id),
            )

    def dlna_favourites(self) -> list:
        """Newest first."""
        return [
            DlnaFavourite(
                row["kind"], row["server_id"], row["object_id"],
                row["list_id"], row["server_name"], row["title"],
                row["artist"], row["album"], row["duration_ms"],
                row["created_at"],
            )
            for row in self._execute(
                "SELECT * FROM dlna_favourites "
                "ORDER BY created_at DESC, rowid DESC"
            )
        ]

    # --- play history --------------------------------------------------

    def add_play(self, title: str, artist: Optional[str],
                 album: Optional[str]) -> None:
        if not title:
            raise ValueError("a play needs a title")
        self._execute(
            "INSERT INTO plays(played_at, title, artist, album) "
            "VALUES (?, ?, ?, ?)",
            (self._clock(), title, artist, album),
        )

    def plays(self, limit: int = 200) -> list:
        """Newest first."""
        return [
            Play(row["id"], row["played_at"], row["title"], row["artist"],
                 row["album"])
            for row in self._execute(
                "SELECT * FROM plays ORDER BY id DESC LIMIT ?", (limit,),
            )
        ]

    def play_count(self) -> int:
        return int(self._execute("SELECT COUNT(*) AS n FROM plays")[0]["n"])

    def clear_plays(self) -> None:
        self._execute("DELETE FROM plays")


class PlayRecorder:
    """Notes songs Stream SR11 sees playing. Reads local state only."""

    def __init__(self, *, controller, library, store: UserLibraryStore,
                 poll_interval: float = 1.0):
        self.controller = controller
        self.library = library
        self.store = store
        self.poll_interval = max(0.2, float(poll_interval))
        self.last_error: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._forget()

    def _forget(self):
        self._track = None
        self._position = None
        self._listened = 0
        self._counted = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="streamsr11-play-history", daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self.observe(self.controller.now_playing())
                self.last_error = None
            except Exception as exc:  # history must never disturb playback
                self.last_error = f"{type(exc).__name__}: {exc}"

    def observe(self, now) -> bool:
        """Take one look at the player; ``True`` when a play was saved."""
        # A dropped connection keeps the song, so reconnecting in the middle
        # of it does not count it twice.
        if not now.connected or now.track_id is None:
            return False
        position = now.progress_ms
        if now.track_id != self._track:
            # The old song's position can still be showing at this moment, so
            # it is read from the next look on.
            self._forget()
            self._track = now.track_id
            return False
        if position is None or now.progress_freshness != "fresh":
            return False
        previous, self._position = self._position, position
        if previous is None:
            return False
        if self._counted and position < RESTART_MS and position < previous:
            self._counted = False
            self._listened = 0
            return False
        step = position - previous
        if now.state != 0 or not 0 < step <= MAX_STEP_MS:
            return False
        self._listened += step
        needed = LISTEN_MS
        if now.duration_ms and now.duration_ms > 0:
            needed = min(needed, now.duration_ms / 2)
        if self._counted or self._listened < needed:
            return False
        title, artist, album = self._names(now)
        if not title:
            return False
        self.store.add_play(title, artist, album)
        self._counted = True
        return True

    def _names(self, now):
        """Catalogue names when they are the same song, else the SR11's."""
        try:
            track = self.library.track_by_device_id(now.track_id)
        except Exception:
            track = None
        if track is not None and (
            not now.title or fold_name(track["title"]) == fold_name(now.title)
        ):
            return track["title"], track["artist"], track["album"]
        return now.title, now.artist, now.album


class UserLibrary:
    """Favourites and history matched to the current catalogue."""

    def __init__(self, *, library, store: UserLibraryStore,
                 recorder: Optional[PlayRecorder] = None):
        self.library = library
        self.store = store
        self.recorder = recorder

    def close(self) -> None:
        if self.recorder is not None:
            self.recorder.stop()
        self.store.close()

    def favourites(self) -> dict:
        entries = self.store.favourites()
        # Without any, the catalogue is not needed: someone who only plays
        # from DLNA servers may have none.
        found = self.library.resolve_names(
            [(entry.kind, entry.key) for entry in entries],
        ) if entries else {}
        groups = {kind: [] for kind in KINDS}
        ids = {kind: [] for kind in KINDS}
        missing = []
        for entry in entries:
            matches = found.get((entry.kind, entry.key), [])
            if matches:
                groups[entry.kind].append(matches[0])
                # Duplicate copies share one name, so all of them are hearted.
                ids[entry.kind].extend(item["id"] for item in matches)
            else:
                missing.append({
                    "kind": entry.kind, "name": entry.name,
                    "artist": entry.artist, "album": entry.album,
                })
        return {
            "albums": groups["album"],
            "artists": groups["artist"],
            "tracks": groups["track"],
            "album_ids": ids["album"],
            "artist_ids": ids["artist"],
            "track_ids": ids["track"],
            "missing": missing,
            "dlna": self._dlna_favourites(),
        }

    def _dlna_favourites(self) -> dict:
        """Kept as saved: servers are only asked when one is opened."""
        groups = {"album": [], "track": []}
        for entry in self.store.dlna_favourites():
            groups[entry.kind].append(entry.public())
        return {"albums": groups["album"], "tracks": groups["track"]}

    def set_dlna_favourite(self, favourite: DlnaFavourite,
                           saved: bool) -> dict:
        self.store.set_dlna_favourite(favourite, saved=saved)
        return self.favourites()

    def set_favourite(self, kind: str, item_id: int, favourite: bool) -> dict:
        name, artist, album = self.library.favourite_names(kind, item_id)
        self.store.set_favourite(
            kind, name, artist=artist, album=album, favourite=favourite,
        )
        return self.favourites()

    def history(self, *, limit: int = 100, album_limit: int = 24) -> dict:
        # Albums look further back than songs: one album is many songs.
        plays = self.store.plays(max(limit, 1000))
        found = self.library.resolve_names(
            {("track", play.key): None for play in plays},
        )
        tracks = []
        album_times = {}
        for index, play in enumerate(plays):
            matches = found.get(("track", play.key), [])
            track = matches[0] if matches else None
            if index < limit:
                tracks.append({
                    "id": play.id,
                    "played_at": play.played_at,
                    "title": play.title,
                    "artist": play.artist,
                    "album": play.album,
                    "track": track,
                })
            if track is not None and track["album_id"] is not None:
                album_times.setdefault(track["album_id"], play.played_at)
        albums = [
            {"played_at": played_at, "album": self.library.album_summary(album_id)}
            for album_id, played_at in list(album_times.items())[:album_limit]
        ]
        return {
            "albums": albums, "tracks": tracks,
            "total": self.store.play_count(),
        }

    def clear_history(self) -> dict:
        self.store.clear_plays()
        return self.history()
