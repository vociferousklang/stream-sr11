"""Background facts about an album: dates, label, credits, introduction.

Facts and credits come from MusicBrainz' core data (CC0) and the introduction
from English Wikipedia (CC BY-SA 4.0, always shown with its source).  Results
are kept on this Mac, so an album is normally looked up once.  Matching is the
artwork search's conservative matching: an album that is not clearly
recognised is offered as a choice instead of guessed.

Nothing here contacts the SR11 or the playback service.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Callable, Iterable, Optional
from urllib.parse import quote, urlencode

from .metadata import (
    HttpTransport,
    MetadataError,
    MusicBrainzClient,
    ProviderResponseError,
    ProviderUnavailable,
    USER_AGENT,
)


SCHEMA_VERSION = 1
# One answer holds every edition with its songs' credits and can be large.
DETAILS_MAX_BYTES = 16 * 1024 * 1024
DETAILS_TIMEOUT = 15.0
WIKI_HOSTS = ("www.wikidata.org", "en.wikipedia.org")
WIKI_TIMEOUT = 8.0
INTRO_LIMIT = 4000
NAMES_PER_ROLE = 12
RETRY_NOT_FOUND = timedelta(days=30)
RETRY_INCOMPLETE = timedelta(days=1)
_MBID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_QID = re.compile(r"/(Q[0-9]+)$")


class AlbumInfoError(RuntimeError):
    """Saved album information is unavailable."""


# --- saved results ----------------------------------------------------------

class AlbumInfoStore:
    """One JSON document per album, kept on this Mac."""

    def __init__(self, path):
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()
        self._connection: Optional[sqlite3.Connection] = None

    def open(self) -> "AlbumInfoStore":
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
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise AlbumInfoError(
                        "album info was saved by a newer Stream SR11 version"
                    )
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS album_info ("
                    "album_key TEXT PRIMARY KEY, document TEXT NOT NULL)"
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            except (OSError, sqlite3.Error) as exc:
                if connection is not None:
                    connection.close()
                raise AlbumInfoError(f"album info is unavailable: {exc}") from exc
            except AlbumInfoError:
                connection.close()
                raise
            self._connection = connection
            return self

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def _run(self, sql: str, values: tuple):
        with self._lock:
            if self._connection is None:
                raise AlbumInfoError("album info is closed")
            try:
                return self._connection.execute(sql, values).fetchone()
            except sqlite3.Error as exc:
                raise AlbumInfoError(f"album info is unavailable: {exc}") from exc

    def get(self, key: str) -> Optional[dict]:
        row = self._run(
            "SELECT document FROM album_info WHERE album_key = ?", (key,),
        )
        if row is None:
            return None
        try:
            document = json.loads(row[0])
        except ValueError:
            return None
        return document if isinstance(document, dict) else None

    def set(self, key: str, document: dict) -> None:
        self._run(
            "INSERT OR REPLACE INTO album_info(album_key, document) VALUES (?, ?)",
            (key, json.dumps(document, ensure_ascii=False)),
        )


# --- Wikipedia --------------------------------------------------------------

class WikipediaClient:
    """The introduction of the English article a Wikidata item points to."""

    def __init__(self, *, transport: Optional[HttpTransport] = None,
                 user_agent: str = USER_AGENT):
        self.transport = transport or HttpTransport(
            timeout=WIKI_TIMEOUT, allowed_hosts=WIKI_HOSTS,
        )
        self.user_agent = user_agent

    def _json(self, host: str, params: dict) -> dict:
        response = self.transport.get(
            f"https://{host}/w/api.php?{urlencode(params)}",
            headers={"User-Agent": self.user_agent,
                     "Accept": "application/json"},
        )
        if response.status != 200:
            raise ProviderUnavailable(
                f"Wikipedia answered HTTP {response.status}",
                provider="Wikipedia", http_status=response.status,
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except ValueError as exc:
            raise ProviderResponseError("Wikipedia returned invalid JSON") from exc
        # A busy or refused request is reported inside a normal answer.
        if not isinstance(payload, dict) or payload.get("error"):
            raise ProviderResponseError("Wikipedia could not answer")
        return payload

    def introduction(self, item_id: str) -> Optional[dict]:
        payload = self._json("www.wikidata.org", {
            "action": "wbgetentities", "ids": item_id, "props": "sitelinks",
            "sitefilter": "enwiki", "format": "json",
        })
        entity = (payload.get("entities") or {}).get(item_id) or {}
        # An item without articles has an empty list here, not an object.
        title = ((entity.get("sitelinks") or {}).get("enwiki") or {}).get("title")
        if not title:
            return None
        payload = self._json("en.wikipedia.org", {
            "action": "query", "prop": "extracts", "exintro": "1",
            "explaintext": "1", "redirects": "1", "titles": title,
            "format": "json", "formatversion": "2",
        })
        pages = (payload.get("query") or {}).get("pages") or [{}]
        text = shorten(str(pages[0].get("extract") or "").strip())
        if not text:
            return None
        title = str(pages[0].get("title") or title)
        return {
            "text": text,
            "title": title,
            "url": "https://en.wikipedia.org/wiki/"
                   + quote(title.replace(" ", "_"), safe="()',!:"),
        }


def shorten(text: str, limit: int = INTRO_LIMIT) -> str:
    """Whole paragraphs or sentences only, so the text is never garbled."""
    text = re.sub(r"\n{2,}", "\n", text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind("\n"), cut.rfind(". ") + 1)
    return (cut[:end] if end > 0 else cut).rstrip() + " …"


# --- MusicBrainz credits ----------------------------------------------------

_CREW = {
    "producer": "Producer",
    "recording": "Recording",
    "engineer": "Engineer",
    "audio": "Engineer",
    "sound": "Engineer",
    "mix": "Mixing",
    "mix-DJ": "Mixing",
    "mastering": "Mastering",
    "remixer": "Remix",
    "programming": "Programming",
    "arranger": "Arrangement",
    "instrument arranger": "Arrangement",
    "vocal arranger": "Arrangement",
    "orchestrator": "Arrangement",
    "writer": "Written by",
    "composer": "Written by",
    "lyricist": "Written by",
    "librettist": "Written by",
    "art direction": "Artwork",
    "design": "Artwork",
    "graphic design": "Artwork",
    "illustration": "Artwork",
    "design/illustration": "Artwork",
    "artwork": "Artwork",
    "photography": "Photography",
    "liner notes": "Liner notes",
}
_CREW_ORDER = (
    "Written by", "Producer", "Executive producer", "Recording", "Engineer",
    "Assistant engineer", "Mixing", "Mastering", "Remix", "Arrangement",
    "Programming", "Artwork", "Photography", "Liner notes",
)
_MUSICIAN_ORDER = (
    "Vocals", "Backing vocals", "Guitar", "Keyboard", "Piano", "Bass",
    "Double bass", "Drums", "Percussion",
)
_INSTRUMENTS = {
    "drums (drum set)": "Drums",
    "electric bass guitar": "Bass",
    "bass guitar": "Bass",
    "electric guitar": "Guitar",
    "acoustic guitar": "Guitar",
}
# Words that describe a credit rather than name an instrument.
_QUALIFIERS = {
    "additional", "guest", "solo", "assistant", "associate", "co", "minor",
    "executive", "task", "time", "translated", "instrumental", "live",
    "cover", "partial", "medley", "pre",
}


def _roles(relation: dict) -> Iterable[tuple[str, str]]:
    """``(section, role)`` pairs for one MusicBrainz artist relation."""
    kind = relation.get("type")
    attributes = [str(value) for value in relation.get("attributes") or ()]
    if kind == "vocal":
        backing = any(
            value in ("background vocals", "choir vocals")
            for value in attributes
        )
        yield "musicians", "Backing vocals" if backing else "Vocals"
    elif kind == "instrument":
        named = [value for value in attributes if value not in _QUALIFIERS]
        for value in named:
            yield "musicians", _INSTRUMENTS.get(
                value, value[:1].upper() + value[1:],
            )
        if not named:
            yield "musicians", "Other musicians"
    elif kind in ("performing orchestra", "orchestra"):
        yield "musicians", "Orchestra"
    elif kind == "conductor":
        yield "musicians", "Conductor"
    elif kind == "producer" and "executive" in attributes:
        yield "crew", "Executive producer"
    elif kind == "engineer" and "assistant" in attributes:
        yield "crew", "Assistant engineer"
    elif kind in _CREW:
        yield "crew", _CREW[kind]


def _relations(release: dict) -> Iterable[dict]:
    """Every credit of an edition: its own, its songs' and their works'."""
    yield from release.get("relations") or ()
    for medium in release.get("media") or ():
        for track in medium.get("tracks") or ():
            for relation in (track.get("recording") or {}).get("relations") or ():
                yield relation
                yield from (relation.get("work") or {}).get("relations") or ()


class _Credits:
    def __init__(self, release: dict):
        # section -> role -> how often each name is credited
        self.roles: dict[str, dict[str, Counter]] = {"crew": {}, "musicians": {}}
        self.places: Counter = Counter()
        for relation in _relations(release):
            name = (relation.get("artist") or {}).get("name")
            if name:
                for section, role in _roles(relation):
                    self.roles[section].setdefault(role, Counter())[name] += 1
            place = (relation.get("place") or {}).get("name")
            if place and relation.get("type") == "recorded at":
                self.places[place] += 1

    def total(self) -> int:
        return sum(
            len(names) for roles in self.roles.values()
            for names in roles.values()
        )

    def section(self, section: str, order: tuple[str, ...]) -> list[dict]:
        rank = {role: index for index, role in enumerate(order)}
        roles = self.roles[section]
        result = []
        for role in sorted(roles, key=lambda r: (rank.get(r, len(rank)), r)):
            names = [name for name, _ in roles[role].most_common()]
            result.append({
                "role": role,
                "names": names[:NAMES_PER_ROLE],
                "more": max(0, len(names) - NAMES_PER_ROLE),
            })
        return result


def _track_total(release: dict) -> int:
    return sum(
        int(medium.get("track-count") or 0)
        for medium in release.get("media") or ()
    )


def _best_credits(releases: list[dict], track_count: int) -> Optional[_Credits]:
    """The fullest credits among editions about as long as the owner's.

    Deluxe and box-set editions also credit everybody on their bonus songs.
    """
    if not releases:
        return None

    def difference(release):
        return abs(_track_total(release) - track_count)

    limit = max(min(map(difference, releases)), 1)
    similar = [
        item for item in releases if not track_count or difference(item) <= limit
    ]
    return max(map(_Credits, similar), key=_Credits.total)


def _label_names(release: dict) -> list[str]:
    names = (
        (item.get("label") or {}).get("name")
        for item in release.get("label-info") or ()
    )
    return list(dict.fromkeys(
        name for name in names if name and not name.startswith("[")
    ))


def _first_labels(releases: list[dict]) -> list[str]:
    """The label of the earliest dated official edition that names one."""
    dated = [
        item for item in releases
        if item.get("date") and item.get("status") in (None, "Official")
        and _label_names(item)
    ]
    if not dated:
        return []
    return _label_names(min(dated, key=lambda item: item["date"]))


def basic_facts(group: dict, releases: list[dict]) -> dict:
    """What is known about a MusicBrainz release group without its credits."""
    return {
        "release_group_id": group["id"],
        "title": group.get("title") or "",
        "artist": "".join(
            str(part.get("name") or "") + str(part.get("joinphrase") or "")
            for part in group.get("artist-credit") or ()
        ),
        "released": group.get("first-release-date") or None,
        "labels": _first_labels(releases),
        "places": [],
        "crew": [],
        "musicians": [],
        "musicbrainz_url":
            f"https://musicbrainz.org/release-group/{group['id']}",
        "introduction": None,
    }


def credit_facts(releases: list[dict], track_count: int) -> dict:
    """The part of the facts that comes from the editions' credits."""
    credits = _best_credits(releases, track_count) or _Credits({})
    return {
        "places": [name for name, _ in credits.places.most_common(3)],
        "crew": credits.section("crew", _CREW_ORDER),
        "musicians": credits.section("musicians", _MUSICIAN_ORDER),
    }


class AlbumDetailsClient:
    """The MusicBrainz requests behind one album's facts."""

    def __init__(self, client: MusicBrainzClient):
        self.client = client

    def group_of(self, release_mbid: str) -> Optional[str]:
        payload = self.client._request_json(
            f"/release/{quote(release_mbid)}",
            {"inc": "release-groups", "fmt": "json"}, ttl=0,
        )
        return (payload.get("release-group") or {}).get("id")

    def basics(self, mbid: str) -> tuple[dict, list[dict]]:
        """The album and its editions' dates and labels, in one request."""
        releases = self._releases(
            mbid, "release-groups+artist-credits+labels"
                  "+release-group-level-rels+url-rels",
        )
        if releases:
            group = releases[0].get("release-group") or {}
        else:
            group = self.client._request_json(
                f"/release-group/{quote(mbid)}",
                {"inc": "artist-credits+url-rels", "fmt": "json"}, ttl=0,
            )
        if not group.get("id"):
            raise ProviderResponseError("MusicBrainz returned no album")
        return group, releases

    def credits(self, mbid: str) -> list[dict]:
        """Every edition with all its credits; by far the largest answer."""
        return self._releases(
            mbid, "artist-rels+place-rels+media+recordings"
                  "+recording-level-rels+work-rels+work-level-rels",
        )

    def _releases(self, mbid: str, inc: str) -> list[dict]:
        payload = self.client._request_json("/release", {
            "release-group": mbid, "limit": "100", "fmt": "json", "inc": inc,
        }, ttl=0)
        return [
            item for item in payload.get("releases") or ()
            if isinstance(item, dict)
        ]


# --- service ----------------------------------------------------------------

@dataclass(frozen=True)
class _Album:
    album_id: int
    key: str
    track_count: int


class AlbumInfoService:
    """Looks albums up on request and answers from the saved copy."""

    def __init__(self, *, enrichment, store: AlbumInfoStore,
                 details: Optional[AlbumDetailsClient] = None,
                 wikipedia: Optional[WikipediaClient] = None,
                 clock: Callable[[], datetime] = (
                     lambda: datetime.now(timezone.utc))):
        self.enrichment = enrichment
        self.store = store
        self.clock = clock
        # Shares the artwork search's pace and pauses, so both together stay
        # within one MusicBrainz request budget.
        self.details = details or AlbumDetailsClient(MusicBrainzClient(
            transport=HttpTransport(
                timeout=DETAILS_TIMEOUT, max_bytes=DETAILS_MAX_BYTES,
            ),
            user_agent=enrichment.provider.user_agent,
            rate_limiter=enrichment.provider.rate_limiter,
            cooldown=enrichment.cooldown,
        ))
        self.wikipedia = wikipedia or WikipediaClient(
            user_agent=enrichment.provider.user_agent,
        )
        # One lock per album: a lookup made in advance never holds up the
        # album that is playing, and the same album is not searched twice.
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def close(self) -> None:
        self.store.close()

    def saved(self, album_id: int) -> dict:
        """What is kept on this Mac; never goes online."""
        album = self._album(album_id)
        return self._answer(album, self.store.get(album.key))

    def lookup(self, album_id: int, *, release_group_id: Optional[str] = None,
               refresh: bool = False) -> dict:
        """Find and save one album's facts, or say why there are none.

        The date, label and introduction are answered first, with
        ``credits_pending``; calling again then adds the credits.
        """
        if release_group_id is not None and not _MBID.fullmatch(release_group_id):
            raise ValueError("release_group_id must be a MusicBrainz ID")
        album = self._album(album_id)
        with self._lock(album):
            # A request that waited may find its answer already saved.
            document = self.store.get(album.key)
            saved = self._answer(album, document)
            if not (refresh or release_group_id or saved["needs_lookup"]):
                return saved
            if saved["credits_pending"] and not (refresh or release_group_id):
                return self._save(album, self._with_credits(album, document))
            group = release_group_id or (
                saved["info"]["release_group_id"] if saved["info"]
                else self._known_group(album)
            )
            if group is None:
                group, choices = self._match(album)
                if group is None:
                    return self._save(album, {"choices": choices})
            return self._save(album, self._basics(group, saved["info"]))

    def reject(self, album_id: int) -> dict:
        """The saved facts are for another album; offer the other matches."""
        album = self._album(album_id)
        with self._lock(album):
            info = (self.store.get(album.key) or {}).get("info")
            if not info:
                raise ValueError("there is no album info to reject")
            self.enrichment._artwork_store().reject_album_releases(
                key=album.key, musicbrainz_ids=[info["release_group_id"]],
            )
            # Forget the wrong facts first: the search can still fail.
            self._save(album, {"choices": []})
            # Already wrong once, so even a strong match is now the owner's
            # choice.
            _, choices = self._match(album)
            return self._save(album, {"choices": choices})

    # --- steps ---------------------------------------------------------

    def _lock(self, album: _Album) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(album.key, threading.Lock())

    def _album(self, album_id: int) -> _Album:
        catalogue, _ = self.enrichment._catalogue_album(album_id)
        return _Album(
            album_id=album_id,
            key=self.enrichment._identity_key(album_id),
            track_count=len(catalogue.track_titles),
        )

    def _known_group(self, album: _Album) -> Optional[str]:
        """The release group the album's accepted cover came from."""
        store = self.enrichment._artwork_store()
        known = store.get_album_enrichment(album.key)
        group = known.musicbrainz_release_group_id if known else None
        if group and _MBID.fullmatch(group) \
                and group not in store.rejected_album_releases(album.key):
            return group
        return None

    def _match(self, album: _Album) -> tuple[Optional[str], list[dict]]:
        """The clearly matching release group, if any, and all likely ones."""
        match = self.enrichment.search_album(album.album_id)
        if match.decision == "none" or match.best is None:
            return None, []
        choices, best = {}, None
        rejected = self.enrichment._rejected_ids(album.album_id)
        for item in (match.best, *match.alternatives):
            candidate = item.candidate
            group = candidate.release_group_id or candidate.searched_group_id
            if item is match.best:
                # Only asked when the search did not say which album the
                # edition belongs to.
                best = group = group or self.enrichment._with_busy_retry(
                    lambda: self.details.group_of(match.best.candidate.mbid)
                )
            if group and group not in rejected and _MBID.fullmatch(group):
                choices.setdefault(group, {
                    "release_group_id": group,
                    "title": candidate.title,
                    "artist": candidate.artist,
                    "year": candidate.year,
                })
        clear = match.decision == "accepted" and best in choices
        return best if clear else None, list(choices.values())

    def _basics(self, group_id: str, previous: Optional[dict]) -> dict:
        group, releases = self.enrichment._with_busy_retry(
            lambda: self.details.basics(group_id)
        )
        info = basic_facts(group, releases)
        if previous and previous["release_group_id"] == info["release_group_id"]:
            # Credits found earlier stay until the new ones are there.
            for name in ("places", "crew", "musicians"):
                info[name] = previous[name]
        complete = True
        item = _wikidata_item(group)
        if item is not None:
            try:
                info["introduction"] = self.wikipedia.introduction(item)
            except MetadataError:
                complete = False  # the rest is still worth showing
        return {"info": info, "complete": complete, "credits_pending": True}

    def _with_credits(self, album: _Album, document: dict) -> dict:
        info = document["info"]
        releases = self.enrichment._with_busy_retry(
            lambda: self.details.credits(info["release_group_id"])
        )
        return {
            **document,
            "info": {**info, **credit_facts(releases, album.track_count)},
            "credits_pending": False,
        }

    def _save(self, album: _Album, document: dict) -> dict:
        document = {
            **document,
            "checked_at": self.clock().isoformat(timespec="seconds"),
        }
        self.store.set(album.key, document)
        return self._answer(album, document)

    def _answer(self, album: _Album, document: Optional[dict]) -> dict:
        document = document or {}
        info = document.get("info")
        choices = document.get("choices") or []
        pending = bool(document.get("credits_pending"))
        retry = None
        if not document:
            status = "none"
        elif info:
            status = "found"
            retry = None if document["complete"] else RETRY_INCOMPLETE
        else:
            status = "choose" if choices else "not_found"
            retry = RETRY_NOT_FOUND
        needs_lookup = not document or pending or (
            retry is not None and self.clock()
            - datetime.fromisoformat(document["checked_at"]) >= retry
        )
        return {
            "album_id": album.album_id,
            "status": status,
            "info": info,
            "choices": choices,
            "needs_lookup": needs_lookup,
            "credits_pending": pending,
        }


def _wikidata_item(group: dict) -> Optional[str]:
    for relation in group.get("relations") or ():
        if relation.get("type") == "wikidata":
            found = _QID.search(
                str((relation.get("url") or {}).get("resource") or "")
            )
            if found:
                return found.group(1)
    return None
