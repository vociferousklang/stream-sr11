"""Playback observation, freshness and native-sequence models.

The store is independent of sockets and of the ``PlaybackState`` used by
``LocalSession``.  It distinguishes three independently timed pieces of
evidence:

* track identity (song ID and one-based position);
* playback state (playing, paused or observed transitional state);
* progress.

An ``a103`` progress notification refreshes only progress.  It does not prove
that the previously observed track is still current.  A disconnect marks the
values stale; it does not imply that playback stopped.
"""
from dataclasses import dataclass
from enum import Enum
import time
from typing import Any, Callable, Mapping, Optional

from .song_details import details_from_status


class Provenance(str, Enum):
    OBSERVED = "observed"
    CACHED = "cached"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"
    CONFLICTING = "conflicting"


class Freshness(str, Enum):
    FRESH = "fresh"
    STALE = "stale"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"
    CONFLICTING = "conflicting"


@dataclass(frozen=True)
class PlaybackSnapshot:
    track_id: Optional[int]
    pos_id: Optional[int]
    title: Optional[str]
    artist: Optional[str]
    album: Optional[str]
    state: Optional[int]
    progress_ms: Optional[int]
    work_mode: Optional[str]
    track_observed_at: Optional[float]
    state_observed_at: Optional[float]
    progress_observed_at: Optional[float]
    track_freshness: Freshness
    state_freshness: Freshness
    progress_freshness: Freshness
    progress_provisional: bool
    track_provenance: Provenance
    state_provenance: Provenance
    progress_provenance: Provenance
    connected: bool
    generation: int
    disconnected_at: Optional[float]
    conflict_reason: Optional[str]
    estimated_progress_ms: Optional[int]
    stale_frame_count: int
    duration_ms: Optional[int] = None
    details: Optional[dict] = None


def _freshness(value: Any, observed_at: Optional[float], generation: Optional[int],
               provenance: Provenance, *, connected: bool, current_generation: int,
               now: float, max_age: float) -> Freshness:
    if provenance == Provenance.CONFLICTING:
        return Freshness.CONFLICTING
    if value is None:
        return Freshness.UNKNOWN
    if provenance in (Provenance.CACHED, Provenance.ESTIMATED):
        return Freshness.STALE
    if not connected or generation != current_generation:
        return Freshness.STALE
    if observed_at is None or now - observed_at > max_age:
        return Freshness.STALE
    return Freshness.FRESH


class PlaybackObservationStore:
    """Field-level playback evidence with explicit freshness and provenance."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 track_max_age: float = 5.0, state_max_age: float = 5.0,
                 progress_max_age: float = 2.0):
        if track_max_age <= 0 or state_max_age <= 0 or progress_max_age <= 0:
            raise ValueError('Freshness ages must be positive')
        self._clock = clock
        self._track_max_age = track_max_age
        self._state_max_age = state_max_age
        self._progress_max_age = progress_max_age
        self._track_id: Optional[int] = None
        self._pos_id: Optional[int] = None
        self._title: Optional[str] = None
        self._artist: Optional[str] = None
        self._album: Optional[str] = None
        self._work_mode: Optional[str] = None
        self._state: Optional[int] = None
        self._progress: Optional[int] = None
        self._duration_ms: Optional[int] = None
        self._details: dict = {}
        self._track_observed_at: Optional[float] = None
        self._state_observed_at: Optional[float] = None
        self._progress_observed_at: Optional[float] = None
        self._track_generation: Optional[int] = None
        self._state_generation: Optional[int] = None
        self._progress_generation: Optional[int] = None
        self._track_provenance = Provenance.UNKNOWN
        self._state_provenance = Provenance.UNKNOWN
        self._progress_provenance = Provenance.UNKNOWN
        self._connected = False
        self._generation = 0
        self._disconnected_at: Optional[float] = None
        self._conflict_reason: Optional[str] = None
        self._stale_frame_count = 0

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def may_authorize_write(self) -> bool:
        """Observed or estimated playback is never sufficient write authority."""
        return False

    def mark_connected(self, generation: int, *, now: Optional[float] = None):
        """Start a new observation generation without pretending old data is live."""
        if type(generation) is not int or generation <= 0:
            raise ValueError('Connection generation must be a positive integer')
        t = self._clock() if now is None else now
        if self._generation and generation != self._generation:
            if self._track_id is not None:
                self._track_provenance = Provenance.CACHED
            if self._state is not None:
                self._state_provenance = Provenance.CACHED
            if self._progress is not None:
                self._progress_provenance = Provenance.CACHED
        self._generation = generation
        self._connected = True
        self._disconnected_at = None
        self._conflict_reason = None
        return self.snapshot(now=t)

    def mark_disconnected(self, *, now: Optional[float] = None):
        """Preserve the last values, but mark them stale; never imply stopped."""
        t = self._clock() if now is None else now
        self._connected = False
        self._disconnected_at = t
        return self.snapshot(now=t)

    def mark_conflict(self, reason: str, *, field: str = 'track'):
        if not isinstance(reason, str) or not reason:
            raise ValueError('A conflict reason is required')
        if field not in ('track', 'state', 'progress'):
            raise ValueError('Conflict field must be track, state or progress')
        self._conflict_reason = reason
        if field == 'track':
            self._track_provenance = Provenance.CONFLICTING
        elif field == 'state':
            self._state_provenance = Provenance.CONFLICTING
        else:
            self._progress_provenance = Provenance.CONFLICTING
        return self.snapshot()

    def _accept_generation(self, generation: int) -> bool:
        if type(generation) is not int or generation <= 0:
            raise ValueError('Observation generation must be a positive integer')
        if not self._connected or generation != self._generation:
            self._stale_frame_count += 1
            return False
        return True

    def observe_status(self, update: Mapping[str, Any], *, now: Optional[float] = None,
                       generation: Optional[int] = None) -> bool:
        """Merge one parsed ``a202`` status update.

        The update may contain a song object, a state or both.  A song object
        refreshes track identity; it does not refresh progress.  A state field
        refreshes state only.  Progress is refreshed exclusively by
        :meth:`observe_progress`.
        """
        if not isinstance(update, Mapping):
            raise ValueError('Status update must be a mapping')
        gen = self._generation if generation is None else generation
        if not self._accept_generation(gen):
            return False
        t = self._clock() if now is None else now
        song = update.get('song')
        if song is not None:
            if isinstance(song, str):
                raise ValueError('Song status must already be parsed')
            if not isinstance(song, Mapping):
                raise ValueError('Song status must be a mapping')
            new_id = song.get('id')
            new_pos = song.get('pos_id')
            if new_id is not None and type(new_id) is not int:
                raise ValueError('Song ID must be an integer')
            if new_pos is not None and type(new_pos) is not int:
                raise ValueError('Song position must be an integer')
            changed = self._track_id is not None and new_id != self._track_id
            if (not changed and self._track_id is not None and new_id == self._track_id
                    and new_pos is not None and self._pos_id is not None
                    and new_pos != self._pos_id):
                self.mark_conflict('Song ID and position disagree with the last observation')
                return False
            if changed:
                self._track_id = new_id
                self._pos_id = new_pos
                self._title = song.get('song_name', song.get('title'))
                self._artist = song.get('song_artist_name', song.get('artist'))
                self._album = song.get('song_album_name', song.get('album'))
                duration = song.get('song_duration_time')
                self._duration_ms = (
                    duration if type(duration) is int and duration >= 0
                    else None
                )
                self._details = details_from_status(song)
                self._track_observed_at = t
                self._track_generation = gen
                self._track_provenance = Provenance.OBSERVED
                self._progress = None
                self._progress_observed_at = None
                self._progress_generation = None
                self._progress_provenance = Provenance.UNKNOWN
                # A track change does not establish a new state unless the
                # update also carries one.
                if 'state' not in update:
                    self._state = None
                    self._state_observed_at = None
                    self._state_generation = None
                    self._state_provenance = Provenance.UNKNOWN
            elif new_id is not None:
                self._track_id = new_id
                self._details = {**self._details, **details_from_status(song)}
                if new_pos is not None:
                    self._pos_id = new_pos
                if 'song_name' in song:
                    self._title = song.get('song_name')
                elif 'title' in song:
                    self._title = song.get('title')
                if 'song_artist_name' in song:
                    self._artist = song.get('song_artist_name')
                elif 'artist' in song:
                    self._artist = song.get('artist')
                if 'song_album_name' in song:
                    self._album = song.get('song_album_name')
                elif 'album' in song:
                    self._album = song.get('album')
                if 'song_duration_time' in song:
                    duration = song.get('song_duration_time')
                    self._duration_ms = (
                        duration if type(duration) is int and duration >= 0
                        else None
                    )
                self._track_observed_at = t
                self._track_generation = gen
                self._track_provenance = Provenance.OBSERVED
        if 'work_mode' in update:
            work_mode = update.get('work_mode')
            if work_mode is not None and not isinstance(work_mode, str):
                raise ValueError('work_mode must be a string')
            self._work_mode = work_mode
        if 'state' in update:
            state = update.get('state')
            if type(state) is not int or state not in (0, 1, 2):
                self.mark_conflict('Invalid playback state', field='state')
                return False
            self._state = state
            self._state_observed_at = t
            self._state_generation = gen
            self._state_provenance = Provenance.OBSERVED
        return True

    def observe_progress(self, value: int, *, now: Optional[float] = None,
                         generation: Optional[int] = None) -> bool:
        """Record progress without refreshing track identity or state."""
        if type(value) is not int or not 0 <= value <= 0xffffffff:
            raise ValueError('Progress must be an unsigned 32-bit integer')
        gen = self._generation if generation is None else generation
        if not self._accept_generation(gen):
            return False
        t = self._clock() if now is None else now
        self._progress = value
        self._progress_observed_at = t
        self._progress_generation = gen
        self._progress_provenance = Provenance.OBSERVED
        return True

    def _track_freshness(self, snapshot_now: float) -> Freshness:
        return _freshness(
            self._track_id, self._track_observed_at, self._track_generation,
            self._track_provenance, connected=self._connected,
            current_generation=self._generation, now=snapshot_now,
            max_age=self._track_max_age,
        )

    def _state_freshness(self, snapshot_now: float) -> Freshness:
        return _freshness(
            self._state, self._state_observed_at, self._state_generation,
            self._state_provenance, connected=self._connected,
            current_generation=self._generation, now=snapshot_now,
            max_age=self._state_max_age,
        )

    def _progress_freshness(self, snapshot_now: float) -> Freshness:
        return _freshness(
            self._progress, self._progress_observed_at, self._progress_generation,
            self._progress_provenance, connected=self._connected,
            current_generation=self._generation, now=snapshot_now,
            max_age=self._progress_max_age,
        )

    def estimate_progress(self, *, now: Optional[float] = None) -> Optional[int]:
        """Return clearly-derived progress only when its evidence is current.

        This never advances track identity and is never write authority.
        """
        t = self._clock() if now is None else now
        if not self._connected or self._state != 0 or self._progress is None:
            return None
        if self._progress_observed_at is None:
            return None
        if self._track_freshness(t) != Freshness.FRESH:
            return None
        if self._state_freshness(t) != Freshness.FRESH:
            return None
        if self._progress_freshness(t) != Freshness.FRESH:
            return None
        elapsed = t - self._progress_observed_at
        if elapsed < 0:
            return None
        return self._progress + int(elapsed * 1000)

    def snapshot(self, *, now: Optional[float] = None) -> PlaybackSnapshot:
        t = self._clock() if now is None else now
        track_freshness = self._track_freshness(t)
        state_freshness = self._state_freshness(t)
        progress_freshness = self._progress_freshness(t)
        return PlaybackSnapshot(
            track_id=self._track_id,
            pos_id=self._pos_id,
            title=self._title,
            artist=self._artist,
            album=self._album,
            state=self._state,
            progress_ms=self._progress,
            work_mode=self._work_mode,
            track_observed_at=self._track_observed_at,
            state_observed_at=self._state_observed_at,
            progress_observed_at=self._progress_observed_at,
            track_freshness=track_freshness,
            state_freshness=state_freshness,
            progress_freshness=progress_freshness,
            progress_provisional=(
                self._progress is not None
                and (self._track_id is None or track_freshness != Freshness.FRESH)
            ),
            track_provenance=self._track_provenance,
            state_provenance=self._state_provenance,
            progress_provenance=self._progress_provenance,
            connected=self._connected,
            generation=self._generation,
            disconnected_at=self._disconnected_at,
            conflict_reason=self._conflict_reason,
            estimated_progress_ms=self.estimate_progress(now=t),
            stale_frame_count=self._stale_frame_count,
            duration_ms=self._duration_ms,
            details=dict(self._details) or None,
        )


@dataclass(frozen=True)
class NativeSequenceSnapshot:
    current_track_id: Optional[int]
    current_pos_id: Optional[int]
    transition_count: int
    last_observed_at: Optional[float]
    last_transition_at: Optional[float]
    provenance: Provenance
    generation: int
    connected: bool
    stale_since: Optional[float]
    freshness: Freshness


class NativePlaybackSequence:
    """Observed native track sequence; deliberately does not predict the next track."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._track_id: Optional[int] = None
        self._pos_id: Optional[int] = None
        self._transition_count = 0
        self._last_observed_at: Optional[float] = None
        self._last_transition_at: Optional[float] = None
        self._provenance = Provenance.UNKNOWN
        self._generation = 0
        self._connected = False
        self._stale_since: Optional[float] = None

    def mark_connected(self, generation: int, *, now: Optional[float] = None):
        if type(generation) is not int or generation <= 0:
            raise ValueError('Connection generation must be a positive integer')
        self._generation = generation
        self._connected = True
        self._stale_since = None
        return self.snapshot()

    def mark_disconnected(self, *, now: Optional[float] = None):
        t = self._clock() if now is None else now
        self._connected = False
        self._stale_since = t
        return self.snapshot()

    def observe(self, track_id: Optional[int], pos_id: Optional[int], *,
                now: Optional[float] = None,
                generation: Optional[int] = None) -> NativeSequenceSnapshot:
        if track_id is None and pos_id is None:
            return self.snapshot()
        if track_id is not None and type(track_id) is not int:
            raise ValueError('Track ID must be an integer')
        if pos_id is not None and type(pos_id) is not int:
            raise ValueError('Position must be an integer')
        gen = self._generation if generation is None else generation
        if not self._connected or gen != self._generation:
            return self.snapshot()
        t = self._clock() if now is None else now
        previous = (self._track_id, self._pos_id)
        current = (track_id, pos_id)
        if previous != (None, None) and previous != current:
            self._transition_count += 1
            self._last_transition_at = t
        self._track_id = track_id
        self._pos_id = pos_id
        self._last_observed_at = t
        self._provenance = Provenance.OBSERVED
        return self.snapshot()

    def snapshot(self) -> NativeSequenceSnapshot:
        if self._track_id is None and self._pos_id is None:
            freshness = Freshness.UNKNOWN
        elif not self._connected:
            freshness = Freshness.STALE
        else:
            freshness = Freshness.FRESH
        return NativeSequenceSnapshot(
            current_track_id=self._track_id,
            current_pos_id=self._pos_id,
            transition_count=self._transition_count,
            last_observed_at=self._last_observed_at,
            last_transition_at=self._last_transition_at,
            provenance=self._provenance,
            generation=self._generation,
            connected=self._connected,
            stale_since=self._stale_since,
            freshness=freshness,
        )
