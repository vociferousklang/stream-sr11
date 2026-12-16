"""Reusable online metadata providers for album artwork enrichment.

The layer is deliberately independent of playback and of the SR11 device.  It
speaks only HTTPS to public metadata providers, applies a polite MusicBrainz
request budget, normalises catalogue values for comparison without altering
them, and produces explainable candidate scores.

Standard library only.  Network access is injected through ``HttpTransport`` so
the matching and orchestration code can be tested entirely offline.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
import socket
import threading
import time
from typing import Callable, Iterable, Mapping, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import PROJECT_URL, __version__ as VERSION
from .library_import import normalize_text


def build_user_agent(contact: Optional[str] = None,
                     version: str = VERSION) -> str:
    """Build a provider User-Agent; the contact defaults to the project's page."""
    return (
        f"StreamSR11/{version} "
        f"(macOS local artwork enrichment; {contact or PROJECT_URL})"
    )


USER_AGENT = build_user_agent()
MUSICBRAINZ_API = "https://musicbrainz.org/ws/2"
COVER_ART_ARCHIVE = "https://coverartarchive.org"
MUSICBRAINZ_MIN_INTERVAL = 1.5
DEFAULT_TIMEOUT = 15.0
# A MusicBrainz search normally answers in well under a second.  When it is
# overloaded it can hang until its gateway gives up (HTTP 504), so stop early.
MUSICBRAINZ_TIMEOUT = 6.0
DEFAULT_JSON_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_IMAGE_MAX_BYTES = 12 * 1024 * 1024
MAX_REDIRECTS = 5

MUSICBRAINZ_HOSTS = ("musicbrainz.org",)
COVER_ART_HOSTS = (
    "coverartarchive.org",
    "archive.org",
    "ia800000.us.archive.org",
)


class MetadataError(RuntimeError):
    """Base error for provider and matching operations."""


class ProviderUnavailable(MetadataError):
    """The provider could not be reached or returned a server error."""

    def __init__(self, message, *, retry_after=None, provider=None,
                 http_status=None, failure_kind="temporary_outage"):
        super().__init__(message)
        self.retry_after = retry_after
        self.provider = provider
        self.http_status = http_status
        self.failure_kind = failure_kind


class ProviderThrottled(MetadataError):
    """The provider asked the client to slow down."""

    def __init__(self, message, *, retry_after=None, provider=None,
                 http_status=None, failure_kind="rate_limited"):
        super().__init__(message)
        self.retry_after = retry_after
        self.provider = provider
        self.http_status = http_status
        self.failure_kind = failure_kind


class ProviderResponseError(MetadataError):
    """The provider returned malformed or unexpected data."""


class ArtworkUnavailable(MetadataError):
    """No acceptable front cover is available for the candidate."""


class DownloadRejected(MetadataError):
    """A download was rejected by the destination allow-list or size limit."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str
    retry_after: Optional[float] = None


def host_allowed(host: str, allowed_hosts: Sequence[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    for allowed in allowed_hosts:
        allowed = allowed.lower()
        if host == allowed or host.endswith("." + allowed):
            return True
    return False


def normalise_provider_http_url(url: str,
                                allowed_hosts: Sequence[str] = COVER_ART_HOSTS
                                ) -> str:
    """Upgrade a recognised provider HTTP image URL to HTTPS.

    Unknown hosts are left untouched; the transport will reject them unless
    they are explicitly allow-listed.
    """
    if not isinstance(url, str) or not url:
        return url
    parsed = urlparse(url)
    if parsed.scheme == "http" and host_allowed(parsed.hostname or "", allowed_hosts):
        return urlunparse(parsed._replace(scheme="https"))
    return url


def resolve_provider_redirect(current: str, location: str) -> str:
    """Resolve an absolute or relative provider redirect."""
    if not location:
        raise ProviderResponseError("redirect without Location")
    return urljoin(current, location)


def _retry_after(headers: Mapping[str, str]) -> Optional[float]:
    value = None
    for key, item in (headers or {}).items():
        if key.lower() == "retry-after":
            value = item
            break
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            from email.utils import parsedate_to_datetime
            moment = parsedate_to_datetime(str(value))
            if moment is None:
                return None
            return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            return None


class ProviderCooldown:
    """Shared provider outage/throttle gate.

    A throttled or unavailable provider blocks further requests until the
    advertised Retry-After (or a conservative default) elapses. This prevents a
    batch from hammering a provider that has already asked us to stop.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 default_seconds: float = 60.0):
        self._clock = clock
        self._default = float(default_seconds)
        self._until = 0.0
        self._lock = threading.Lock()

    def block(self, seconds: Optional[float] = None) -> float:
        wait = self._default if seconds is None else max(0.0, float(seconds))
        with self._lock:
            self._until = max(self._until, self._clock() + wait)
        return wait

    def remaining(self) -> float:
        with self._lock:
            return max(0.0, self._until - self._clock())

    def check(self, provider: str = "provider") -> None:
        remaining = self.remaining()
        if remaining > 0:
            raise ProviderThrottled(
                f"{provider} is cooling down after throttling",
                retry_after=remaining,
                provider=provider,
                failure_kind="cooldown",
            )


class HttpTransport:
    """Minimal HTTPS GET transport with redirect and size enforcement."""

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT,
                 max_bytes: int = DEFAULT_JSON_MAX_BYTES,
                 allowed_hosts: Sequence[str] = MUSICBRAINZ_HOSTS):
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.allowed_hosts = tuple(allowed_hosts)

    def _allowed(self, host: str) -> bool:
        host = (host or "").lower().rstrip(".")
        for allowed in self.allowed_hosts:
            allowed = allowed.lower()
            if host == allowed or host.endswith("." + allowed):
                return True
        return False

    def get(self, url: str, *, headers: Optional[Mapping[str, str]] = None,
            max_bytes: Optional[int] = None) -> HttpResponse:
        limit = max_bytes or self.max_bytes
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            current = normalise_provider_http_url(current, self.allowed_hosts)
            parsed = urlparse(current)
            if parsed.scheme != "https":
                raise DownloadRejected("only HTTPS provider destinations are allowed")
            if not self._allowed(parsed.hostname or ""):
                raise DownloadRejected(
                    f"provider destination is not allow-listed: {parsed.hostname}"
                )
            request = Request(current, headers=dict(headers or {}))
            try:
                with build_opener(_NoRedirect()).open(
                    request, timeout=self.timeout,
                ) as response:
                    status = getattr(response, "status", 200)
                    if status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise ProviderResponseError("redirect without Location")
                        current = resolve_provider_redirect(current, location)
                        continue
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise DownloadRejected("provider response exceeds the size limit")
                    return HttpResponse(
                        status=status,
                        headers=dict(response.headers.items()),
                        body=data,
                        url=current,
                        retry_after=_retry_after(response.headers),
                    )
            except HTTPError as exc:
                if exc.code in (301, 302, 303, 307, 308):
                    location = exc.headers.get("Location")
                    if not location:
                        raise ProviderResponseError("redirect without Location") from exc
                    current = resolve_provider_redirect(current, location)
                    continue
                body = b""
                try:
                    body = exc.read(limit + 1)
                except Exception:
                    pass
                return HttpResponse(
                    status=exc.code,
                    headers=dict(exc.headers.items()) if exc.headers else {},
                    body=body,
                    url=current,
                    retry_after=_retry_after(exc.headers or {}),
                )
            except (URLError, socket.timeout, TimeoutError, OSError) as exc:
                raise ProviderUnavailable(
                    f"provider request failed: {type(exc).__name__}: {exc}"
                ) from exc
        raise DownloadRejected("too many provider redirects")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RateLimiter:
    """Thread-safe minimum-interval limiter (MusicBrainz: one per second).

    ``burst`` lets that many requests go at once after a quiet spell; the
    long-run average stays one request per ``min_interval``.
    """

    def __init__(self, min_interval: float = MUSICBRAINZ_MIN_INTERVAL, *,
                 burst: int = 1,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if min_interval < 0:
            raise ValueError("min_interval must be non-negative")
        if burst < 1:
            raise ValueError("burst must be at least 1")
        self.min_interval = float(min_interval)
        self._tolerance = self.min_interval * (int(burst) - 1)
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> float:
        with self._lock:
            now = self._clock()
            delay = max(0.0, self._next - self._tolerance - now)
            if delay:
                self._sleep(delay)
                now = self._clock()
            self._next = max(self._next, now) + self.min_interval
            return delay

    def pause(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep(seconds)


@dataclass(frozen=True)
class CachedResponse:
    payload: str
    expires_at: float


class ProviderCache:
    """Small SQLite cache for positive and negative provider lookups."""

    def __init__(self, path, *, clock: Callable[[], float] = time.time):
        import sqlite3
        from pathlib import Path as _Path
        self.path = str(path)
        _Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = NORMAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_cache (
                cache_key TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS provider_cache_expiry "
            "ON provider_cache(expires_at)"
        )

    def get(self, key: str) -> Optional[CachedResponse]:
        with self._lock:
            row = self._connection.execute(
                "SELECT payload, expires_at FROM provider_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= self._clock():
                self._connection.execute(
                    "DELETE FROM provider_cache WHERE cache_key = ?", (key,),
                )
                return None
            return CachedResponse(row["payload"], row["expires_at"])

    def set(self, key: str, *, provider: str, payload: str,
            status: str, ttl_seconds: float) -> None:
        now = self._clock()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO provider_cache(
                    cache_key, provider, payload, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    provider = excluded.provider,
                    payload = excluded.payload,
                    status = excluded.status,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (key, provider, payload, status, now, now + ttl_seconds),
            )

    def purge_expired(self) -> int:
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM provider_cache WHERE expires_at <= ?",
                (self._clock(),),
            )
            return cursor.rowcount

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def cache_key(provider: str, path: str, params: Mapping[str, str]) -> str:
    material = json.dumps(
        {"provider": provider, "path": path, "params": dict(sorted(params.items()))},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


# --- normalisation and scoring ---------------------------------------------

_EDITION_SUFFIXES = (
    r"\b(deluxe|expanded|remaster(ed)?|anniversary|special|collector'?s|"
    r"limited|bonus|reissue|super deluxe|digital|explicit)\b",
)
_BRACKETED = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")
_EDITION_TAIL = re.compile(
    r"\s*[-–—:]\s*(?:" + _EDITION_SUFFIXES[0] + r").*$", re.IGNORECASE,
)
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_MULTISPACE = re.compile(r"\s+")


def normalize_compare_text(value: Optional[str]) -> str:
    """Aggressive comparison key; the original catalogue value is untouched."""
    if not value:
        return ""
    text = normalize_text(value) or ""
    text = _BRACKETED.sub(" ", text)
    text = _EDITION_TAIL.sub(" ", text)
    text = _PUNCT.sub(" ", text)
    return _MULTISPACE.sub(" ", text).strip()


# Disc markers ("CD1", "Disc 2", "- Disk 3", "[CD 2]") never name a different
# album: every disc of a set shares one cover.  Volumes are deliberately kept
# because "Vol. 1" and "Vol. 2" are usually distinct releases.
_DISC_MARKER = re.compile(
    r"[\s\-–—:,]*[\(\[]?\b(?:cd|disc|disk)\s*\.?\s*\d{1,2}\b[\)\]]?\s*$",
    re.IGNORECASE,
)
# Bracketed segments that describe an edition, not the album identity.
_EDITION_BRACKET = re.compile(
    r"\s*[\(\[\{][^\)\]\}]*(?:\b(?:remaster(?:ed)?|hd|deluxe|expanded|edition|"
    r"bonus|anniversary|reissue|mono|stereo|version|digital|explicit|"
    r"hi[\s-]?res|flac|cd|disc|disk)\b|\d+\s*-?\s*bit\b|"
    r"\d+(?:\.\d+)?\s*khz\b)[^\)\]\}]*[\)\]\}]",
    re.IGNORECASE,
)
_EDITION_DASH_TAIL = re.compile(
    r"\s+[-–—]\s+(?:[^-–—]*\b(?:remaster(?:ed)?|deluxe|expanded|edition|"
    r"anniversary|reissue)\b[^-–—]*)$",
    re.IGNORECASE,
)


def clean_album_search_title(value: Optional[str]) -> str:
    """Album title to send to MusicBrainz, without disc/edition noise.

    The catalogue value is never changed; this only shapes the search query.
    If cleaning would leave nothing, the original (trimmed) title is used.
    """
    original = (value or "").strip()
    text = original
    for _ in range(3):
        before = text
        text = _EDITION_BRACKET.sub("", text).strip()
        text = _DISC_MARKER.sub("", text).strip()
        text = _EDITION_DASH_TAIL.sub("", text).strip()
        if text == before:
            break
    text = _MULTISPACE.sub(" ", text).strip(" -–—:,")
    return text or original


def album_compare_text(value: Optional[str]) -> str:
    """Comparison key for album titles that also ignores disc markers."""
    return normalize_compare_text(clean_album_search_title(value))


_ARTIST_POSSESSIVE = re.compile(r"(\w)['’]s\b", re.UNICODE)
_ARTIST_STOPWORDS = {"the", "and", "et", "les", "with"}


def artist_compare_text(value: Optional[str]) -> str:
    """Artist key that treats '&'/'and', "’s" and 'The' spellings as equal."""
    if not value:
        return ""
    text = normalize_text(value) or ""
    text = text.replace("&", " and ").replace("+", " and ")
    text = _ARTIST_POSSESSIVE.sub(r"\1", text)
    text = normalize_compare_text(text)
    tokens = [token for token in text.split() if token not in _ARTIST_STOPWORDS]
    return " ".join(tokens)


def album_named_after_artist(album_name: Optional[str],
                             artists: Iterable[str]) -> bool:
    """True when the album tag is just the artist's name (or only digits).

    Such tags (for example an album called "Alan Pike" by Alan Pike) cannot be
    found by title, so the track-title search is used instead.
    """
    name = clean_album_search_title(album_name)
    if not name:
        return False
    if name.isdigit():
        return True
    key = artist_compare_text(name)
    if not key:
        return False
    return any(artist_compare_text(artist) == key for artist in artists if artist)


def title_tokens(value: Optional[str]) -> tuple[str, ...]:
    text = normalize_compare_text(value)
    return tuple(token for token in text.split() if token)


def _sequence_ratio(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    from difflib import SequenceMatcher
    return SequenceMatcher(None, left, right).ratio()


def similarity(left: Optional[str], right: Optional[str]) -> float:
    a = normalize_compare_text(left)
    b = normalize_compare_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    at, bt = set(a.split()), set(b.split())
    jaccard = len(at & bt) / len(at | bt) if (at | bt) else 0.0
    containment = (
        len(at & bt) / min(len(at), len(bt)) if (at and bt) else 0.0
    )
    return max(_sequence_ratio(a, b), (jaccard + containment) / 2.0)


def _best_artist_score(album_artists: Iterable[str],
                       track_artists: Iterable[str],
                       candidate_artist: Optional[str]) -> float:
    if not candidate_artist:
        return 0.0
    names = [name for name in list(album_artists) + list(track_artists) if name]
    if not names:
        return 0.0
    scores = [similarity(name, candidate_artist) for name in names]
    candidate_key = artist_compare_text(candidate_artist)
    exact = any(
        normalize_compare_text(name) == normalize_compare_text(candidate_artist)
        or (candidate_key and artist_compare_text(name) == candidate_key)
        for name in names
    )
    if exact:
        return 1.0
    return max(scores) if scores else 0.0


def _looks_like_compilation(album_name: str,
                            track_artists: Sequence[str]) -> bool:
    name = normalize_compare_text(album_name)
    if "various artists" in name or "compilation" in name:
        return True
    distinct = {normalize_compare_text(a) for a in track_artists if a}
    return len(distinct) >= 4


def _greedy_title_score(catalogue_titles: Sequence[str],
                        candidate_titles: Sequence[str]) -> tuple[float, int]:
    if not catalogue_titles or not candidate_titles:
        return 0.0, 0
    remaining = list(range(len(candidate_titles)))
    matched = 0
    total = 0.0
    for title in catalogue_titles:
        best = 0.0
        best_index = None
        for index in remaining:
            score = similarity(title, candidate_titles[index])
            if score > best:
                best = score
                best_index = index
        total += best
        if best >= 0.82 and best_index is not None:
            matched += 1
            remaining.remove(best_index)
    return total / len(catalogue_titles), matched


def _duration_score(catalogue_titles: Sequence[str],
                    catalogue_durations: Sequence[Optional[int]],
                    candidate_titles: Sequence[str],
                    candidate_durations: Sequence[Optional[int]]) -> tuple[float, int]:
    pairs = []
    remaining = list(range(len(candidate_titles)))
    for title, duration in zip(catalogue_titles, catalogue_durations):
        if duration is None:
            continue
        best = 0.0
        best_index = None
        for index in remaining:
            score = similarity(title, candidate_titles[index])
            if score > best:
                best = score
                best_index = index
        if best_index is None or best < 0.75:
            continue
        other = candidate_durations[best_index]
        if other is None:
            continue
        pairs.append(abs(int(duration) - int(other)))
        remaining.remove(best_index)
    if not pairs:
        return 0.0, 0
    good = sum(1 for delta in pairs if delta <= 3000)
    close = sum(1 for delta in pairs if delta <= 7000)
    score = (good + 0.6 * (close - good)) / len(pairs)
    return min(1.0, score), len(pairs)


@dataclass(frozen=True)
class CatalogueAlbum:
    album_id: int
    name: str
    album_artists: tuple[str, ...] = ()
    track_artists: tuple[str, ...] = ()
    track_titles: tuple[str, ...] = ()
    track_durations_ms: tuple[Optional[int], ...] = ()
    year: Optional[int] = None
    ambiguous_name: bool = False


@dataclass(frozen=True)
class ProviderCandidate:
    provider: str
    match_type: str  # "release" | "release_group"
    mbid: str
    title: str
    artist: str = ""
    year: Optional[int] = None
    release_group_id: Optional[str] = None
    # The album the search named for a release whose track list was checked:
    # that answer has no ``release_group_id``, and cover selection is kept
    # as it is.
    searched_group_id: Optional[str] = None
    release_type: Optional[str] = None
    country: Optional[str] = None
    label: Optional[str] = None
    track_count: Optional[int] = None
    track_titles: tuple[str, ...] = ()
    track_durations_ms: tuple[Optional[int], ...] = ()
    source_url: Optional[str] = None
    artwork_url: Optional[str] = None

    @property
    def identity(self) -> str:
        return f"{self.provider}:{self.match_type}:{self.mbid}"


@dataclass(frozen=True)
class ScoreBreakdown:
    total: float
    title: float
    artist: float
    track_count: float
    track_titles: float
    durations: float
    year: Optional[float]
    identity: float = 0.0
    edition: float = 0.0
    reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "total": round(self.total, 4),
            "title": round(self.title, 4),
            "artist": round(self.artist, 4),
            "track_count": round(self.track_count, 4),
            "track_titles": round(self.track_titles, 4),
            "durations": round(self.durations, 4),
            "year": None if self.year is None else round(self.year, 4),
            "identity": round(self.identity, 4),
            "edition": round(self.edition, 4),
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ScoredCandidate:
    candidate: ProviderCandidate
    score: ScoreBreakdown

    @property
    def total(self) -> float:
        return self.score.total


@dataclass(frozen=True)
class AlbumMatch:
    album: CatalogueAlbum
    decision: str  # "accepted" | "review" | "none"
    best: Optional[ScoredCandidate]
    alternatives: tuple[ScoredCandidate, ...]
    confidence: float
    reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    identity_confidence: float = 0.0
    edition_confidence: float = 0.0
    edition_uncertain: bool = False
    identity_conflict: bool = False

    def as_dict(self) -> dict:
        return {
            "album_id": self.album.album_id,
            "album_name": self.album.name,
            "decision": self.decision,
            "confidence": round(self.confidence, 4),
            "identity_confidence": round(self.identity_confidence, 4),
            "edition_confidence": round(self.edition_confidence, 4),
            "edition_uncertain": self.edition_uncertain,
            "identity_conflict": self.identity_conflict,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "best": _scored_dict(self.best) if self.best else None,
            "alternatives": [_scored_dict(item) for item in self.alternatives],
        }


def _scored_dict(item: ScoredCandidate) -> dict:
    candidate = item.candidate
    return {
        "provider": candidate.provider,
        "match_type": candidate.match_type,
        "mbid": candidate.mbid,
        "release_group_id": candidate.release_group_id,
        "title": candidate.title,
        "artist": candidate.artist,
        "year": candidate.year,
        "release_type": candidate.release_type,
        "country": candidate.country,
        "label": candidate.label,
        "track_count": candidate.track_count,
        "source_url": candidate.source_url,
        "artwork_url": candidate.artwork_url,
        "score": item.score.as_dict(),
    }


def score_candidate(album: CatalogueAlbum,
                    candidate: ProviderCandidate) -> ScoreBreakdown:
    reasons = []
    warnings = []

    title_score = max(
        similarity(album.name, candidate.title),
        similarity(
            clean_album_search_title(album.name),
            clean_album_search_title(candidate.title),
        ),
    )
    if (
        normalize_compare_text(album.name) == normalize_compare_text(candidate.title)
        or album_compare_text(album.name) == album_compare_text(candidate.title)
    ):
        title_score = 1.0
        reasons.append("album title matches exactly after normalisation")
    elif title_score >= 0.8:
        reasons.append(f"album title is similar ({title_score:.2f})")

    artist_score = _best_artist_score(
        album.album_artists, album.track_artists, candidate.artist,
    )
    if artist_score >= 0.99:
        reasons.append("album artist matches")
    elif artist_score >= 0.75:
        reasons.append(f"album artist is similar ({artist_score:.2f})")

    if candidate.track_count is not None and album.track_titles:
        expected = len(album.track_titles)
        delta = abs(expected - candidate.track_count)
        if delta == 0:
            track_count_score = 1.0
            reasons.append(f"track count matches ({expected})")
        elif delta == 1:
            track_count_score = 0.75
            warnings.append(
                f"track count differs by one ({expected} vs {candidate.track_count})"
            )
        elif delta <= 3:
            track_count_score = 0.5
            warnings.append(
                f"track count differs by {delta} ({expected} vs {candidate.track_count})"
            )
        else:
            track_count_score = max(
                0.0, 1.0 - delta / max(expected, candidate.track_count, 1),
            )
            warnings.append(
                f"track count differs by {delta} ({expected} vs {candidate.track_count})"
            )
    else:
        track_count_score = 0.5
        warnings.append("track count unavailable for comparison")

    titles_score, matched_titles = _greedy_title_score(
        album.track_titles, candidate.track_titles,
    )
    if album.track_titles and candidate.track_titles:
        if matched_titles == len(album.track_titles):
            reasons.append(f"all {matched_titles} track titles matched")
        elif matched_titles:
            reasons.append(
                f"{matched_titles} of {len(album.track_titles)} track titles matched"
            )
        else:
            warnings.append("no track titles matched")
    else:
        warnings.append("track titles unavailable for comparison")

    durations_score, compared = _duration_score(
        album.track_titles, album.track_durations_ms,
        candidate.track_titles, candidate.track_durations_ms,
    )
    if compared:
        if durations_score >= 0.9:
            reasons.append(f"durations agree for {compared} tracks")
        elif durations_score >= 0.5:
            reasons.append(f"durations partly agree for {compared} tracks")
        else:
            warnings.append(f"durations disagree for {compared} tracks")

    year_score = None
    if album.year is not None and candidate.year is not None:
        delta = abs(album.year - candidate.year)
        if delta == 0:
            year_score = 1.0
            reasons.append("release year matches")
        elif delta == 1:
            year_score = 0.7
            warnings.append("release year differs by one")
        elif delta <= 3:
            year_score = 0.4
            warnings.append("release year differs")
        else:
            year_score = 0.0
            warnings.append("release year differs substantially")

    compilation = _looks_like_compilation(album.name, album.track_artists)
    candidate_type = (candidate.release_type or "").casefold()
    if compilation and "compilation" not in candidate_type:
        warnings.append("catalogue entry looks like a compilation")
    if not compilation and "compilation" in candidate_type:
        warnings.append("candidate is a compilation but the catalogue entry is not")

    weights = {
        "title": 0.34,
        "artist": 0.24,
        "track_count": 0.16,
        "track_titles": 0.16,
        "durations": 0.10,
    }
    if year_score is not None:
        weights["year"] = 0.05
    total_weight = sum(weights.values())
    total = (
        weights["title"] * title_score
        + weights["artist"] * artist_score
        + weights["track_count"] * track_count_score
        + weights["track_titles"] * titles_score
        + weights["durations"] * durations_score
    )
    if year_score is not None:
        total += weights["year"] * year_score
    total /= total_weight

    identity_weights = {"title": 0.34, "artist": 0.24}
    identity_weight = sum(identity_weights.values())
    identity_total = (
        identity_weights["title"] * title_score
        + identity_weights["artist"] * artist_score
    ) / identity_weight

    edition_weights = {
        "track_count": 0.16,
        "track_titles": 0.16,
        "durations": 0.10,
    }
    if year_score is not None:
        edition_weights["year"] = 0.05
    edition_weight = sum(edition_weights.values())
    edition_total = (
        edition_weights["track_count"] * track_count_score
        + edition_weights["track_titles"] * titles_score
        + edition_weights["durations"] * durations_score
    )
    if year_score is not None:
        edition_total += edition_weights["year"] * year_score
    edition_total /= edition_weight

    if candidate.match_type == "release_group":
        total *= 0.97
        warnings.append("representative release group, not an exact release")
    if compilation and "compilation" not in candidate_type:
        total = min(total, 0.80)
    if album.ambiguous_name:
        warnings.append("catalogue album name is ambiguous")

    return ScoreBreakdown(
        total=max(0.0, min(1.0, total)),
        title=title_score,
        artist=artist_score,
        track_count=track_count_score,
        track_titles=titles_score,
        durations=durations_score,
        year=year_score,
        identity=identity_total,
        edition=edition_total,
        reasons=tuple(reasons),
        warnings=tuple(warnings),
    )


def _candidate_group_id(candidate: ProviderCandidate) -> Optional[str]:
    if candidate.match_type == "release_group":
        return candidate.mbid
    return candidate.release_group_id


def _same_release_group(left: ScoredCandidate,
                        right: ScoredCandidate) -> bool:
    left_group = _candidate_group_id(left.candidate)
    right_group = _candidate_group_id(right.candidate)
    return left_group is not None and left_group == right_group


def _different_album_identity(left: ScoredCandidate,
                              right: ScoredCandidate) -> bool:
    return (
        normalize_compare_text(left.candidate.title)
        != normalize_compare_text(right.candidate.title)
        or normalize_compare_text(left.candidate.artist)
        != normalize_compare_text(right.candidate.artist)
    )


def decide_match(album: CatalogueAlbum,
                 candidates: Iterable[ProviderCandidate], *,
                 accept_threshold: float = 0.86,
                 review_threshold: float = 0.55,
                 margin: float = 0.08,
                 identity_strong: float = 0.90,
                 edition_strong: float = 0.80) -> AlbumMatch:
    scored = sorted(
        (ScoredCandidate(c, score_candidate(album, c)) for c in candidates),
        key=lambda item: item.total, reverse=True,
    )
    if not scored:
        return AlbumMatch(
            album=album, decision="none", best=None, alternatives=(),
            confidence=0.0, reasons=(), warnings=("no provider candidates",),
        )
    best = scored[0]
    second = scored[1] if len(scored) > 1 else None
    reasons = list(best.score.reasons)
    warnings = list(best.score.warnings)

    identity_confidence = best.score.identity
    edition_confidence = best.score.edition
    edition_uncertain = edition_confidence < edition_strong
    identity_conflict = (
        second is not None and _different_album_identity(best, second)
    )
    same_group = second is not None and _same_release_group(best, second)
    margin_violated = (
        second is not None and (best.total - second.total) < margin
    )

    if identity_conflict and margin_violated and not same_group:
        warnings.append(
            "a different album identity is too close to the best candidate"
        )
    compilation_mismatch = any(
        "compilation" in warning.casefold() for warning in warnings
    )

    if album.ambiguous_name:
        decision = "review" if best.total >= review_threshold else "none"
        warnings.append(
            "catalogue album name is ambiguous; manual review is required"
        )
    elif identity_conflict and margin_violated and not same_group:
        decision = "review"
        reasons.append(
            "conflicting album identities are within the confidence margin"
        )
    elif compilation_mismatch:
        decision = "review" if best.total >= review_threshold else "none"
        warnings.append(
            "compilation mismatch requires manual review"
        )
    elif identity_confidence >= identity_strong and best.total >= review_threshold:
        decision = "accepted"
        reasons.append(
            f"album identity confidence {identity_confidence:.2f} is strong"
        )
        if edition_uncertain:
            warnings.append(
                "edition is uncertain; representative release-group artwork "
                "may be used"
            )
    elif best.total >= accept_threshold and not margin_violated:
        decision = "accepted"
        reasons.append(
            f"confidence {best.total:.2f} meets the automatic acceptance threshold"
        )
    elif best.total >= review_threshold:
        decision = "review"
        reasons.append(
            f"confidence {best.total:.2f} requires manual review"
        )
    else:
        decision = "none"
        reasons.append("no candidate is strong enough to review")

    return AlbumMatch(
        album=album,
        decision=decision,
        best=best,
        alternatives=tuple(scored[1:6]),
        confidence=best.total,
        reasons=tuple(reasons),
        warnings=tuple(warnings),
        identity_confidence=identity_confidence,
        edition_confidence=edition_confidence,
        edition_uncertain=edition_uncertain,
        identity_conflict=identity_conflict,
    )


TRACK_TITLE_CONFIDENCE_CAP = 0.85


def score_track_title_candidate(album: CatalogueAlbum,
                                candidate: ProviderCandidate, *,
                                sampled: int, found: int) -> ScoreBreakdown:
    """Score a release found by searching for the album's track titles.

    Used when the album tag cannot identify the album (for example an album
    named after its artist).  Evidence is the share of sampled track titles
    the release contains, its full track list when looked up, the track count
    and the artist.  The result is capped so it is never auto-accepted.
    """
    reasons = []
    warnings = ["found by track titles; the album tag does not name this release"]
    found_share = (found / sampled) if sampled else 0.0
    reasons.append(f"{found} of {sampled} sampled track titles are on this release")

    artist_score = _best_artist_score(
        album.album_artists, album.track_artists, candidate.artist,
    )
    if artist_score >= 0.99:
        reasons.append("album artist matches")

    if candidate.track_count is not None and album.track_titles:
        expected = len(album.track_titles)
        delta = abs(expected - int(candidate.track_count))
        if delta == 0:
            track_count_score = 1.0
            reasons.append(f"track count matches ({expected})")
        else:
            track_count_score = max(
                0.0, 1.0 - delta / max(expected, int(candidate.track_count), 1),
            )
            warnings.append(
                f"track count differs ({expected} vs {candidate.track_count})"
            )
    else:
        track_count_score = 0.5
        warnings.append("track count unavailable for comparison")

    if candidate.track_titles and album.track_titles:
        _, matched = _greedy_title_score(album.track_titles, candidate.track_titles)
        denominator = min(len(album.track_titles), len(candidate.track_titles))
        titles_score = matched / denominator if denominator else 0.0
        reasons.append(
            f"{matched} of {len(album.track_titles)} track titles are on this release"
        )
    else:
        titles_score = found_share

    total = (
        0.35 * titles_score
        + 0.25 * found_share
        + 0.20 * track_count_score
        + 0.20 * artist_score
    )
    total = max(0.0, min(TRACK_TITLE_CONFIDENCE_CAP, total))
    return ScoreBreakdown(
        total=total,
        title=found_share,
        artist=artist_score,
        track_count=track_count_score,
        track_titles=titles_score,
        durations=0.0,
        year=None,
        identity=found_share,
        edition=track_count_score,
        reasons=tuple(reasons),
        warnings=tuple(warnings),
    )


def decide_track_title_match(album: CatalogueAlbum,
                             scored: Iterable[ScoredCandidate], *,
                             sampled: int,
                             review_threshold: float = 0.55) -> AlbumMatch:
    """Review-only decision for track-title candidates (never 'accepted')."""
    ordered = sorted(scored, key=lambda item: item.total, reverse=True)
    if not ordered:
        return AlbumMatch(
            album=album, decision="none", best=None, alternatives=(),
            confidence=0.0, reasons=(),
            warnings=("no release contains the sampled track titles",),
        )
    best = ordered[0]
    reasons = list(best.score.reasons)
    warnings = list(best.score.warnings)
    enough_titles = best.score.identity * sampled >= min(2, sampled) - 1e-9
    if best.total >= review_threshold and enough_titles:
        decision = "review"
        reasons.append("a track-title match always needs your confirmation")
    else:
        decision = "none"
        reasons.append("no release is strong enough to review")
    return AlbumMatch(
        album=album,
        decision=decision,
        best=best,
        alternatives=tuple(ordered[1:6]),
        confidence=best.total,
        reasons=tuple(reasons),
        warnings=tuple(warnings),
        identity_confidence=best.score.identity,
        edition_confidence=best.score.edition,
        edition_uncertain=best.score.edition < 0.8,
        identity_conflict=False,
    )


def sample_track_titles(titles: Sequence[str], count: int = 3) -> tuple[str, ...]:
    """Pick distinctive catalogue track titles for a recording search.

    Longer titles are more distinctive; generic or very short titles are
    skipped.  The choice is deterministic so repeated searches hit the cache.
    """
    generic = {"intro", "outro", "interlude", "untitled", "bonus track",
               "hidden track", "reprise"}
    seen = set()
    pool = []
    for index, title in enumerate(titles):
        key = normalize_compare_text(title)
        if not key or key in seen or key in generic:
            continue
        seen.add(key)
        short = 1 if len(key) < 4 else 0
        pool.append((short, -len(key.split()), -len(key), index, title))
    pool.sort()
    return tuple(item[4] for item in pool[:max(0, count)])


# --- MusicBrainz and Cover Art Archive clients -----------------------------

def _artist_credit(value) -> str:
    if not isinstance(value, list):
        return ""
    parts = []
    for credit in value:
        if isinstance(credit, dict):
            name = credit.get("name") or (credit.get("artist") or {}).get("name")
            if name:
                parts.append(str(name))
            join = credit.get("joinphrase")
            if join:
                parts.append(str(join))
    return "".join(parts).strip()


def _year(value) -> Optional[int]:
    if not value:
        return None
    match = re.match(r"(\d{4})", str(value))
    return int(match.group(1)) if match else None


def _escape_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _release_type(group: dict) -> Optional[str]:
    if not isinstance(group, dict):
        return None
    parts = []
    primary = group.get("primary-type")
    if primary:
        parts.append(str(primary))
    for secondary in group.get("secondary-types") or []:
        if secondary and str(secondary) not in parts:
            parts.append(str(secondary))
    return "; ".join(parts) or None


class MusicBrainzClient:
    """MusicBrainz search/lookup with a one-request-per-second budget."""

    def __init__(self, *, transport: Optional[HttpTransport] = None,
                 base_url: str = MUSICBRAINZ_API,
                 user_agent: str = USER_AGENT,
                 maintainer_contact: Optional[str] = None,
                 rate_limiter: Optional[RateLimiter] = None,
                 cache: Optional[ProviderCache] = None,
                 cooldown: Optional[ProviderCooldown] = None,
                 timeout: float = MUSICBRAINZ_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.user_agent = (
            build_user_agent(maintainer_contact)
            if maintainer_contact else user_agent
        )
        self.transport = transport or HttpTransport(
            timeout=timeout, allowed_hosts=MUSICBRAINZ_HOSTS,
        )
        self.rate_limiter = rate_limiter or RateLimiter()
        self.cache = cache
        self.cooldown = cooldown or ProviderCooldown()

    def _request_json(self, path: str, params: Mapping[str, str], *,
                      ttl: float) -> dict:
        key = cache_key("musicbrainz", path, params)
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                try:
                    return json.loads(cached.payload)
                except ValueError:
                    pass
        # A "busy" pause no longer than the normal gap between requests is
        # simply waited out; anything longer is reported at once.
        if self.cooldown.remaining() > self.rate_limiter.min_interval:
            self.cooldown.check("MusicBrainz")
        self.rate_limiter.wait()
        self.rate_limiter.pause(self.cooldown.remaining())
        url = f"{self.base_url}{path}?{urlencode(params)}"
        try:
            response = self.transport.get(
                url, headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json",
                },
            )
        except ProviderUnavailable as exc:
            # No answer in time: pause like any other outage so the requests
            # that would follow do not each wait for their own time-out.
            wait = self.cooldown.block(None)
            raise ProviderUnavailable(
                "MusicBrainz did not answer in time",
                retry_after=wait, provider="MusicBrainz",
                failure_kind="temporary_outage",
            ) from exc
        if response.status in (429, 503):
            wait = self.cooldown.block(response.retry_after)
            kind = "rate_limited" if response.status == 429 else "service_unavailable"
            raise ProviderThrottled(
                f"MusicBrainz rate limit reached (HTTP {response.status}; "
                f"retry after {wait:.0f}s)",
                retry_after=wait,
                provider="MusicBrainz",
                http_status=response.status,
                failure_kind=kind,
            )
        if response.status in (502, 504):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderUnavailable(
                f"MusicBrainz is temporarily unavailable (HTTP {response.status})",
                retry_after=wait,
                provider="MusicBrainz",
                http_status=response.status,
                failure_kind="temporary_outage",
            )
        if response.status != 200:
            raise ProviderResponseError(
                f"MusicBrainz returned HTTP {response.status}"
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderResponseError("MusicBrainz returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError("MusicBrainz returned an unexpected document")
        if self.cache is not None:
            self.cache.set(
                key, provider="musicbrainz",
                payload=json.dumps(payload, ensure_ascii=False),
                status="ok", ttl_seconds=ttl,
            )
        return payload

    def search_releases(self, album_name: str, artist: Optional[str] = None,
                        *, limit: int = 10) -> list[dict]:
        query = f'release:"{_escape_query(album_name)}"'
        if artist:
            query += f' AND artist:"{_escape_query(artist)}"'
        payload = self._request_json(
            "/release", {"query": query, "fmt": "json", "limit": str(limit)},
            ttl=30 * 24 * 3600,
        )
        releases = payload.get("releases") or []
        return [item for item in releases if isinstance(item, dict)]

    def search_release_groups(self, album_name: str, artist: Optional[str] = None,
                              *, limit: int = 10) -> list[dict]:
        query = f'releasegroup:"{_escape_query(album_name)}"'
        if artist:
            query += f' AND artist:"{_escape_query(artist)}"'
        payload = self._request_json(
            "/release-group", {"query": query, "fmt": "json", "limit": str(limit)},
            ttl=30 * 24 * 3600,
        )
        groups = payload.get("release-groups") or payload.get("release_groups") or []
        return [item for item in groups if isinstance(item, dict)]

    def search_recordings(self, track_title: str, artist: Optional[str] = None,
                          *, limit: int = 25) -> list[dict]:
        """Recordings with this title; each lists the releases it is on."""
        query = f'recording:"{_escape_query(track_title)}"'
        if artist:
            query += f' AND artist:"{_escape_query(artist)}"'
        payload = self._request_json(
            "/recording", {"query": query, "fmt": "json", "limit": str(limit)},
            ttl=30 * 24 * 3600,
        )
        recordings = payload.get("recordings") or []
        return [item for item in recordings if isinstance(item, dict)]

    def lookup_release(self, mbid: str) -> dict:
        return self._request_json(
            f"/release/{quote(mbid)}",
            {"inc": "recordings+artist-credits+labels", "fmt": "json"},
            ttl=30 * 24 * 3600,
        )

    def lookup_release_group(self, mbid: str) -> dict:
        return self._request_json(
            f"/release-group/{quote(mbid)}",
            {"inc": "artist-credits", "fmt": "json"},
            ttl=30 * 24 * 3600,
        )


def _select_cover_url(image: dict) -> Optional[str]:
    """Prefer 500px, then 1200px, then the original provider image."""
    thumbnails = image.get("thumbnails") or {}
    if isinstance(thumbnails, dict):
        for key in ("500", "large", "1200"):
            value = thumbnails.get(key)
            if isinstance(value, str) and value:
                return value
    value = image.get("image")
    return value if isinstance(value, str) and value else None


class CoverArtClient:
    """Cover Art Archive front-cover retrieval with destination allow-listing."""

    def __init__(self, *, transport: Optional[HttpTransport] = None,
                 base_url: str = COVER_ART_ARCHIVE,
                 user_agent: str = USER_AGENT,
                 maintainer_contact: Optional[str] = None,
                 cache: Optional[ProviderCache] = None,
                 cooldown: Optional[ProviderCooldown] = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 max_bytes: int = DEFAULT_IMAGE_MAX_BYTES):
        self.base_url = base_url.rstrip("/")
        self.user_agent = (
            build_user_agent(maintainer_contact)
            if maintainer_contact else user_agent
        )
        self.max_bytes = max_bytes
        self.transport = transport or HttpTransport(
            timeout=timeout, max_bytes=max_bytes,
            allowed_hosts=COVER_ART_HOSTS,
        )
        self.cache = cache
        self.cooldown = cooldown or ProviderCooldown()

    def _metadata(self, kind: str, mbid: str) -> Optional[dict]:
        path = f"/{kind}/{quote(mbid)}"
        key = cache_key("coverartarchive", path, {})
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                if cached.payload == "null":
                    return None
                try:
                    return json.loads(cached.payload)
                except ValueError:
                    pass
        self.cooldown.check("Cover Art Archive")
        response = self.transport.get(
            f"{self.base_url}{path}",
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json",
            },
        )
        if response.status == 404:
            if self.cache is not None:
                self.cache.set(
                    key, provider="coverartarchive", payload="null",
                    status="missing", ttl_seconds=7 * 24 * 3600,
                )
            return None
        if response.status in (429, 503):
            wait = self.cooldown.block(response.retry_after)
            kind = "rate_limited" if response.status == 429 else "service_unavailable"
            raise ProviderThrottled(
                f"Cover Art Archive rate limit reached (HTTP {response.status}; "
                f"retry after {wait:.0f}s)",
                retry_after=wait,
                provider="Cover Art Archive",
                http_status=response.status,
                failure_kind=kind,
            )
        if response.status in (502, 504):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderUnavailable(
                f"Cover Art Archive is temporarily unavailable "
                f"(HTTP {response.status})",
                retry_after=wait,
                provider="Cover Art Archive",
                http_status=response.status,
                failure_kind="temporary_outage",
            )
        if response.status != 200:
            raise ProviderResponseError(
                f"Cover Art Archive returned HTTP {response.status}"
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderResponseError(
                "Cover Art Archive returned invalid JSON"
            ) from exc
        if self.cache is not None:
            self.cache.set(
                key, provider="coverartarchive",
                payload=json.dumps(payload, ensure_ascii=False),
                status="ok", ttl_seconds=30 * 24 * 3600,
            )
        return payload

    def _front_endpoint_image(self, kind: str, mbid: str
                              ) -> tuple[bytes, str, str]:
        """Fall back to the documented /front[-500|-1200] endpoints."""
        last_error = None
        for suffix in ("/front-500", "/front-1200", "/front"):
            url = f"{self.base_url}/{kind}/{quote(mbid)}{suffix}"
            url = normalise_provider_http_url(url)
            self.cooldown.check("Cover Art Archive")
            response = self.transport.get(
                url, headers={"User-Agent": self.user_agent},
                max_bytes=self.max_bytes,
            )
            if response.status in (404, 405):
                last_error = ArtworkUnavailable("no front cover is available")
                continue
            if response.status in (429, 503):
                wait = self.cooldown.block(response.retry_after)
                kind = "rate_limited" if response.status == 429 else "service_unavailable"
                raise ProviderThrottled(
                    f"Cover Art Archive rate limit reached (HTTP {response.status}; "
                    f"retry after {wait:.0f}s)",
                    retry_after=wait,
                    provider="Cover Art Archive",
                    http_status=response.status,
                    failure_kind=kind,
                )
            if response.status in (502, 504):
                wait = self.cooldown.block(response.retry_after)
                raise ProviderUnavailable(
                    "Cover Art Archive is temporarily unavailable "
                    f"(HTTP {response.status})",
                    retry_after=wait,
                    provider="Cover Art Archive",
                    http_status=response.status,
                    failure_kind="temporary_outage",
                )
            if response.status != 200:
                raise ProviderResponseError(
                    f"artwork download returned HTTP {response.status}"
                )
            content_type = ""
            for key, value in response.headers.items():
                if key.lower() == "content-type":
                    content_type = value.split(";")[0].strip()
                    break
            if content_type and not content_type.lower().startswith("image/"):
                raise ArtworkUnavailable(
                    f"downloaded content is not an image ({content_type})"
                )
            return response.body, content_type, response.url
        raise last_error or ArtworkUnavailable("no front cover is available")

    def front_image(self, *, release_id: Optional[str] = None,
                    release_group_id: Optional[str] = None) -> tuple[bytes, str, str]:
        if bool(release_id) == bool(release_group_id):
            raise ValueError("exactly one of release_id or release_group_id is required")
        kind = "release" if release_id else "release-group"
        mbid = release_id or release_group_id
        metadata = self._metadata(kind, mbid)
        if not metadata:
            raise ArtworkUnavailable("no Cover Art Archive entry is available")
        images = metadata.get("images") or []
        fronts = [
            image for image in images
            if isinstance(image, dict) and image.get("front") is True
        ]
        if not fronts:
            return self._front_endpoint_image(kind, mbid)
        image = fronts[0]
        url = _select_cover_url(image)
        if not url:
            raise ArtworkUnavailable("front cover has no image URL")
        url = urljoin(f"{self.base_url}/", url)
        url = normalise_provider_http_url(url)
        self.cooldown.check("Cover Art Archive")
        response = self.transport.get(
            url, headers={"User-Agent": self.user_agent},
            max_bytes=self.max_bytes,
        )
        if response.status in (429, 503):
            wait = self.cooldown.block(response.retry_after)
            kind = "rate_limited" if response.status == 429 else "service_unavailable"
            raise ProviderThrottled(
                f"Cover Art Archive rate limit reached (HTTP {response.status}; "
                f"retry after {wait:.0f}s)",
                retry_after=wait,
                provider="Cover Art Archive",
                http_status=response.status,
                failure_kind=kind,
            )
        if response.status in (502, 504):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderUnavailable(
                f"Cover Art Archive is temporarily unavailable "
                f"(HTTP {response.status})",
                retry_after=wait,
                provider="Cover Art Archive",
                http_status=response.status,
                failure_kind="temporary_outage",
            )
        if response.status != 200:
            raise ProviderResponseError(
                f"artwork download returned HTTP {response.status}"
            )
        content_type = ""
        for key, value in response.headers.items():
            if key.lower() == "content-type":
                content_type = value.split(";")[0].strip()
                break
        return response.body, content_type, url


# --- provider response conversion ------------------------------------------

def candidates_from_release_search(releases: Sequence[dict]) -> list[ProviderCandidate]:
    result = []
    for release in releases:
        mbid = release.get("id")
        title = release.get("title")
        if not mbid or not title:
            continue
        group = release.get("release-group") or {}
        label_info = release.get("label-info") or []
        label = None
        if isinstance(label_info, list) and label_info:
            first = label_info[0]
            if isinstance(first, dict):
                label = (first.get("label") or {}).get("name")
        result.append(ProviderCandidate(
            provider="musicbrainz",
            match_type="release",
            mbid=str(mbid),
            title=str(title),
            artist=_artist_credit(release.get("artist-credit")),
            year=_year(release.get("date")),
            release_group_id=group.get("id"),
            release_type=_release_type(group),
            country=release.get("country"),
            label=label,
            track_count=release.get("track-count"),
            source_url=f"https://musicbrainz.org/release/{mbid}",
        ))
    return result


def candidates_from_release_group_search(groups: Sequence[dict]) -> list[ProviderCandidate]:
    result = []
    for group in groups:
        mbid = group.get("id")
        title = group.get("title")
        if not mbid or not title:
            continue
        release_type = _release_type(group)
        result.append(ProviderCandidate(
            provider="musicbrainz",
            match_type="release_group",
            mbid=str(mbid),
            title=str(title),
            artist=_artist_credit(group.get("artist-credit")),
            year=_year(group.get("first-release-date")),
            release_group_id=str(mbid),
            release_type=release_type,
            track_count=None,
            source_url=f"https://musicbrainz.org/release-group/{mbid}",
        ))
    return result


def candidate_from_release_lookup(payload: dict,
                                  fallback: Optional[ProviderCandidate] = None
                                  ) -> Optional[ProviderCandidate]:
    mbid = payload.get("id")
    title = payload.get("title")
    if not mbid or not title:
        return None
    group = payload.get("release-group") or {}
    media = payload.get("media") or []
    titles = []
    durations = []
    for medium in media:
        if not isinstance(medium, dict):
            continue
        for track in medium.get("tracks") or []:
            if not isinstance(track, dict):
                continue
            titles.append(str(track.get("title") or ""))
            length = track.get("length")
            durations.append(int(length) if isinstance(length, int) else None)
    label_info = payload.get("label-info") or []
    label = None
    if isinstance(label_info, list) and label_info:
        first = label_info[0]
        if isinstance(first, dict):
            label = (first.get("label") or {}).get("name")
    return ProviderCandidate(
        provider="musicbrainz",
        match_type="release",
        mbid=str(mbid),
        title=str(title),
        artist=_artist_credit(payload.get("artist-credit")),
        year=_year(payload.get("date")),
        release_group_id=group.get("id"),
        searched_group_id=fallback.release_group_id if fallback else None,
        release_type=(
            _release_type(group)
            or (fallback.release_type if fallback else None)
        ),
        country=payload.get("country") or (fallback.country if fallback else None),
        label=label or (fallback.label if fallback else None),
        track_count=len(titles) or (fallback.track_count if fallback else None),
        track_titles=tuple(titles),
        track_durations_ms=tuple(durations),
        source_url=f"https://musicbrainz.org/release/{mbid}",
    )


@dataclass(frozen=True)
class TrackTitleHit:
    """One release found by searching for a catalogue track title."""

    candidate: ProviderCandidate
    group_id: str
    status: Optional[str] = None


def releases_from_recording_search(recordings: Sequence[dict]
                                   ) -> list[TrackTitleHit]:
    """Flatten a recording search into the releases those recordings are on."""
    hits = []
    for recording in recordings:
        if not isinstance(recording, dict):
            continue
        artist = _artist_credit(recording.get("artist-credit"))
        for release in recording.get("releases") or []:
            if not isinstance(release, dict):
                continue
            mbid = release.get("id")
            title = release.get("title")
            group = release.get("release-group") or {}
            group_id = group.get("id") if isinstance(group, dict) else None
            if not mbid or not title or not group_id:
                continue
            release_artist = _artist_credit(release.get("artist-credit")) or artist
            hits.append(TrackTitleHit(
                candidate=ProviderCandidate(
                    provider="musicbrainz",
                    match_type="release",
                    mbid=str(mbid),
                    title=str(title),
                    artist=release_artist,
                    year=_year(release.get("date")),
                    release_group_id=str(group_id),
                    release_type=_release_type(group),
                    country=release.get("country"),
                    track_count=release.get("track-count"),
                    source_url=f"https://musicbrainz.org/release/{mbid}",
                ),
                group_id=str(group_id),
                status=release.get("status"),
            ))
    return hits


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
