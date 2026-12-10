"""Apple iTunes Search API as a second album-cover source.

Used when MusicBrainz is busy or finds no strong match.  It needs no key.
Apple asks for about 20 calls a minute at most, so requests are spaced 3 s
apart and every response is cached.  Matches from this source are always left
for the owner to confirm; nothing here applies artwork by itself, writes to
the SR11 or sends anything beyond the album title, artist or a track title.
"""
from __future__ import annotations

from dataclasses import replace
import json
import re
from typing import Mapping, Optional, Sequence
from urllib.parse import urlencode

from .metadata import (
    DEFAULT_IMAGE_MAX_BYTES,
    DEFAULT_TIMEOUT,
    USER_AGENT,
    ArtworkUnavailable,
    HttpTransport,
    ProviderCache,
    ProviderCandidate,
    ProviderCooldown,
    ProviderResponseError,
    ProviderThrottled,
    ProviderUnavailable,
    RateLimiter,
    build_user_agent,
    cache_key,
)


ITUNES_API = "https://itunes.apple.com"
ITUNES_HOSTS = ("itunes.apple.com",)
ITUNES_ARTWORK_HOSTS = ("mzstatic.com",)
ITUNES_MIN_INTERVAL = 3.0
ITUNES_ARTWORK_SIZE = 1200
PROVIDER = "itunes"
MATCH_TYPE = "album"

_ARTWORK_SIZE = re.compile(r"/\d+x\d+(bb|cc|sr)?\.(jpg|jpeg|png|webp)$", re.IGNORECASE)


def artwork_url(url: Optional[str], size: int = ITUNES_ARTWORK_SIZE) -> Optional[str]:
    """Turn Apple's 100 px artwork URL into a larger JPEG of the same cover."""
    if not isinstance(url, str) or not url:
        return None
    return _ARTWORK_SIZE.sub(f"/{size}x{size}bb.jpg", url)


def _year(value) -> Optional[int]:
    match = re.match(r"(\d{4})", str(value or ""))
    return int(match.group(1)) if match else None


def candidate_from_collection(item: Mapping) -> Optional[ProviderCandidate]:
    collection_id = item.get("collectionId")
    title = item.get("collectionName")
    if not collection_id or not title:
        return None
    count = item.get("trackCount")
    return ProviderCandidate(
        provider=PROVIDER,
        match_type=MATCH_TYPE,
        mbid=str(collection_id),
        title=str(title),
        artist=str(item.get("artistName") or ""),
        year=_year(item.get("releaseDate")),
        release_type="Album",
        country=item.get("country"),
        label=None,
        track_count=int(count) if isinstance(count, int) else None,
        source_url=item.get("collectionViewUrl"),
        artwork_url=artwork_url(item.get("artworkUrl100")),
    )


class ITunesClient:
    """Album search, track lookup and cover download from Apple."""

    def __init__(self, *, transport: Optional[HttpTransport] = None,
                 artwork_transport: Optional[HttpTransport] = None,
                 base_url: str = ITUNES_API,
                 user_agent: str = USER_AGENT,
                 maintainer_contact: Optional[str] = None,
                 rate_limiter: Optional[RateLimiter] = None,
                 cache: Optional[ProviderCache] = None,
                 cooldown: Optional[ProviderCooldown] = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 max_bytes: int = DEFAULT_IMAGE_MAX_BYTES):
        self.base_url = base_url.rstrip("/")
        self.user_agent = (
            build_user_agent(maintainer_contact)
            if maintainer_contact else user_agent
        )
        self.transport = transport or HttpTransport(
            timeout=timeout, allowed_hosts=ITUNES_HOSTS,
        )
        self.artwork_transport = artwork_transport or HttpTransport(
            timeout=timeout, max_bytes=max_bytes,
            allowed_hosts=ITUNES_ARTWORK_HOSTS,
        )
        self.max_bytes = max_bytes
        self.rate_limiter = rate_limiter or RateLimiter(ITUNES_MIN_INTERVAL)
        self.cache = cache
        self.cooldown = cooldown or ProviderCooldown(default_seconds=30.0)

    def _request_json(self, path: str, params: Mapping[str, str]) -> dict:
        key = cache_key(PROVIDER, path, params)
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                try:
                    return json.loads(cached.payload)
                except ValueError:
                    pass
        self.cooldown.check("Apple")
        self.rate_limiter.wait()
        response = self.transport.get(
            f"{self.base_url}{path}?{urlencode(params)}",
            headers={"User-Agent": self.user_agent, "Accept": "application/json"},
        )
        if response.status in (403, 429, 503):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderThrottled(
                f"Apple asked Tonearm to slow down (HTTP {response.status})",
                retry_after=wait, provider="Apple",
                http_status=response.status,
                failure_kind="rate_limited" if response.status != 503
                else "service_unavailable",
            )
        if response.status in (500, 502, 504):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderUnavailable(
                f"Apple's search is temporarily unavailable (HTTP {response.status})",
                retry_after=wait, provider="Apple",
                http_status=response.status, failure_kind="temporary_outage",
            )
        if response.status != 200:
            raise ProviderResponseError(f"Apple search returned HTTP {response.status}")
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderResponseError("Apple search returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError("Apple search returned an unexpected document")
        if self.cache is not None:
            self.cache.set(
                key, provider=PROVIDER,
                payload=json.dumps(payload, ensure_ascii=False),
                status="ok", ttl_seconds=30 * 24 * 3600,
            )
        return payload

    @staticmethod
    def _results(payload: Mapping) -> list[dict]:
        return [item for item in payload.get("results") or []
                if isinstance(item, dict)]

    def search_albums(self, album_name: str, artist: Optional[str] = None,
                      *, limit: int = 10) -> list[ProviderCandidate]:
        term = " ".join(part for part in (artist, album_name) if part)
        payload = self._request_json("/search", {
            "term": term, "media": "music", "entity": "album",
            "limit": str(limit),
        })
        result = []
        for item in self._results(payload):
            if item.get("wrapperType") not in (None, "collection"):
                continue
            candidate = candidate_from_collection(item)
            if candidate is not None:
                result.append(candidate)
        return result

    def search_songs(self, track_title: str, artist: Optional[str] = None,
                     *, limit: int = 25) -> list[ProviderCandidate]:
        """Albums containing a song with this title (one entry per song)."""
        term = " ".join(part for part in (artist, track_title) if part)
        payload = self._request_json("/search", {
            "term": term, "media": "music", "entity": "song",
            "limit": str(limit),
        })
        result = []
        for item in self._results(payload):
            if item.get("wrapperType") not in (None, "track"):
                continue
            candidate = candidate_from_collection(item)
            if candidate is not None:
                result.append(candidate)
        return result

    def album_tracks(self, candidate: ProviderCandidate) -> ProviderCandidate:
        """Add the album's track titles (for comparison with the catalogue)."""
        payload = self._request_json("/lookup", {
            "id": candidate.mbid, "entity": "song", "limit": "200",
        })
        titles = []
        durations = []
        for item in self._results(payload):
            if item.get("wrapperType") != "track":
                continue
            name = item.get("trackName")
            if not name:
                continue
            titles.append(str(name))
            millis = item.get("trackTimeMillis")
            durations.append(int(millis) if isinstance(millis, int) else None)
        if not titles:
            return candidate
        return replace(
            candidate,
            track_titles=tuple(titles),
            track_durations_ms=tuple(durations),
            track_count=candidate.track_count or len(titles),
        )

    def front_image(self, candidate: ProviderCandidate) -> tuple[bytes, str, str]:
        url = candidate.artwork_url
        if not url:
            raise ArtworkUnavailable("Apple has no cover for this album")
        self.cooldown.check("Apple")
        response = self.artwork_transport.get(
            url, headers={"User-Agent": self.user_agent},
            max_bytes=self.max_bytes,
        )
        if response.status == 404:
            raise ArtworkUnavailable("Apple has no cover for this album")
        if response.status in (403, 429, 503):
            wait = self.cooldown.block(response.retry_after)
            raise ProviderThrottled(
                f"Apple asked Tonearm to slow down (HTTP {response.status})",
                retry_after=wait, provider="Apple",
                http_status=response.status, failure_kind="rate_limited",
            )
        if response.status != 200:
            raise ProviderResponseError(
                f"Apple artwork download returned HTTP {response.status}"
            )
        content_type = ""
        for key, value in response.headers.items():
            if key.lower() == "content-type":
                content_type = value.split(";")[0].strip()
                break
        return response.body, content_type, url

