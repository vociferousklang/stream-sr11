"""Album artwork enrichment orchestration.

The service reads the published catalogue, queries public metadata providers,
scores candidates, imports strong matches through the existing ArtworkStore and
records provenance.  It never touches the SR11, the playback service or the
owner's music files.

Matching is conservative: only strong, unambiguous candidates are imported
automatically.  Ambiguous candidates are returned for manual review.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import threading
import time
from typing import Callable, Iterable, Optional

from .artwork import (
    AlbumEnrichment,
    ArtworkError,
    ArtworkStore,
    ArtworkValidationError,
    album_key,
)
from .itunes import ITunesClient
from .metadata import (
    ArtworkUnavailable,
    CoverArtClient,
    MusicBrainzClient,
    MetadataError,
    ProviderCache,
    ProviderCooldown,
    ProviderThrottled,
    ProviderUnavailable,
    USER_AGENT,
    AlbumMatch,
    CatalogueAlbum,
    ProviderCandidate,
    ScoredCandidate,
    album_named_after_artist,
    candidates_from_release_group_search,
    clean_album_search_title,
    decide_track_title_match,
    releases_from_recording_search,
    sample_track_titles,
    score_track_title_candidate,
    candidates_from_release_search,
    candidate_from_release_lookup,
    decide_match,
)


class EnrichmentError(RuntimeError):
    """Base error for artwork enrichment."""


class EnrichmentUnavailable(EnrichmentError):
    """The cached library or artwork store is unavailable."""


@dataclass
class EnrichmentProgress:
    total: int = 0
    processed: int = 0
    found: int = 0
    ambiguous: int = 0
    unavailable: int = 0
    failed: int = 0
    skipped: int = 0
    current_album_id: Optional[int] = None
    current_album_name: Optional[str] = None
    cancelled: bool = False
    finished: bool = False
    message: Optional[str] = None
    paused: bool = False
    provider: Optional[str] = None
    provider_status: Optional[str] = None
    failure_kind: Optional[str] = None
    resume_in_seconds: float = 0.0

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "processed": self.processed,
            "found": self.found,
            "ambiguous": self.ambiguous,
            "unavailable": self.unavailable,
            "failed": self.failed,
            "skipped": self.skipped,
            "current_album_id": self.current_album_id,
            "current_album_name": self.current_album_name,
            "cancelled": self.cancelled,
            "finished": self.finished,
            "message": self.message,
            "paused": self.paused,
            "provider": self.provider,
            "provider_status": self.provider_status,
            "failure_kind": self.failure_kind,
            "resume_in_seconds": round(self.resume_in_seconds, 2),
        }


@dataclass(frozen=True)
class AlbumEnrichmentResult:
    album_id: int
    album_name: str
    status: str  # accepted | review | none | unavailable | failed | skipped
    confidence: float = 0.0
    match_type: Optional[str] = None
    mbid: Optional[str] = None
    artwork_imported: bool = False
    message: Optional[str] = None
    match: Optional[AlbumMatch] = None
    provider_outage: bool = False
    failure_kind: Optional[str] = None
    provider: Optional[str] = None
    http_status: Optional[int] = None
    retry_after: Optional[float] = None

    def as_dict(self) -> dict:
        return {
            "album_id": self.album_id,
            "album_name": self.album_name,
            "status": self.status,
            "confidence": round(self.confidence, 4),
            "match_type": self.match_type,
            "mbid": self.mbid,
            "artwork_imported": self.artwork_imported,
            "message": self.message,
            "provider_outage": self.provider_outage,
            "failure_kind": self.failure_kind,
            "provider": self.provider,
            "http_status": self.http_status,
            "retry_after": self.retry_after,
            "match": self.match.as_dict() if self.match else None,
        }


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


class ArtworkEnrichmentService:
    """Provider-backed artwork enrichment over one cached catalogue."""

    def __init__(self, *, cached_library, artwork_db_path=None,
                 artwork_dir=None, cache_path=None,
                 provider: Optional[MusicBrainzClient] = None,
                 cover_art: Optional[CoverArtClient] = None,
                 cache: Optional[ProviderCache] = None,
                 accept_threshold: float = 0.86,
                 review_threshold: float = 0.55,
                 margin: float = 0.08,
                 lookup_limit: int = 10,
                 detail_lookup_limit: int = 3,
                 track_title_samples: int = 3,
                 no_match_retry_days: float = 30.0,
                 user_agent: str = USER_AGENT,
                 maintainer_contact: Optional[str] = None,
                 cooldown: Optional[ProviderCooldown] = None,
                 clock: Callable[[], datetime] = _default_clock,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 max_throttle_attempts: int = 3,
                 busy_cooldown_seconds: float = 10.0,
                 interactive_wait_budget: float = 45.0,
                 apple=None,
                 apple_enabled: bool = False,
                 backoff_base_seconds: float = 2.0,
                 backoff_max_seconds: float = 300.0,
                 max_image_bytes: int = 12 * 1024 * 1024):
        self.cached = cached_library
        self.artwork_db_path = artwork_db_path or getattr(
            cached_library, "artwork_db_path", None,
        )
        self.artwork_dir = artwork_dir or getattr(
            cached_library, "artwork_dir", None,
        )
        if not self.artwork_db_path or not self.artwork_dir:
            raise ValueError("artwork database and directory are required")
        self.accept_threshold = float(accept_threshold)
        self.review_threshold = float(review_threshold)
        self.margin = float(margin)
        self.lookup_limit = int(lookup_limit)
        self.detail_lookup_limit = int(detail_lookup_limit)
        self.track_title_samples = max(1, int(track_title_samples))
        self.no_match_retry_days = max(0.0, float(no_match_retry_days))
        self.user_agent = user_agent
        self.maintainer_contact = maintainer_contact
        self._monotonic = monotonic
        self._sleep = sleep
        self.max_throttle_attempts = max(1, int(max_throttle_attempts))
        self.interactive_wait_budget = max(0.0, float(interactive_wait_budget))
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.backoff_max_seconds = max(0.0, float(backoff_max_seconds))
        # MusicBrainz answers 503 "server is busy" under general load, usually
        # without Retry-After; a short default pause is enough and keeps a
        # single-album search usable.  Retry-After is honoured when sent.
        self.cooldown = cooldown or ProviderCooldown(
            clock=monotonic, default_seconds=busy_cooldown_seconds,
        )
        self.clock = clock
        self.max_image_bytes = int(max_image_bytes)
        self._lock = threading.RLock()
        self._artwork: Optional[ArtworkStore] = None
        self._cache = cache
        self._owns_cache = False
        if self._cache is None and cache_path is not None:
            self._cache = ProviderCache(cache_path)
            self._owns_cache = True
        self.provider = provider or MusicBrainzClient(
            user_agent=user_agent, cache=self._cache,
            maintainer_contact=maintainer_contact,
            cooldown=self.cooldown,
        )
        self.cover_art = cover_art or CoverArtClient(
            user_agent=user_agent, cache=self._cache,
            maintainer_contact=maintainer_contact,
            cooldown=self.cooldown,
            max_bytes=max_image_bytes,
        )
        # Apple's iTunes catalogue is a second, opt-in source used only by
        # the owner's own searches; its matches always need confirmation.
        if apple is None and apple_enabled:
            apple = ITunesClient(
                user_agent=user_agent, cache=self._cache,
                maintainer_contact=maintainer_contact,
                max_bytes=max_image_bytes,
            )
        self.apple = apple

    # --- lifecycle -----------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if self._artwork is not None:
                try:
                    self._artwork.close()
                finally:
                    self._artwork = None
            if self._owns_cache and self._cache is not None:
                try:
                    self._cache.close()
                finally:
                    self._cache = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _artwork_store(self) -> ArtworkStore:
        with self._lock:
            if self._artwork is None:
                self._artwork = ArtworkStore(
                    self.artwork_db_path, self.artwork_dir,
                ).open()
                reload = getattr(self.cached, "reload_artwork", None)
                if callable(reload):
                    reload()
            return self._artwork

    # --- catalogue access ---------------------------------------------

    def _catalogue_album(self, album_id: int) -> tuple[CatalogueAlbum, dict]:
        try:
            detail = self.cached.album(album_id)
        except Exception as exc:
            raise EnrichmentUnavailable(
                f"album {album_id} is unavailable: {exc}"
            ) from exc
        album = detail.get("album") or {}
        tracks = detail.get("tracks") or []
        album_artists = tuple(sorted({
            track.get("album_artist") for track in tracks
            if track.get("album_artist")
        }))
        track_artists = tuple(sorted({
            track.get("artist") for track in tracks
            if track.get("artist")
        }))
        titles = tuple(
            str(track.get("title") or "") for track in tracks
        )
        durations = tuple(
            track.get("duration_ms") for track in tracks
        )
        year = None
        for track in tracks:
            raw = track.get("year")
            if isinstance(raw, int):
                year = raw
                break
        return CatalogueAlbum(
            album_id=int(album_id),
            name=str(album.get("name") or ""),
            album_artists=album_artists,
            track_artists=track_artists,
            track_titles=titles,
            track_durations_ms=durations,
            year=year,
            ambiguous_name=bool(album.get("ambiguous")),
        ), detail

    def _profile_key(self) -> str:
        try:
            return str(self.cached.stats()["profile_key"])
        except Exception:
            return str(getattr(self.cached, "profile_key", ""))

    def _identity_key(self, album_id: int) -> str:
        method = getattr(self.cached, "album_identity_key", None)
        if callable(method):
            key = method(album_id)
            if key:
                return key
        album = self.cached.album(album_id)["album"]
        return album_key(self._profile_key(), str(album["name"]))

    def _query_artist(self, album: CatalogueAlbum) -> Optional[str]:
        if album.album_artists:
            return album.album_artists[0]
        if not album.track_artists:
            return None
        if len(album.track_artists) >= 4:
            return None
        counts: dict[str, int] = {}
        for name in album.track_artists:
            counts[name] = counts.get(name, 0) + 1
        return max(counts, key=counts.get)

    # --- candidate discovery ------------------------------------------

    def find_candidates(self, album_id: int, *,
                        title: Optional[str] = None,
                        artist: Optional[str] = None,
                        track_title_fallback: bool = True) -> AlbumMatch:
        """Search MusicBrainz for one album.

        ``title``/``artist`` let the owner search with their own terms (the
        catalogue is not changed).  Disc and edition noise such as "CD1" or
        "(Remastered)" is removed from the query.  Albums whose tag is just
        the artist's name, or whose title search finds nothing usable, are
        searched by their track titles; those matches are review-only.
        Releases the owner rejected for this album are never offered again.
        """
        album, _ = self._catalogue_album(album_id)
        rejected = self._rejected_ids(album_id)
        custom = bool((title or "").strip() or (artist or "").strip())
        if custom:
            overrides = {}
            if (title or "").strip():
                overrides["name"] = title.strip()
            if (artist or "").strip():
                overrides["album_artists"] = (artist.strip(),)
            search_album = replace(album, **overrides)
            query_artist = (
                artist.strip() if (artist or "").strip()
                else self._query_artist(album)
            )
        else:
            search_album = album
            query_artist = self._query_artist(album)

        artists = album.album_artists + album.track_artists
        named_after_artist = (
            not (title or "").strip()
            and album_named_after_artist(album.name, artists)
        )

        match = self._find_by_title(search_album, query_artist, rejected)
        if named_after_artist and match.decision == "accepted":
            # A self-titled album ("Calm Harbour", "1984") is a real title,
            # but a tag that merely repeats the artist can also hide a
            # compilation.  Only accept it automatically when the track list
            # agrees; otherwise it needs the owner's confirmation.
            if match.best is None or match.best.score.track_titles < 0.6:
                match = replace(
                    match, decision="review",
                    reasons=match.reasons + (
                        "the album tag repeats the artist name and the track "
                        "list does not confirm this release",
                    ),
                )
        if match.decision == "accepted" or custom or len(album.track_titles) < 2:
            return match
        if not (named_after_artist or track_title_fallback):
            return match

        by_tracks = self._find_by_track_titles(album, query_artist, rejected)
        if by_tracks.best is None:
            return match
        if by_tracks.decision == "review" or match.best is None:
            extra = tuple(
                item for item in (match.best, *match.alternatives)
                if item is not None
                and item.candidate.identity not in {
                    c.candidate.identity
                    for c in (by_tracks.best, *by_tracks.alternatives)
                }
            )
            return replace(
                by_tracks,
                alternatives=(by_tracks.alternatives + extra)[:8],
            )
        return match

    def search_album(self, album_id: int, *, title: Optional[str] = None,
                     artist: Optional[str] = None) -> AlbumMatch:
        """``find_candidates`` for the app: waits out short busy periods.

        A MusicBrainz "busy" reply pauses the provider briefly.  Rather than
        failing the owner's search, wait (within ``interactive_wait_budget``)
        and try again; requests that already succeeded come from the cache.
        """
        if self.apple is None:
            return self._with_busy_retry(
                lambda: self.find_candidates(album_id, title=title, artist=artist)
            )
        musicbrainz_error = None
        try:
            match = self._with_busy_retry(
                lambda: self.find_candidates(
                    album_id, title=title, artist=artist,
                ),
                budget=min(self.interactive_wait_budget, 15.0),
            )
        except (ProviderThrottled, ProviderUnavailable, MetadataError) as exc:
            match = None
            musicbrainz_error = exc
        if match is not None and match.decision == "accepted":
            return match
        try:
            apple_match = self._find_on_apple(album_id, title=title, artist=artist)
        except (ProviderThrottled, ProviderUnavailable, MetadataError):
            if match is None:
                raise musicbrainz_error
            return match
        if match is None:
            if apple_match.best is None and musicbrainz_error is not None:
                raise musicbrainz_error
            note = (
                "MusicBrainz is busy; showing results from Apple"
                if musicbrainz_error is not None else None
            )
            return replace(
                apple_match,
                warnings=apple_match.warnings + ((note,) if note else ()),
            )
        return _merge_matches(match, apple_match, self.review_threshold)

    def apply_album_candidate(self, album_id: int, candidate_id: str, *,
                              title: Optional[str] = None,
                              artist: Optional[str] = None
                              ) -> AlbumEnrichmentResult:
        def run():
            match = None
            if candidate_id.startswith("itunes:"):
                match = self.search_album(album_id, title=title, artist=artist)
            return self.apply_candidate(
                album_id, candidate_id, match=match, title=title, artist=artist,
            )
        return self._with_busy_retry(run)

    def _find_on_apple(self, album_id: int, *, title: Optional[str] = None,
                       artist: Optional[str] = None) -> AlbumMatch:
        """Apple candidates for one album; always review-only."""
        album, _ = self._catalogue_album(album_id)
        rejected = self._rejected_ids(album_id)
        query_artist = (artist or "").strip() or self._query_artist(album)
        search_album = album
        if (title or "").strip():
            search_album = replace(search_album, name=title.strip())
        if (artist or "").strip():
            search_album = replace(search_album, album_artists=(artist.strip(),))
        named = (
            not (title or "").strip()
            and album_named_after_artist(
                album.name, album.album_artists + album.track_artists,
            )
        )
        if named:
            sample = sample_track_titles(album.track_titles, self.track_title_samples)
            hits: dict[str, dict] = {}
            for track_title in sample:
                for candidate in self.apple.search_songs(track_title, query_artist):
                    if self._is_rejected(candidate, rejected):
                        continue
                    entry = hits.setdefault(
                        candidate.mbid, {"titles": set(), "candidate": candidate},
                    )
                    entry["titles"].add(track_title)
            ranked = sorted(
                hits.values(),
                key=lambda entry: (-len(entry["titles"]), entry["candidate"].mbid),
            )[: self.lookup_limit]
            scored = []
            for index, entry in enumerate(ranked):
                candidate = entry["candidate"]
                if index < 2 and len(entry["titles"]) >= 2:
                    candidate = self.apple.album_tracks(candidate)
                scored.append(ScoredCandidate(candidate, score_track_title_candidate(
                    album, candidate,
                    sampled=len(sample), found=len(entry["titles"]),
                )))
            return decide_track_title_match(
                album, scored, sampled=len(sample),
                review_threshold=self.review_threshold,
            )

        candidates = [
            c for c in self.apple.search_albums(
                clean_album_search_title(search_album.name), query_artist,
                limit=self.lookup_limit,
            )
            if not self._is_rejected(c, rejected)
        ]
        candidates.sort(
            key=lambda c: _preliminary_score(search_album, c), reverse=True,
        )
        refined = [
            self.apple.album_tracks(c) if index < 2 else c
            for index, c in enumerate(candidates)
        ]
        match = decide_match(
            search_album, refined,
            accept_threshold=self.accept_threshold,
            review_threshold=self.review_threshold,
            margin=self.margin,
        )
        if match.decision == "accepted":
            match = replace(
                match, decision="review",
                reasons=match.reasons + (
                    "covers from Apple always need your confirmation",
                ),
            )
        return match

    def _with_busy_retry(self, action, *, budget: Optional[float] = None):
        budget = self.interactive_wait_budget if budget is None else budget
        waited = 0.0
        while True:
            try:
                result = action()
            except ProviderThrottled as exc:
                wait = max(float(exc.retry_after or 0.0), self.cooldown.remaining())
                wait = max(wait, 1.0)
                if waited + wait > budget:
                    raise
                self._sleep(wait)
                waited += wait
                continue
            if (
                isinstance(result, AlbumEnrichmentResult)
                and result.provider_outage
                and result.failure_kind in ("rate_limited", "service_unavailable", "cooldown")
            ):
                wait = max(float(result.retry_after or 0.0), self.cooldown.remaining(), 1.0)
                if waited + wait <= budget:
                    self._sleep(wait)
                    waited += wait
                    continue
            return result

    def _rejected_ids(self, album_id: int) -> frozenset:
        try:
            return self._artwork_store().rejected_album_releases(
                self._identity_key(album_id),
            )
        except Exception:
            return frozenset()

    @staticmethod
    def _is_rejected(candidate: ProviderCandidate, rejected: frozenset) -> bool:
        if not rejected:
            return False
        return (
            candidate.mbid in rejected
            or (candidate.release_group_id or "") in rejected
        )

    def _find_by_title(self, album: CatalogueAlbum, artist: Optional[str],
                       rejected: frozenset) -> AlbumMatch:
        query_title = clean_album_search_title(album.name)
        releases = self.provider.search_releases(
            query_title, artist, limit=self.lookup_limit,
        )
        groups = self.provider.search_release_groups(
            query_title, artist, limit=self.lookup_limit,
        )
        candidates = (
            candidates_from_release_search(releases)
            + candidates_from_release_group_search(groups)
        )
        candidates = [
            c for c in _dedupe_candidates(candidates)
            if not self._is_rejected(c, rejected)
        ]

        # Refine the strongest release candidates with track-level data.  A
        # lookup is only made when the search result is plausible, which keeps
        # the request budget small and polite.
        refined: list[ProviderCandidate] = []
        release_candidates = [
            c for c in candidates if c.match_type == "release"
        ]
        release_candidates.sort(
            key=lambda c: _preliminary_score(album, c), reverse=True,
        )
        looked_up = 0
        for candidate in release_candidates:
            if looked_up >= self.detail_lookup_limit:
                refined.append(candidate)
                continue
            if (
                candidate.track_count is not None
                and album.track_titles
                and abs(len(album.track_titles) - int(candidate.track_count)) > 6
            ):
                refined.append(candidate)
                continue
            try:
                payload = self.provider.lookup_release(candidate.mbid)
            except (ProviderUnavailable, ProviderThrottled, MetadataError):
                refined.append(candidate)
                continue
            detailed = candidate_from_release_lookup(payload, candidate)
            refined.append(detailed or candidate)
            looked_up += 1
        refined.extend(
            c for c in candidates if c.match_type != "release"
        )

        return decide_match(
            album, _dedupe_candidates(refined),
            accept_threshold=self.accept_threshold,
            review_threshold=self.review_threshold,
            margin=self.margin,
        )

    def _find_by_track_titles(self, album: CatalogueAlbum,
                              artist: Optional[str],
                              rejected: frozenset) -> AlbumMatch:
        sample = sample_track_titles(album.track_titles, self.track_title_samples)
        if not sample:
            return decide_track_title_match(album, (), sampled=0)
        search_recordings = getattr(self.provider, "search_recordings", None)
        if search_recordings is None:
            return decide_track_title_match(album, (), sampled=0)
        groups: dict[str, dict] = {}
        for track_title in sample:
            recordings = search_recordings(
                track_title, artist, limit=25,
            )
            for hit in releases_from_recording_search(recordings):
                if self._is_rejected(hit.candidate, rejected):
                    continue
                entry = groups.setdefault(
                    hit.group_id, {"titles": set(), "hits": []},
                )
                entry["titles"].add(track_title)
                entry["hits"].append(hit)

        expected = len(album.track_titles)

        def representative(entry) -> ProviderCandidate:
            def rank(hit):
                count = hit.candidate.track_count
                count_delta = (
                    abs(int(count) - expected) if count is not None else 999
                )
                return (
                    count_delta,
                    0 if (hit.status or "").casefold() == "official" else 1,
                    hit.candidate.year or 9999,
                    hit.candidate.mbid,
                )
            return min(entry["hits"], key=rank).candidate

        ranked = sorted(
            groups.values(),
            key=lambda entry: (
                -len(entry["titles"]),
                abs(int(representative(entry).track_count or 0) - expected),
                representative(entry).mbid,
            ),
        )[: self.lookup_limit]

        scored: list[ScoredCandidate] = []
        looked_up = 0
        for entry in ranked:
            candidate = representative(entry)
            if looked_up < self.detail_lookup_limit and len(entry["titles"]) >= 2:
                try:
                    payload = self.provider.lookup_release(candidate.mbid)
                except (ProviderUnavailable, ProviderThrottled, MetadataError):
                    payload = None
                if payload:
                    detailed = candidate_from_release_lookup(payload, candidate)
                    candidate = detailed or candidate
                looked_up += 1
            scored.append(ScoredCandidate(candidate, score_track_title_candidate(
                album, candidate,
                sampled=len(sample), found=len(entry["titles"]),
            )))
        return decide_track_title_match(
            album, scored, sampled=len(sample),
            review_threshold=self.review_threshold,
        )

    # --- artwork application ------------------------------------------

    def _download_for_candidate(self, candidate: ProviderCandidate, *,
                                prefer_release_group: bool = False
                                ) -> tuple[bytes, str, str, str, str]:
        if candidate.provider == "itunes":
            if self.apple is None:
                raise ArtworkUnavailable("Apple covers are not enabled")
            data, content_type, url = self.apple.front_image(candidate)
            if len(data) > self.max_image_bytes:
                raise ArtworkUnavailable("downloaded artwork exceeds the size limit")
            if content_type and not content_type.lower().startswith("image/"):
                raise ArtworkUnavailable(
                    f"downloaded content is not an image ({content_type})"
                )
            return data, content_type, url, "album", candidate.mbid
        group_id = (
            candidate.mbid
            if candidate.match_type == "release_group"
            else candidate.release_group_id
        )
        attempts = []
        if prefer_release_group and group_id:
            attempts.append(("release_group", group_id))
        if candidate.match_type == "release":
            attempts.append(("release", candidate.mbid))
        if group_id and ("release_group", group_id) not in attempts:
            attempts.append(("release_group", group_id))
        if not attempts:
            raise ArtworkUnavailable("no release or release group is available")

        last_error = None
        for match_type, mbid in attempts:
            try:
                if match_type == "release":
                    data, content_type, url = self.cover_art.front_image(
                        release_id=mbid,
                    )
                else:
                    data, content_type, url = self.cover_art.front_image(
                        release_group_id=mbid,
                    )
            except ArtworkUnavailable as exc:
                last_error = exc
                continue
            if len(data) > self.max_image_bytes:
                raise ArtworkUnavailable(
                    "downloaded artwork exceeds the size limit"
                )
            if content_type and not content_type.lower().startswith("image/"):
                raise ArtworkUnavailable(
                    f"downloaded content is not an image ({content_type})"
                )
            return data, content_type, url, match_type, mbid
        raise ArtworkUnavailable(
            str(last_error) if last_error else "no front cover is available"
        )

    def _import_candidate(self, album_id: int, album: CatalogueAlbum,
                          scored: ScoredCandidate, *,
                          user_selected: bool,
                          prefer_release_group: bool = False
                          ) -> AlbumEnrichmentResult:
        candidate = scored.candidate
        try:
            data, content_type, url, used_type, used_mbid = (
                self._download_for_candidate(
                    candidate, prefer_release_group=prefer_release_group,
                )
            )
        except ArtworkUnavailable as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="unavailable", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                message=str(exc), failure_kind="artwork_unavailable",
            )
        except ProviderThrottled as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="failed", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                message=str(exc), provider_outage=True,
                failure_kind=exc.failure_kind, provider=exc.provider,
                http_status=exc.http_status, retry_after=exc.retry_after,
            )
        except ProviderUnavailable as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="unavailable", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                message=str(exc), provider_outage=True,
                failure_kind=exc.failure_kind, provider=exc.provider,
                http_status=exc.http_status, retry_after=exc.retry_after,
            )
        except MetadataError as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="failed", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                message=str(exc), failure_kind="provider_error",
            )

        is_apple = candidate.provider == "itunes"
        source = "itunes" if is_apple else "coverartarchive"
        provenance = (
            f"{source}:{used_type}:{used_mbid};"
            f"candidate={candidate.match_type}:{candidate.mbid};"
            f"confidence={scored.total:.4f};"
            f"edition_uncertain={str(prefer_release_group).lower()};"
            f"retrieved={_iso(self.clock())}"
        )
        note_parts = list(scored.score.reasons + scored.score.warnings)
        if candidate.country:
            note_parts.append(f"country={candidate.country}")
        if candidate.release_type:
            note_parts.append(f"release_type={candidate.release_type}")
        note = "; ".join(note_parts)
        try:
            store = self._artwork_store()
            result = store.import_album_artwork_bytes(
                device_profile_key=self._profile_key(),
                album_name_exact=album.name,
                album_identity=self._identity_key(album_id),
                data=data,
                source=source,
                provenance=provenance,
                original_name=f"{used_mbid}.jpg",
                note=note,
                user_selected=user_selected,
            )
        except (ArtworkError, ArtworkValidationError, ValueError) as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="failed", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                message=f"artwork import failed: {exc}",
                failure_kind="artwork_invalid",
            )

        if getattr(result, "preserved_existing", False):
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name,
                status="skipped", confidence=scored.total,
                match_type=candidate.match_type, mbid=candidate.mbid,
                artwork_imported=False,
                message="existing manually selected artwork was preserved",
            )

        try:
            store.upsert_album_enrichment(AlbumEnrichment(
                album_key=self._identity_key(album_id),
                device_profile_key=self._profile_key(),
                album_name_exact=album.name,
                release_year=candidate.year,
                edition=candidate.release_type,
                label=candidate.label,
                musicbrainz_release_id=(
                    candidate.mbid
                    if candidate.match_type == "release" and not is_apple
                    else None
                ),
                musicbrainz_release_group_id=(
                    None if is_apple
                    else candidate.release_group_id
                    if candidate.match_type == "release"
                    else candidate.mbid
                ),
                artist_display=candidate.artist or None,
                artwork_provenance=provenance,
                source=source,
                confidence=scored.total,
                updated_at=_iso(self.clock()),
                note=note,
            ))
        except Exception:
            # Artwork is already safely imported; enrichment metadata is
            # optional and must not turn a successful import into a failure.
            pass

        self._refresh_artwork_view(album_id)
        return AlbumEnrichmentResult(
            album_id=album_id, album_name=album.name,
            status="accepted", confidence=scored.total,
            match_type=used_type, mbid=used_mbid,
            artwork_imported=True,
            message=(
                "imported the cover from Apple" if is_apple else
                f"imported {used_type} artwork from Cover Art Archive"
                f" ({url})"
            ),
        )

    def apply_candidate(self, album_id: int, candidate_id: str, *,
                        match: Optional[AlbumMatch] = None,
                        user_selected: bool = True,
                        title: Optional[str] = None,
                        artist: Optional[str] = None) -> AlbumEnrichmentResult:
        album, _ = self._catalogue_album(album_id)
        match = match or self.find_candidates(
            album_id, title=title, artist=artist,
        )
        scored = None
        for item in [match.best, *match.alternatives]:
            if item is not None and item.candidate.identity == candidate_id:
                scored = item
                break
        if scored is None:
            raise EnrichmentError(
                "the selected candidate is not part of this album's match set"
            )
        return self._import_candidate(
            album_id, album, scored, user_selected=user_selected,
        )

    def enrich_album(self, album_id: int, *, auto_accept: bool = True,
                     track_title_fallback: bool = True
                     ) -> AlbumEnrichmentResult:
        album, detail = self._catalogue_album(album_id)
        if detail.get("album", {}).get("artwork", {}).get("available"):
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="skipped",
                message="artwork is already present",
            )
        state = self._lookup_state(album_id)
        if state is not None and state.get("skip_lookup"):
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="skipped",
                message="online lookup is turned off for this album",
            )
        result = self._enrich_album_lookup(
            album_id, album, auto_accept=auto_accept,
            track_title_fallback=track_title_fallback,
        )
        if result.status in ("review", "unavailable") and not result.provider_outage:
            outcome = "review" if result.status == "review" else (
                "no_cover" if result.failure_kind == "artwork_unavailable"
                else "no_match"
            )
            self._record_outcome(album_id, album, outcome)
        elif result.status == "accepted":
            self._record_outcome(album_id, album, "accepted")
        return result

    def _lookup_state(self, album_id: int) -> Optional[dict]:
        try:
            return self._artwork_store().get_album_lookup_state(
                self._identity_key(album_id),
            )
        except Exception:
            return None

    def _record_outcome(self, album_id: int, album: CatalogueAlbum,
                        outcome: str) -> None:
        try:
            self._artwork_store().record_album_lookup_outcome(
                key=self._identity_key(album_id),
                device_profile_key=self._profile_key(),
                album_name_exact=album.name,
                outcome=outcome,
                attempted_at=_iso(self.clock()),
            )
        except Exception:
            # Bookkeeping must never turn a lookup into a failure.
            pass

    def _enrich_album_lookup(self, album_id: int, album: CatalogueAlbum, *,
                             auto_accept: bool, track_title_fallback: bool
                             ) -> AlbumEnrichmentResult:
        try:
            match = self.find_candidates(
                album_id, track_title_fallback=track_title_fallback,
            )
        except ProviderThrottled as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="failed",
                message=f"provider throttled: {exc}",
                provider_outage=True,
                failure_kind=exc.failure_kind, provider=exc.provider,
                http_status=exc.http_status, retry_after=exc.retry_after,
            )
        except ProviderUnavailable as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="unavailable",
                message=f"provider unavailable: {exc}",
                provider_outage=True,
                failure_kind=exc.failure_kind, provider=exc.provider,
                http_status=exc.http_status, retry_after=exc.retry_after,
            )
        except MetadataError as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="failed",
                message=str(exc), failure_kind="provider_error",
            )

        if match.decision == "accepted" and match.best is not None:
            if not auto_accept:
                return AlbumEnrichmentResult(
                    album_id=album_id, album_name=album.name,
                    status="review", confidence=match.confidence,
                    match_type=match.best.candidate.match_type,
                    mbid=match.best.candidate.mbid,
                    message="strong match found; automatic import is disabled",
                    match=match,
                )
            result = self._import_candidate(
                album_id, album, match.best, user_selected=False,
                prefer_release_group=match.edition_uncertain,
            )
            return replace(result, match=match)

        status = "review" if match.decision == "review" else "unavailable"
        return AlbumEnrichmentResult(
            album_id=album_id, album_name=album.name, status=status,
            confidence=match.confidence,
            match_type=(
                match.best.candidate.match_type if match.best else None
            ),
            mbid=match.best.candidate.mbid if match.best else None,
            message=(
                "ambiguous match; manual review required"
                if status == "review"
                else "no strong provider match"
            ),
            match=match,
        )

    def import_manual_artwork(self, album_id: int, data: bytes, *,
                              original_name: str = "manual-artwork") -> AlbumEnrichmentResult:
        album, _ = self._catalogue_album(album_id)
        try:
            store = self._artwork_store()
            store.import_album_artwork_bytes(
                device_profile_key=self._profile_key(),
                album_name_exact=album.name,
                album_identity=self._identity_key(album_id),
                data=data,
                source="manual",
                provenance="user-selected",
                original_name=original_name,
                user_selected=True,
            )
        except (ArtworkError, ArtworkValidationError, ValueError) as exc:
            return AlbumEnrichmentResult(
                album_id=album_id, album_name=album.name, status="failed",
                message=f"artwork import failed: {exc}",
            )
        self._refresh_artwork_view(album_id)
        return AlbumEnrichmentResult(
            album_id=album_id, album_name=album.name, status="accepted",
            artwork_imported=True, message="manual artwork imported",
        )

    # --- owner corrections ---------------------------------------------

    def album_lookup_info(self, album_id: int) -> dict:
        """What the app needs to offer remove / reject / don't-look-up."""
        album, detail = self._catalogue_album(album_id)
        key = self._identity_key(album_id)
        store = self._artwork_store()
        state = store.get_album_lookup_state(key) or {}
        asset = store.get_album_artwork(
            device_profile_key=self._profile_key(),
            album_name_exact=album.name, album_identity=key,
        )
        enrichment = store.get_album_enrichment(key)
        online = asset is not None and (asset.source or "") == "coverartarchive"
        from_apple = asset is not None and (asset.source or "") == "itunes"
        return {
            "album_id": album_id,
            "album_name": album.name,
            "artwork_available": asset is not None,
            "artwork_source": asset.source if asset is not None else None,
            "artwork_from_musicbrainz": online,
            "artwork_online": online or from_apple,
            "musicbrainz_release_id": (
                enrichment.musicbrainz_release_id if enrichment else None
            ),
            "musicbrainz_release_group_id": (
                enrichment.musicbrainz_release_group_id if enrichment else None
            ),
            "skip_lookup": bool(state.get("skip_lookup")),
            "last_outcome": state.get("last_outcome"),
            "last_attempt_at": state.get("last_attempt_at"),
            "rejected_count": len(store.rejected_album_releases(key)),
            "search_title": clean_album_search_title(album.name),
            "search_artist": self._query_artist(album),
        }

    def remove_artwork(self, album_id: int, *, reject: bool = False
                       ) -> dict:
        """Remove an album's cover from the Mac cache.

        With ``reject`` the MusicBrainz release and release group the cover
        came from are remembered as wrong for this album, so neither a bulk
        run nor a later search offers them again.  The image file stays in
        the content-addressed cache (other albums may share it); only the
        album's association is removed.
        """
        album, _ = self._catalogue_album(album_id)
        key = self._identity_key(album_id)
        store = self._artwork_store()
        rejected = 0
        if reject:
            enrichment = store.get_album_enrichment(key)
            ids = []
            if enrichment is not None:
                ids = [
                    enrichment.musicbrainz_release_id,
                    enrichment.musicbrainz_release_group_id,
                ]
            if enrichment is not None and enrichment.source == "itunes":
                ids.append(_apple_id(enrichment.artwork_provenance))
            ids = [value for value in ids if value]
            if not ids:
                raise EnrichmentError(
                    "this cover was not found online, so there is no "
                    "release to reject; remove it instead"
                )
            rejected = store.reject_album_releases(key=key, musicbrainz_ids=ids)
        removed = store.remove_album_artwork(
            device_profile_key=self._profile_key(),
            album_name_exact=album.name, album_identity=key,
        )
        store.remove_album_enrichment(key)
        self._refresh_artwork_view(album_id)
        return {
            "album_id": album_id,
            "removed": removed,
            "rejected_ids": rejected,
            "lookup": self.album_lookup_info(album_id),
        }

    def reject_candidate(self, album_id: int, candidate_id: str, *,
                         release_group_id: Optional[str] = None) -> dict:
        """Mark a search candidate as wrong for this album."""
        album, _ = self._catalogue_album(album_id)
        parts = (candidate_id or "").split(":")
        if (
            len(parts) != 3 or parts[0] not in ("musicbrainz", "itunes")
            or not parts[2]
        ):
            raise ValueError(
                "candidate_id must look like musicbrainz:<type>:<id> "
                "or itunes:album:<id>"
            )
        ids = [parts[2]]
        if release_group_id:
            ids.append(release_group_id)
        self._artwork_store().reject_album_releases(
            key=self._identity_key(album_id), musicbrainz_ids=ids,
        )
        return self.album_lookup_info(album_id)

    def clear_rejections(self, album_id: int) -> dict:
        self._artwork_store().clear_album_rejections(
            self._identity_key(album_id),
        )
        return self.album_lookup_info(album_id)

    def set_skip_lookup(self, album_id: int, skip: bool) -> dict:
        album, _ = self._catalogue_album(album_id)
        self._artwork_store().set_album_skip_lookup(
            key=self._identity_key(album_id),
            device_profile_key=self._profile_key(),
            album_name_exact=album.name,
            skip=bool(skip),
        )
        return self.album_lookup_info(album_id)

    def _refresh_artwork_view(self, album_id: int) -> None:
        """Make the read-only catalogue view see the committed artwork."""
        invalidate = getattr(self.cached, "invalidate_artwork_cache", None)
        if callable(invalidate):
            invalidate(album_id)
        reload = getattr(self.cached, "reload_artwork", None)
        if callable(reload):
            reload()

    # --- batch operations ---------------------------------------------

    def missing_artwork_albums(self, *, limit: Optional[int] = None) -> list[dict]:
        items = []
        offset = 0
        while True:
            page = self.cached.albums(limit=1000, offset=offset)
            batch = page.get("items") or []
            for album in batch:
                if not (album.get("artwork") or {}).get("available"):
                    items.append(album)
                    if limit is not None and len(items) >= limit:
                        return items
            offset += len(batch)
            if not batch or offset >= page.get("total", 0):
                break
        return items

    def enrich_missing(self, *, album_ids: Optional[Iterable[int]] = None,
                       limit: Optional[int] = None,
                       auto_accept: bool = True,
                       progress: Optional[EnrichmentProgress] = None,
                       cancel: Optional[threading.Event] = None,
                       on_progress: Optional[Callable[[EnrichmentProgress], None]] = None,
                       force: bool = False,
                       results: Optional[list] = None,
                       ) -> EnrichmentProgress:
        if album_ids is None:
            albums = self.missing_artwork_albums()
            album_ids = [int(album["id"]) for album in albums]
            if not force:
                album_ids = [
                    album_id for album_id in album_ids
                    if not self._skip_in_bulk(album_id)
                ]
            if limit is not None:
                album_ids = album_ids[:limit]
        else:
            album_ids = list(album_ids)
            if limit is not None:
                album_ids = album_ids[:limit]
        progress = progress or EnrichmentProgress(total=len(album_ids))
        progress.total = len(album_ids)
        for album_id in album_ids:
            if cancel is not None and cancel.is_set():
                progress.cancelled = True
                progress.finished = True
                progress.message = "cancelled"
                if on_progress:
                    on_progress(progress)
                return progress
            progress.current_album_id = album_id
            try:
                detail = self.cached.album(album_id)["album"]
                progress.current_album_name = detail.get("name")
            except Exception:
                progress.current_album_name = None

            result = None
            attempt = 0
            while True:
                try:
                    result = self.enrich_album(
                        album_id, auto_accept=auto_accept,
                        track_title_fallback=False,
                    )
                except Exception as exc:  # one album must not stop a batch
                    progress.failed += 1
                    progress.processed += 1
                    progress.failure_kind = "internal"
                    progress.message = f"album {album_id} failed: {exc}"
                    if on_progress:
                        on_progress(progress)
                    result = None
                    break

                if not result.provider_outage:
                    break

                attempt += 1
                if attempt > self.max_throttle_attempts:
                    progress.failed += 1
                    progress.processed += 1
                    progress.failure_kind = result.failure_kind
                    progress.paused = False
                    progress.resume_in_seconds = 0.0
                    progress.message = (
                        f"{result.message}; retry limit reached"
                    )
                    if on_progress:
                        on_progress(progress)
                    result = None
                    break

                backoff = min(
                    self.backoff_base_seconds * (2 ** (attempt - 1)),
                    self.backoff_max_seconds,
                )
                wait = max(float(result.retry_after or 0.0), backoff)
                progress.paused = True
                progress.provider = result.provider
                progress.failure_kind = result.failure_kind
                progress.provider_status = (
                    f"HTTP {result.http_status}"
                    if result.http_status is not None
                    else (result.failure_kind or "temporary limit")
                )
                progress.resume_in_seconds = wait
                progress.message = (
                    f"{result.provider or 'Provider'} "
                    f"{progress.provider_status}; pausing {wait:.0f}s"
                )
                if on_progress:
                    on_progress(progress)
                if not self._sleep_with_progress(
                    wait, progress, cancel, on_progress,
                ):
                    progress.cancelled = True
                    progress.finished = True
                    progress.paused = False
                    progress.resume_in_seconds = 0.0
                    progress.message = "cancelled"
                    if on_progress:
                        on_progress(progress)
                    return progress
                progress.paused = False
                progress.resume_in_seconds = 0.0
                progress.message = (
                    f"resuming after {result.provider or 'provider'} cooldown"
                )
                if on_progress:
                    on_progress(progress)

            if result is None:
                continue

            if results is not None and result.status in ("accepted", "review"):
                results.append({
                    "album_id": result.album_id,
                    "album_name": result.album_name,
                    "status": result.status,
                    "confidence": round(result.confidence, 4),
                    "artwork_imported": result.artwork_imported,
                    "message": result.message,
                })
            if result.status == "accepted":
                progress.found += 1
            elif result.status == "review":
                progress.ambiguous += 1
            elif result.status == "unavailable":
                progress.unavailable += 1
            elif result.status == "skipped":
                progress.skipped += 1
            else:
                progress.failed += 1
            progress.processed += 1
            progress.failure_kind = result.failure_kind
            progress.message = result.message
            if on_progress:
                on_progress(progress)
        progress.finished = True
        progress.current_album_id = None
        progress.current_album_name = None
        if not progress.message:
            progress.message = "finished"
        if on_progress:
            on_progress(progress)
        return progress

    def _skip_in_bulk(self, album_id: int) -> bool:
        """Bulk runs leave out 'don't look up' albums and recent no-matches."""
        state = self._lookup_state(album_id)
        if not state:
            return False
        if state.get("skip_lookup"):
            return True
        if state.get("last_outcome") not in ("no_match", "no_cover", "review"):
            return False
        attempted = state.get("last_attempt_at")
        if not attempted or self.no_match_retry_days <= 0:
            return False
        try:
            when = datetime.fromisoformat(attempted)
        except ValueError:
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age_days = (self.clock() - when).total_seconds() / 86400.0
        return age_days < self.no_match_retry_days

    def _sleep_with_progress(self, seconds, progress, cancel, on_progress
                             ) -> bool:
        remaining = max(0.0, float(seconds))
        while remaining > 0:
            if cancel is not None and cancel.is_set():
                return False
            chunk = min(0.5, remaining)
            self._sleep(chunk)
            remaining = max(0.0, remaining - chunk)
            progress.resume_in_seconds = remaining
            if on_progress:
                on_progress(progress)
        return True

    def coverage(self) -> dict:
        stats = self.cached.stats()
        coverage = dict(stats.get("artwork") or {})
        coverage["enrichment"] = {
            "cache_available": self._cache is not None,
        }
        return coverage


def _apple_id(provenance: Optional[str]) -> Optional[str]:
    """Collection id from provenance such as 'itunes:album:123;...'."""
    head = (provenance or "").split(";", 1)[0].split(":")
    if len(head) == 3 and head[0] == "itunes" and head[2]:
        return head[2]
    return None


def _merge_matches(musicbrainz: AlbumMatch, apple: AlbumMatch,
                   review_threshold: float) -> AlbumMatch:
    """One review list from both sources, best score first."""
    items = [
        item for item in (
            musicbrainz.best, *musicbrainz.alternatives,
            apple.best, *apple.alternatives,
        ) if item is not None
    ]
    seen = set()
    unique = []
    for item in sorted(items, key=lambda value: value.total, reverse=True):
        if item.candidate.identity in seen:
            continue
        seen.add(item.candidate.identity)
        unique.append(item)
    if not unique:
        return musicbrainz
    best = unique[0]
    source = apple if best.candidate.provider == "itunes" else musicbrainz
    decision = "review" if best.total >= review_threshold else "none"
    return replace(
        source,
        decision=decision,
        best=best,
        alternatives=tuple(unique[1:8]),
        confidence=best.total,
        reasons=tuple(best.score.reasons) + (
            ("results from MusicBrainz and Apple; check the cover before using it",)
        ),
        warnings=tuple(best.score.warnings),
    )


def _preliminary_score(album: CatalogueAlbum, candidate: ProviderCandidate) -> float:
    from .metadata import score_candidate
    return score_candidate(album, candidate).total


def _dedupe_candidates(candidates: Iterable[ProviderCandidate]
                       ) -> list[ProviderCandidate]:
    seen = {}
    for candidate in candidates:
        seen[candidate.identity] = candidate
    return list(seen.values())


@dataclass
class _Job:
    job_id: str
    status: str = "running"
    progress: EnrichmentProgress = field(default_factory=EnrichmentProgress)
    results: list[dict] = field(default_factory=list)
    error: Optional[str] = None
    started_at: float = 0.0
    finished_at: Optional[float] = None
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None

    def as_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress.as_dict(),
            "results": list(self.results),
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class EnrichmentJobManager:
    """Runs at most one enrichment batch in a background thread."""

    def __init__(self, service: ArtworkEnrichmentService, *,
                 clock: Callable[[], float] = time.monotonic,
                 max_jobs: int = 8):
        self.service = service
        self._clock = clock
        self._max_jobs = max_jobs
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._order: list[str] = []

    def start(self, *, album_ids: Optional[Iterable[int]] = None,
              limit: Optional[int] = None, auto_accept: bool = True,
              force: bool = False) -> str:
        with self._lock:
            for job in self._jobs.values():
                if job.status in ("running", "cancelling"):
                    raise EnrichmentError(
                        "an enrichment job is already running or cancelling"
                    )
            job_id = f"enrich-{int(self._clock() * 1000)}-{len(self._order)}"
            job = _Job(job_id=job_id, started_at=self._clock())
            self._jobs[job_id] = job
            self._order.append(job_id)
            self._prune()
            thread = threading.Thread(
                target=self._run,
                args=(job, album_ids, limit, auto_accept, force),
                daemon=True,
            )
            job.thread = thread
            thread.start()
            return job_id

    def _run(self, job: _Job, album_ids, limit, auto_accept,
             force=False) -> None:
        try:
            progress = self.service.enrich_missing(
                album_ids=album_ids, limit=limit, auto_accept=auto_accept,
                progress=job.progress, cancel=job.cancel,
                force=force, results=job.results,
            )
            job.progress = progress
            if progress.cancelled:
                job.status = "cancelled"
            else:
                job.status = "finished"
        except Exception as exc:
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.finished_at = self._clock()

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.as_dict() if job else None

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "running":
                return False
            job.cancel.set()
            job.status = "cancelling"
            return True

    def list(self) -> list[dict]:
        with self._lock:
            return [self._jobs[job_id].as_dict() for job_id in self._order]

    def _prune(self) -> None:
        while len(self._order) > self._max_jobs:
            oldest = self._order[0]
            job = self._jobs.get(oldest)
            if job is not None and job.status in ("running", "cancelling"):
                break
            self._order.pop(0)
            self._jobs.pop(oldest, None)
