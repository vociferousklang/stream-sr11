"""Play songs from a DLNA server on the SR11, one after another.

With its knob on DLNA the SR11 is a standard player on the network: it is told
the address of a song and fetches the song from the server by itself.  It only
knows the song it plays and the one after it, so the queue is kept here and the
SR11 is asked every second how far it is.

Only a player that calls itself an SR11 is ever given commands; televisions and
speakers on the same network are left alone.
"""
from dataclasses import dataclass, replace
import re
import threading
import time
from typing import Optional
from xml.sax.saxutils import escape, quoteattr

from .dlna import (
    DlnaError, DlnaNotFound, _duration_ms, _OpenConnections, call, describe, search,
    PORT,
)

PLAYER_TYPE = "urn:schemas-upnp-org:device:MediaRenderer:1"
TRANSPORT_TYPE = re.compile(r"urn:schemas-upnp-org:service:AVTransport:\d{1,2}")

MAX_QUEUE = 1000

TURN_KNOB = ("The SR11 was not found in DLNA mode. Turn its knob to DLNA, wait a "
             "few seconds and try again.")
LOST = ("The SR11 stopped answering. Check that its knob is still on DLNA. "
        "If it is, switch the SR11 off and on again.")
TAKEN = "Another app is now playing something else on the SR11."


# Not None, which stands for "nothing follows".
_NOT_REFUSED = object()


class PlayerError(DlnaError):
    """The SR11 could not do what was asked."""


@dataclass(frozen=True)
class Entry:
    """One place in the queue. The same song can be in it twice."""

    id: int
    song: dict  # as DlnaBrowser.songs gives it

    @property
    def uri(self):
        return self.song["uri"]

    def public(self):
        song = {key: value for key, value in self.song.items()
                if key not in ("uri", "protocol_info")}
        return {"entry": self.id, "song": song}


@dataclass(frozen=True)
class _Now:
    """What the SR11 is believed to be doing."""

    state: str = "stopped"  # starting, playing, paused, stopped or lost
    position_ms: int = 0
    duration_ms: Optional[int] = None
    problem: Optional[str] = None


def _clock(milliseconds):
    seconds = max(0, milliseconds) // 1000
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def _metadata(song):
    """The song's details in the form players expect next to its address."""
    parts = [f"<dc:title>{escape(song['title'])}</dc:title>",
             "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"]
    if song.get("artist"):
        parts.append(f"<dc:creator>{escape(song['artist'])}</dc:creator>"
                     f"<upnp:artist>{escape(song['artist'])}</upnp:artist>")
    if song.get("album"):
        parts.append(f"<upnp:album>{escape(song['album'])}</upnp:album>")
    duration = song.get("duration_ms")
    length = f' duration="{_clock(duration)}"' if duration else ""
    parts.append(f"<res protocolInfo={quoteattr(song['protocol_info'])}{length}>"
                 f"{escape(song['uri'])}</res>")
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        f'<item id="1" parentID="0" restricted="1">{"".join(parts)}</item></DIDL-Lite>'
    )


def _advances(previous, current):
    return previous is not None and 0 < current - previous <= 3000


class DlnaPlayer:
    """The queue, and the SR11 that plays it."""

    # Seconds after a song was started in which old answers are ignored.
    SETTLE = 3.0
    # A song that has not begun by then will not.
    START_LIMIT = 20.0
    # Seconds until its answers are certainly about the song just started.
    SURE = 4.0
    # How long it may take to open a song before it can take another one.
    SETTLE_LIMIT = 6.0
    # Stopping this close to the end (ms) means that the song has finished.
    NEAR_END = 10_000

    def __init__(self, browser, *, port=PORT, interval=1.0, timeout=8.0, shadow=None):
        self._shadow = shadow
        self._browser = browser
        self._port = port
        self._interval = interval
        self._timeout = timeout
        self._connections = _OpenConnections()
        self._closed = threading.Event()
        self._wake = threading.Event()
        # Held while the SR11 is spoken to, so that commands and the regular
        # questions never overlap. ``status`` does not need it.
        self._lock = threading.RLock()
        self._thread = None
        self._sr11 = None
        self._queue = []
        self._index = 0
        self._next_id = 1
        self._revision = 0
        self._now = _Now()
        self._armed = None       # the entry the SR11 will play next by itself
        self._refused = _NOT_REFUSED  # an entry it would not take as the next one
        self._started_at = 0.0
        self._has_played = False
        self._sure = False       # it is certain which song plays
        self._changed_at = None  # until the SR11 reports the new position
        self._failures = 0
        # Lengths of the songs asked for since one was last known to play.
        self._others = []
        self._length = None
        self._corrected = False
        self._unsteady()
        self._publish()

    # --- what the app asks for ---------------------------------------------

    def status(self) -> dict:
        return self._status

    def queue(self) -> dict:
        with self._lock:
            return {"revision": self._revision,
                    "entries": [entry.public() for entry in self._queue]}

    def play(self, server_id, object_id, position=None, *, song_id=None) -> dict:
        """Replace the queue by a list's songs and play from ``position``.

        ``song_id``, the server's own id for a song, finds it even when the
        list has changed since; ``position`` is then used only if it is gone.
        """
        songs, first = self._songs(server_id, object_id, position, song_id)
        with self._lock:
            self._find()
            self._queue = self._entries(songs)
            self._revision += 1
            self._start(first)
        return self._status

    def add(self, server_id, object_id, position=None, *, upcoming=False,
            song_id=None) -> dict:
        """Add one song, or a whole list, at the end or right after this song."""
        songs, first = self._songs(server_id, object_id, position, song_id)
        if position is not None or song_id is not None:
            songs = [songs[first]]
        with self._lock:
            if len(self._queue) + len(songs) > MAX_QUEUE:
                raise PlayerError(f"The queue can hold {MAX_QUEUE:,} songs.")
            place = self._index + 1 if upcoming and self._queue else len(self._queue)
            self._queue[place:place] = self._entries(songs)
            self._revision += 1
            self._arm()
            self._publish()
        return self._status

    def pause(self) -> dict:
        with self._lock:
            if self._now.state in ("playing", "starting"):
                self._unsteady()
                self._ask("Pause")
                self._set(state="paused")
        return self._status

    def resume(self) -> dict:
        with self._lock:
            if self._now.state == "paused":
                self._unsteady()
                self._ask("Play", ("Speed", "1"))
                self._set(state="playing", problem=None)
            elif self._now.state in ("stopped", "lost") and self._queue:
                self._find()
                self._start(self._index)
        return self._status

    def next(self) -> dict:
        with self._lock:
            if self._index + 1 < len(self._queue):
                self._start(self._index + 1)
        return self._status

    def previous(self) -> dict:
        """The song before, or the start of this one once it is under way."""
        with self._lock:
            if self._now.state in ("playing", "paused") and (
                    self._now.position_ms > 5000 or self._index == 0):
                self.seek(0)
            elif self._queue:
                self._start(max(0, self._index - 1))
        return self._status

    def jump(self, entry_id) -> dict:
        with self._lock:
            self._start(self._place(entry_id))
        return self._status

    def seek(self, position_ms) -> dict:
        with self._lock:
            if self._now.state not in ("playing", "paused"):
                raise PlayerError("Moving within a song works while it is playing.")
            if self._now.duration_ms:
                position_ms = min(position_ms, self._now.duration_ms - 1000)
            position_ms = max(0, position_ms)
            self._unsteady()
            self._ask("Seek", ("Unit", "REL_TIME"), ("Target", _clock(position_ms)))
            self._changed_at = None
            self._set(position_ms=position_ms)
        return self._status

    def remove(self, entry_id) -> dict:
        with self._lock:
            place = self._place(entry_id)
            if place == self._index and self._now.state != "stopped":
                raise PlayerError("This song is playing. Choose another one first.")
            del self._queue[place]
            if place < self._index or self._index == len(self._queue):
                self._index = max(0, self._index - 1)
            self._revision += 1
            self._arm()
            self._publish()
        return self._status

    def clear(self) -> dict:
        """Stop and empty the queue, also when the SR11 cannot be reached.

        A paused SR11 just stays paused.
        """
        with self._lock:
            running = self._now.state in ("starting", "playing")
            self._queue, self._index, self._armed = [], 0, None
            self._revision += 1
            self._set(state="stopped", position_ms=0, duration_ms=None, problem=None)
            if running:
                self._halt()
        return self._status

    def close(self) -> None:
        """Stop asking. A song that plays keeps playing."""
        self._closed.set()
        self._wake.set()
        self._connections.close()
        if self._thread is not None:
            self._thread.join(2)

    # --- the queue -----------------------------------------------------------

    def _songs(self, server_id, object_id, position, song_id=None):
        # A list can be far longer than a queue: then begin with the chosen song.
        start = (0 if song_id is not None or position is None
                 or position < MAX_QUEUE else position)
        songs = self._browser.songs(server_id, object_id, start, MAX_QUEUE)
        if not songs:
            raise PlayerError("There are no songs to play in this list.")
        # Where each song came from, so that the app can keep it as a favourite.
        songs = [dict(song, server=server_id, list=object_id) for song in songs]
        if song_id is not None:
            for place, song in enumerate(songs):
                if song["id"] == song_id:
                    return songs, place
            if position is None:
                raise DlnaNotFound(
                    "This song is no longer on the server, or the server has "
                    "renamed it. Open its list again.")
        if position is None:
            return songs, 0
        for place, song in enumerate(songs):
            if song["position"] == position:
                return songs, place
        raise DlnaNotFound("This song is no longer in the list. Open the list again.")

    def _entries(self, songs):
        entries = [Entry(self._next_id + place, song)
                   for place, song in enumerate(songs)]
        self._next_id += len(songs)
        return entries

    def _place(self, entry_id):
        for place, entry in enumerate(self._queue):
            if entry.id == entry_id:
                return place
        raise DlnaNotFound("This song is no longer in the queue.")

    def _following(self):
        place = self._index + 1
        return self._queue[place] if place < len(self._queue) else None

    # --- speaking to the SR11 --------------------------------------------------

    def _find(self):
        """Use the SR11 found before if it still answers, else search."""
        if self._sr11 is not None:
            try:
                self._ask("GetTransportInfo")
                return
            except PlayerError:
                self._sr11 = None
        try:
            # Other players, such as televisions, may well answer first.
            search(self._timeout, port=self._port, extra_seconds=self._timeout,
                   cancel=self._closed, device_type=PLAYER_TYPE,
                   wanted=self._is_sr11)
        except OSError as exc:
            raise PlayerError("This Mac could not search your network.") from exc
        if self._sr11 is None:
            raise PlayerError(TURN_KNOB)

    def _is_sr11(self, answer):
        try:
            found = describe(*answer, self._connections, TRANSPORT_TYPE)
        except DlnaError:
            return False
        if found and "SR11" in f"{found.model} {found.name}":
            self._sr11 = found
        return self._sr11 is not None

    def _ask(self, action, *arguments):
        if self._sr11 is None:
            raise PlayerError(TURN_KNOB)
        try:
            status, fields = call(
                self._sr11, action, (("InstanceID", "0"), *arguments),
                connections=self._connections, timeout=10.0,
            )
        except DlnaError as exc:
            raise PlayerError(LOST) from exc
        if status != 200:
            raise PlayerError("The SR11 refused this.")
        return fields

    def _settle(self, *, resume):
        """Wait until the SR11 can take a new song or a stop; say whether it can.

        Its player only takes these while it is stopped or while a song is well
        under way.  Paused or still opening a song, it accepts another one and
        reports it, but goes on with the old one.  A Stop while paused left it
        without any answer at all.  So a paused song is first resumed.
        """
        end = time.monotonic() + self.SETTLE_LIMIT
        if self._near_end(self._now.position_ms):
            self._unsteady()  # it may just have gone on to the next song
        while not self._closed.is_set():
            state = self._ask("GetTransportInfo").get("CurrentTransportState")
            if state in ("STOPPED", "NO_MEDIA_PRESENT"):
                return True
            if state == "PAUSED_PLAYBACK":
                if not resume:
                    return False
                resume = False
                self._unsteady()
                self._ask("Play", ("Speed", "1"))
            elif state == "PLAYING":
                if not self._steady:
                    self._notice(_duration_ms(
                        self._ask("GetPositionInfo").get("RelTime")) or 0)
                if self._steady:
                    return True
            if time.monotonic() > end:
                return False
            self._closed.wait(0.1)
        return False

    def _unsteady(self):
        self._steady, self._last_position = False, None

    def _notice(self, position):
        """Only a position that moves on shows that a song is really under way.

        A leap is the change from an old position to the new one.
        """
        if _advances(self._last_position, position):
            self._steady = True
        self._last_position = position

    def _start(self, place, *, again=False):
        """Play the entry at ``place`` now.

        Should the SR11 not settle first, ``_is_wrong`` notices the old song.
        """
        entry = self._queue[place]
        if not again:
            self._others = [*self._others[-20:], self._now.duration_ms, self._length]
            if self._armed is not None:  # it may just have gone on to this one
                self._others.append(self._armed.song["duration_ms"])
        self._corrected = again
        self._length = entry.song["duration_ms"]
        self._index, self._armed, self._refused = place, None, _NOT_REFUSED
        self._has_played = self._sure = False
        self._changed_at = None
        self._failures = 0
        self._started_at = time.monotonic()
        self._set(state="starting", position_ms=0, problem=None,
                  duration_ms=entry.song["duration_ms"])
        try:
            self._settle(resume=True)
            self._unsteady()
            self._ask("SetAVTransportURI", ("CurrentURI", entry.uri),
                      ("CurrentURIMetaData", _metadata(entry.song)))
            self._ask("Play", ("Speed", "1"))
        except PlayerError as exc:
            self._set(state="stopped", problem=str(exc))
            raise
        self._started_at = time.monotonic()
        if self._thread is None and not self._closed.is_set():
            self._thread = threading.Thread(
                target=self._run, name="dlna-player", daemon=True)
            self._thread.start()
        self._wake.set()

    def _arm(self):
        """Tell the SR11 which song follows, whenever that has changed.

        Told while it opens a song, also after a pause or a seek, the SR11 at
        once reports the following one although it plays the right one.
        """
        if self._now.state != "playing" or not (self._sure and self._steady):
            return
        following = self._following()
        if following is self._armed or following is self._refused:
            return
        try:
            self._ask(
                "SetNextAVTransportURI",
                ("NextURI", following.uri if following else ""),
                ("NextURIMetaData", _metadata(following.song) if following else ""),
            )
            self._armed, self._refused = following, _NOT_REFUSED
        except PlayerError:
            # Not fatal: the song is started from here once this one has ended.
            self._refused = following

    # --- following what the SR11 does --------------------------------------------

    def _run(self):
        while not self._closed.is_set():
            lost = self._now.state == "lost"
            self._wake.wait(self._interval * (5 if lost else 1)
                            if self._now.state != "stopped" else None)
            self._wake.clear()
            with self._lock:
                if self._closed.is_set() or self._now.state == "stopped":
                    continue
                try:
                    self._look()
                except PlayerError:
                    self._failures += 1
                    if self._failures >= 3 and self._now.state != "lost":
                        self._set(state="lost", problem=LOST)
                except Exception:  # an answer this code did not foresee
                    self._set(state="stopped",
                              problem="The SR11's answer could not be understood.")

    def _look(self):
        """Ask the SR11 what it does, and follow it."""
        transport = self._ask("GetTransportInfo").get("CurrentTransportState")
        told = self._ask("GetPositionInfo")
        recovering = self._failures > 0
        self._failures = 0
        uri = (told.get("TrackURI") or "").strip()
        position = _duration_ms(told.get("RelTime")) or 0
        duration = _duration_ms(told.get("TrackDuration"))
        entry = self._queue[self._index]
        if self._shadow is None:
            self._follow(entry, uri, transport, position, duration)
            return

        # Capture the queue before Python acts. No URI leaves this player.
        previous = self._last_position
        observed = time.monotonic()
        startup_ms = None if self._has_played else max(0, int((observed - self._started_at) * 1000))
        following = self._following()
        armed = self._armed
        outcome = self._follow(entry, uri, transport, position, duration)
        try:
            relation = "missing" if not uri else "same" if uri == entry.uri else "other"
            if (relation == "other" and armed is not None and armed is following
                    and uri == armed.uri):
                relation = "next"
            if recovering and outcome == "Hold":
                outcome = "Recover"
            self._shadow.observe(
                transport, told.get("RelTime"), told.get("TrackDuration"),
                previous, position, duration,
                transport == "PLAYING" and _advances(previous, position),
                startup_ms=startup_ms,
                decision=(observed, relation, following is not None, recovering,
                          entry.song["duration_ms"], outcome),
            )
        except Exception:
            # Diagnostic failure must never interrupt playback or poll retries.
            self._shadow = None

    def _follow(self, entry, uri, transport, position, duration):
        """Apply the Python policy and label the branch for passive comparison."""
        outcome = "Hold"
        if uri and uri != entry.uri:
            if self._armed is not None and uri == self._armed.uri:
                if (not self._corrected and not self._near_end(self._now.position_ms)
                        and self._same(duration, entry.song["duration_ms"])
                        and not self._same(duration, self._armed.song["duration_ms"])):
                    # It names the next song but still plays this one.
                    self._start(self._index, again=True)
                    return "Correct"
                entry = self._advance()
                if entry is None:
                    return "Correct"
                outcome = "Adopt"
            elif self._age() < self.SETTLE:
                return "Wait"  # still about the song before
            else:
                self._armed = None
                self._set(state="stopped", position_ms=0, problem=TAKEN)
                return "Takeover"
        elif (self._armed is not None and self._armed.uri == entry.uri
              and transport == "PLAYING" and position < 5000
              and self._near_end(self._now.position_ms)):
            # The same song twice in a row: only the position tells.
            entry = self._advance()
            if entry is None:
                return "Correct"
            outcome = "Adopt"

        if transport == "PLAYING":
            self._notice(position)
        else:
            self._unsteady()
        if transport in ("PLAYING", "PAUSED_PLAYBACK", "TRANSITIONING"):
            position = self._believed(position)
            # It says PLAYING before it has tried to open the song, so only
            # a moving position proves anything.  Some songs never have one.
            late = self._age() > self.START_LIMIT
            if late and transport == "TRANSITIONING" and not self._has_played:
                self._failed(entry)
                return "Failed"
            # At first it still reports the old song's position and length.
            begun = self._steady and position <= self._age() * 1000 + 2000
            if transport == "PLAYING" and (begun or late):
                self._has_played = True
            if self._has_played and not self._sure and self._age() >= self.SURE:
                if self._is_wrong(entry, duration):
                    self._start(self._index, again=True)
                    return "Correct"
                self._sure, self._others = True, []
            state = "playing" if self._has_played else "starting"
            if transport == "PAUSED_PLAYBACK":
                state = "paused"
            self._set(state=state, position_ms=position,
                      duration_ms=duration or entry.song["duration_ms"], problem=None)
            self._arm()
        elif self._age() < self.SETTLE:
            return "Wait"
        elif not self._has_played and not self._over(entry):
            self._failed(entry)
            return "Failed"
        elif self._over(entry) or self._near_end(self._now.position_ms):
            # It finished, and the SR11 did not go on by itself.
            if self._following() is not None:
                self._start(self._index + 1)
                return "Advance"
            else:
                self._index, self._armed = 0, None
                self._set(state="stopped", position_ms=0,
                          duration_ms=self._queue[0].song["duration_ms"])
                return "Finish"
        else:
            # Stopped on the SR11 itself or by another app.
            self._armed = None
            self._set(state="stopped", position_ms=0)
            return "Interrupt"
        return outcome

    def _advance(self):
        """The SR11 went on to the song it was told about."""
        armed, self._armed = self._armed, None
        following = self._following()
        if following is not armed:
            # The queue changed at the last moment.
            if following is None:
                self._stop()
                return None
            self._start(self._index + 1)
            return None
        self._index += 1
        self._unsteady()
        self._started_at = self._changed_at = time.monotonic()
        # Whether the new song really plays is seen from the next answers.
        self._has_played = self._sure = False
        # Its length may still be the old song's for a moment.
        self._others, self._corrected = [], False
        self._length = armed.song["duration_ms"]
        self._set(position_ms=0, duration_ms=armed.song["duration_ms"])
        return armed

    def _stop(self):
        """Stop the SR11, keeping the queue."""
        self._set(state="stopped", position_ms=0)
        self._halt()

    def _halt(self):
        if self._settle(resume=False):
            self._unsteady()
            self._ask("Stop")

    def _failed(self, entry):
        self._armed = None
        self._set(state="stopped", position_ms=0, problem=(
            f"The SR11 could not play “{entry.song['title']}”. "
            "Its format may not be supported, or the server may not be reachable."))

    def _is_wrong(self, entry, duration):
        """The SR11 names the right song, but its length is an earlier one's.

        A length that is merely different proves nothing: servers often get it
        slightly wrong.  Corrected once, never in a circle.
        """
        return (not self._corrected and duration is not None
                and not self._same(duration, entry.song["duration_ms"])
                and entry.song["duration_ms"] is not None
                and any(self._same(duration, other) for other in self._others))

    @staticmethod
    def _same(one, other):
        """Whether two lengths are the same song's."""
        return one is not None and other is not None and abs(one - other) < 2000

    def _over(self, entry):
        """A very short song can be over before its position was seen to move."""
        length = entry.song["duration_ms"]
        return not self._sure and length is not None and length <= min(
            self._age(), self.START_LIMIT) * 1000

    def _age(self):
        return time.monotonic() - self._started_at

    def _near_end(self, position):
        duration = self._now.duration_ms
        return bool(duration) and position >= duration - max(
            3000, min(self.NEAR_END, duration // 4))

    def _believed(self, position):
        """Just after a change the SR11 still reports the old position."""
        if self._changed_at is not None:
            if position > (time.monotonic() - self._changed_at) * 1000 + 3000:
                return 0
            self._changed_at = None
        return position

    def _set(self, **changes):
        self._now = replace(self._now, **changes)
        self._publish()

    def _publish(self):
        current = self._queue[self._index] if self._queue else None
        self._status = {
            "state": self._now.state,
            "position_ms": self._now.position_ms,
            "duration_ms": self._now.duration_ms,
            "problem": self._now.problem,
            "current": current.public() if current else None,
            "index": self._index if current else None,
            "count": len(self._queue),
            "queue_revision": self._revision,
        }
