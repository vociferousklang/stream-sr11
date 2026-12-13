"""Guarded LOCAL playback operations from the December 4 captures."""
import errno
import json
import re
import socket
import sys
import time
from collections import deque
from .client import TCP_PORT, local_ipv4
from .library import (
    BrowseContext, PageResult, PaginationDiagnostics, PaginationResult, Track,
    parse_album_row, parse_artist_row, parse_genre_row, parse_track_row,
)
from .rust_decoder import new_decoder
from .protocol import Frame, IDENTIFY, OBSERVED_SR11_IDENTITY, ProtocolError
from .playback import progress_ms
from .rust_playback import new_playback
from .selection import (
    SELECTORS, SelectionEvidence, SelectionMismatchError, SelectionSource, SelectionTarget,
    SelectionTimings, _TARGET_TOKEN,
)

HEX4 = re.compile(rb'[0-9a-fA-F]{4}')


# macOS socket option numbers that Python 3.9 does not name.
_DARWIN_TCP_KEEPALIVE = 0x10
_DARWIN_TCP_RXT_CONNDROPTIME = 0x80


def detect_silent_loss(sock, *, idle=15, interval=5, count=3, unacknowledged=30):
    """Let the operating system notice an SR11 that vanished without closing.

    A power cut or a Wi-Fi drop sends nothing, so a passive reader would wait
    for ever. After ``idle`` quiet seconds the system's own TCP keepalive
    checks the link, and the read fails if ``count`` checks go unanswered.
    These are empty TCP segments answered by the SR11's network stack. They
    are not FiiO frames, and none are sent while progress updates arrive.
    Unsent or unacknowledged data gets a similar limit. An unsupported option
    is skipped: detection is then slower, and nothing else changes.
    """
    tcp = socket.IPPROTO_TCP
    options = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        (tcp, getattr(socket, 'TCP_KEEPINTVL', None), interval),
        (tcp, getattr(socket, 'TCP_KEEPCNT', None), count),
    ]
    if sys.platform == 'darwin':
        options += [
            (tcp, _DARWIN_TCP_KEEPALIVE, idle),
            (tcp, _DARWIN_TCP_RXT_CONNDROPTIME, unacknowledged),
        ]
    else:
        options.append((tcp, getattr(socket, 'TCP_KEEPIDLE', None), idle))
    for level, option, value in options:
        if option is None:
            continue
        try:
            sock.setsockopt(level, option, value)
        except OSError:
            continue


class ColdStartSelectionError(ValueError):
    """No current LOCAL track identity is available for fast selection."""


def parse_page(payload):
    if not HEX4.fullmatch(payload[:4]):
        raise ProtocolError('Missing library total')
    total = int(payload[:4], 16)
    try:
        rows = json.loads(payload[4:])
    except ValueError as exc:
        raise ProtocolError('Invalid library JSON') from exc
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ProtocolError('Expected library array of objects')
    return total, rows


def parse_status(payload):
    if not payload:
        return {}
    result = json.loads(payload)
    if not isinstance(result, dict):
        raise ProtocolError('Expected status object')
    if isinstance(result.get('song'), str):
        result['song'] = json.loads(result['song'])
    if 'song' in result and not isinstance(result['song'], dict):
        raise ProtocolError('Expected song object')
    return result


class LocalSession:
    """One TCP connection, one outstanding request; no automatic replay of writes."""
    def __init__(self, host, *, timeout=5.0, port=TCP_PORT):
        self.host = local_ipv4(host)
        if not 0 < timeout <= 60:
            raise ValueError('Timeout must be between 0 and 60 seconds')
        self.timeout = timeout
        self.port = port
        self.sock = None
        self.pending = deque()
        # Complete album listing remembered for this connection only.
        self._album_listing = None
        self.identified = False
        self.identity = None
        self.session_token = None
        self.operation_token = None
        self.frames_sent = 0
        self.connection_seconds = None
        self.identity_seconds = None
        self.stage = "not connected"
        self.selection_attempted = False
        self.command_attempted = False
        self.write_uncertain = False
        # Optional service-level hook: observer(phase, Frame) is called at the
        # actual playback-write boundary. It is unused by the production CLI.
        self.write_observer = None
        # Optional read-side hook: observer(command, status, progress_ms) is
        # called for each decoded a202/a103 frame. It is unused by the CLI.
        self.frame_observer = None
        self.playback = new_playback()
        self.decoder = new_decoder(self.playback)

    @property
    def control_uncertain(self):
        """Backward-compatible alias for the session-wide write flag."""
        return self.write_uncertain

    @control_uncertain.setter
    def control_uncertain(self, value):
        self.write_uncertain = value

    def _require_writable(self):
        if self.write_uncertain:
            raise RuntimeError('Previous playback write outcome uncertain; inspect device and open a new session')

    def __enter__(self):
        if self.sock is not None:
            raise RuntimeError('Session already open')
        self.stage = "TCP connection"
        self.selection_attempted = False
        self.command_attempted = False
        self.write_uncertain = False
        self.identity = None
        self.session_token = None
        self.frame_observer = None
        self.operation_token = None
        self.frames_sent = 0
        self.connection_seconds = None
        self.identity_seconds = None
        self.playback.close()
        self.playback = new_playback()
        self.decoder = new_decoder(self.playback)
        self.pending.clear()
        self._album_listing = None
        connection_start = time.monotonic()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.connection_seconds = round(time.monotonic() - connection_start, 6)
        try:
            detect_silent_loss(self.sock)
            self.stage = "device identification"
            identity_start = time.monotonic()
            self._send(IDENTIFY)
            reply = self._wait('a599', time.monotonic() + self.timeout)
            self.identity_seconds = round(time.monotonic() - identity_start, 6)
            if reply != OBSERVED_SR11_IDENTITY:
                raise ProtocolError('Unexpected identity; refusing further commands')
            self.identity = reply.encode().decode('ascii')
            self.session_token = object()
            self.operation_token = None
            self.identified = True
            self.stage = "identified"
            return self
        except BaseException:
            self.close()
            raise

    def _reset_session_state(self):
        self.playback.close()
        self.sock = None
        self.identified = False
        self.identity = None
        self.session_token = None
        self.operation_token = None
        self.frame_observer = None
        self.pending.clear()

    def close(self):
        """Close the socket immediately; existing callers keep this behaviour."""
        if self.sock is not None:
            self.sock.close()
        self._reset_session_state()

    def close_gracefully(self, timeout=5.0):
        """Half-close, wait boundedly for remote EOF, then release the socket.

        ``shutdown(SHUT_WR)`` sends a normal FIN while leaving the read side
        open. The method then waits up to ``timeout`` seconds for the peer to
        finish its side (``recv`` returning empty), draining any final
        unsolicited frames. The local socket is always closed afterwards. No
        application data is sent, and the connection is never reopened.

        The return value reports whether remote EOF was actually observed, so a
        caller can require graceful closure instead of inferring it from timing.
        """
        if not 0 < timeout <= 60:
            raise ValueError('Timeout must be between 0 and 60 seconds')
        result = {
            'graceful': True,
            'remote_eof': False,
            'timed_out': False,
            'waited_seconds': 0.0,
            'bytes_read': 0,
            'frames_observed': 0,
            'error': None,
        }
        sock = self.sock
        if sock is None:
            return result
        started = time.monotonic()
        deadline = started + timeout
        try:
            self._consume_pending()
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError as exc:
                # A peer that already closed can make shutdown fail; still try
                # to drain and observe its FIN.
                result['error'] = f'{type(exc).__name__}: {exc}'
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    result['timed_out'] = True
                    break
                sock.settimeout(min(left, 0.1))
                try:
                    data = sock.recv(4096)
                except (socket.timeout, TimeoutError):
                    continue
                except OSError as exc:
                    result['error'] = f'{type(exc).__name__}: {exc}'
                    break
                if not data:
                    result['remote_eof'] = True
                    break
                result['bytes_read'] += len(data)
                try:
                    frames = self.decoder.feed(data)
                except Exception as exc:
                    result['error'] = f'{type(exc).__name__}: {exc}'
                    break
                result['frames_observed'] += len(frames)
                for frame in frames:
                    self._observe(frame)
        finally:
            try:
                sock.close()
            except OSError:
                pass
            result['waited_seconds'] = round(time.monotonic() - started, 6)
            self._reset_session_state()
        return result

    def __exit__(self, *exc):
        self.close()

    def _notify_write_observer(self, phase, frame):
        """Optional boundary hook; no effect unless a service installs one."""
        observer = self.write_observer
        if observer is not None:
            observer(phase, frame)

    def _send(self, frame, deadline=None):
        if self.sock is None:
            raise ConnectionError('Session not connected')
        remaining = self.timeout if deadline is None else min(self.timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("SR11 request deadline exceeded")
        self.sock.settimeout(remaining)
        self.frames_sent += 1
        self.sock.sendall(frame.encode())

    def _receive(self, deadline):
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('SR11 response timed out')
            if self.pending:
                frame = self.pending.popleft()
                self._observe(frame)
                return frame
            self.sock.settimeout(left)
            try:
                data = self.sock.recv(4096)
            except TimeoutError as exc:
                # The system gave up on the link (see detect_silent_loss).
                # Python raises the same class as for an ordinary wait, which
                # the passive reader rightly ignores, so tell them apart.
                if exc.errno == errno.ETIMEDOUT:
                    raise ConnectionError('SR11 stopped responding') from exc
                raise
            if not data:
                self.decoder.finish()
                raise ConnectionError('SR11 closed connection')
            self.pending.extend(self.decoder.feed(data))

    def _observe(self, frame):
        command = frame.command.lower()
        change = (self.playback.take_change(frame)
                  if command in ("a103", "a202") and self.playback.staged else None)
        if command == 'a202':
            status = parse_status(frame.payload)
            self.playback.observe_status(frame.payload, status, change)
            observer = self.frame_observer
            if observer is not None:
                observer('a202', status, None)
        elif command == 'a103':
            value = self.playback.observe_progress(frame.payload, change)
            observer = self.frame_observer
            if observer is not None:
                observer('a103', None, value)

    def _consume_pending(self):
        # Preserve state from unsolicited messages instead of silently losing it.
        while self.pending:
            self._observe(self.pending.popleft())

    def _await_fresh_progress(self, deadline):
        """Wait for one fresh unsolicited a103 progress sample; no request is sent."""
        while True:
            frame = self._receive(deadline)
            if frame.command.lower() == 'a103':
                return self.playback.snapshot()['progress_ms']

    def _drain_available(self, *, quiet=0.02, max_rounds=16, max_bytes=65536,
                         partial_timeout=0.5):
        """Bounded pre-write drain that refuses to cross a partial frame.

        Complete frames are observed and removed from the decoded pending queue.
        Partial frames stay in the incremental decoder while the drain waits a
        bounded time for completion. If a partial frame remains, the selection
        fails closed before the write so a stale pre-write frame cannot later
        confirm the new selection. No request is sent.
        """
        if not 0 < quiet <= 0.5:
            raise ValueError('Drain quiet period must be between 0 and 0.5 seconds')
        if not 0 < max_rounds <= 1024 or not 0 < max_bytes <= 1 << 20:
            raise ValueError('Invalid drain bounds')
        if not 0 < partial_timeout <= 5:
            raise ValueError('Partial-frame timeout must be between 0 and 5 seconds')
        if self.sock is None:
            return 0
        self._consume_pending()
        observed = 0
        total = 0
        rounds = 0
        partial_deadline = time.monotonic() + partial_timeout
        previous_timeout = self.sock.gettimeout()
        try:
            self.sock.settimeout(quiet)
            while rounds < max_rounds and total < max_bytes:
                try:
                    data = self.sock.recv(min(4096, max_bytes - total))
                except (socket.timeout, TimeoutError):
                    if self.decoder.buffered_bytes:
                        if time.monotonic() >= partial_deadline:
                            raise ProtocolError(
                                'Partial pre-write frame remains; refusing selection'
                            )
                        continue
                    break
                if not data:
                    raise ConnectionError('SR11 closed connection during pre-write drain')
                total += len(data)
                rounds += 1
                frames = self.decoder.feed(data)
                observed += len(frames)
                self.pending.extend(frames)
                self._consume_pending()
            if self.decoder.buffered_bytes:
                raise ProtocolError('Partial pre-write frame remains; refusing selection')
        finally:
            self.sock.settimeout(previous_timeout)
        return observed

    def _wait(self, command, deadline):
        while True:
            frame = self._receive(deadline)
            if frame.command.lower() == command:
                return frame

    def _request(self, command, reply, payload=b'', *, deadline=None):
        if not self.identified:
            raise ConnectionError('Identity required')
        self._consume_pending()
        limit = time.monotonic() + self.timeout
        if deadline is not None:
            limit = min(limit, deadline)
        self._send(Frame(command, payload), limit)
        return self._wait(reply, limit).payload

    def _request_frame(self, command, reply, payload=b'', *, deadline=None):
        """Like ``_request`` but returns the exact matching reply frame."""
        if not self.identified:
            raise ConnectionError('Identity required')
        self._consume_pending()
        limit = time.monotonic() + self.timeout
        if deadline is not None:
            limit = min(limit, deadline)
        self._send(Frame(command, payload), limit)
        frame = self._wait(reply, limit)
        if frame.command.lower() != reply.lower():
            raise ProtocolError('Unexpected response command')
        return frame

    def _pages(self, command, reply, suffix=b''):
        rows = []
        expected = None
        deadline = time.monotonic() + max(20.0, self.timeout)
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError('Library pagination timed out')
            total, page = parse_page(self._request(command, reply, f'{len(rows):04x}'.encode() + suffix))
            if expected is None:
                expected = total
            if total != expected or len(page) != min(6, total - len(rows)):
                raise ProtocolError('Library pagination changed or returned unexpected page size')
            rows.extend(page)
            if len(rows) == total:
                return rows

    @staticmethod
    def _context_name(value, label, *, allow_utf8=False):
        if not isinstance(value, str) or not value or '\x00' in value:
            raise ValueError(f'{label} must be a nonempty string')
        if not allow_utf8 and not value.isascii():
            raise ValueError(f'{label} must be ASCII until non-ASCII request encoding is verified')
        return value

    def _browse(self, context, command, reply, suffix, parser, *, deadline_seconds=120.0,
                page_delay=0.05, max_pages=10000, progress=None, cancel=None):
        """Read-only pagination with explicit completeness and diagnostics.

        A timeout, cancellation, repeated page, duplicate track ID, inconsistent
        total, missing progress or short page before the reported total returns a
        partial result instead of silently claiming completeness. Malformed JSON
        or invalid row schemas raise ProtocolError. No request is retried.
        """
        if not 0 < deadline_seconds <= 600:
            raise ValueError('deadline_seconds must be between 0 and 600')
        if not 0 <= page_delay <= 5:
            raise ValueError('page_delay must be between 0 and 5 seconds')
        if not 0 < max_pages <= 100000:
            raise ValueError('max_pages must be positive and bounded')
        start = time.monotonic()
        deadline = start + deadline_seconds
        rows = []
        offsets = []
        page_sizes = []
        seen_pages = set()
        seen_ids = set()
        duplicate_ids = []
        expected_total = None
        reason = None
        while True:
            if cancel is not None and cancel():
                reason = 'cancelled'
                break
            if time.monotonic() >= deadline:
                reason = 'deadline'
                break
            if len(page_sizes) >= max_pages:
                reason = 'page_limit'
                break
            if len(rows) > 0xffff:
                reason = 'offset_limit'
                break
            offset = len(rows)
            payload = f'{offset:04x}'.encode('ascii') + suffix
            try:
                total, raw_rows = parse_page(self._request(command, reply, payload, deadline=deadline))
            except (TimeoutError, socket.timeout):
                reason = 'timeout'
                break
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                reason = 'inconsistent_total'
                break
            if len(raw_rows) > 6:
                raise ProtocolError('Library page exceeds observed six-row structure')
            typed_rows = [parser(row) for row in raw_rows]
            signature = tuple(
                json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
                for row in raw_rows
            )
            if signature in seen_pages:
                reason = 'repeated_page'
                break
            seen_pages.add(signature)
            page_ids = [row.id for row in typed_rows if isinstance(row, Track)]
            page_duplicates = [
                track_id for track_id in page_ids
                if track_id in seen_ids or page_ids.count(track_id) > 1
            ]
            if page_duplicates:
                duplicate_ids.extend(page_duplicates)
                reason = 'duplicate_id'
                break
            seen_ids.update(page_ids)
            if not typed_rows and len(rows) < total:
                reason = 'no_progress'
                break
            rows.extend(typed_rows)
            offsets.append(offset)
            page_sizes.append(len(typed_rows))
            if progress is not None:
                progress(len(rows), total, len(page_sizes))
            if len(rows) == total:
                reason = None
                break
            if len(rows) > total:
                reason = 'overrun'
                break
            if len(typed_rows) < 6:
                reason = 'short_page_before_total'
                break
            if page_delay:
                time.sleep(page_delay)
        elapsed = round(time.monotonic() - start, 3)
        complete = expected_total is not None and len(rows) == expected_total and reason is None
        if not complete and reason is None:
            reason = 'incomplete'
        diagnostics = PaginationDiagnostics(
            page_sizes=tuple(page_sizes),
            offsets=tuple(offsets),
            duplicate_ids=tuple(duplicate_ids),
            repeated_page=reason == 'repeated_page',
            elapsed_seconds=elapsed,
            stopped_reason=reason,
        )
        return PaginationResult(
            context=context,
            rows=tuple(rows),
            reported_total=expected_total,
            retrieved_count=len(rows),
            pages=len(page_sizes),
            complete=complete,
            reason=reason,
            diagnostics=diagnostics,
        )

    def all_songs(self, **kwargs):
        self.stage = 'all songs listing'
        return self._browse(BrowseContext.ALL_SONGS, '0401', 'a401', b'', parse_track_row, **kwargs)

    def albums(self, **kwargs):
        self.stage = 'album listing'
        return self._browse(BrowseContext.ALBUM, '0403', 'a403', b'', parse_album_row, **kwargs)

    def _albums_for_selection(self, deadline_seconds, page_delay, cancel):
        """Album listing used to prove an album name is unique.

        The first album selection on a connection reads the full listing from
        the device; a complete listing is then reused for later selections on
        the same connection. A new connection reads it again.
        Incomplete listings are never remembered. The album's own track page
        is still fetched and validated (title, ID and total) for every
        selection, so a changed drive fails closed rather than selecting
        blindly.
        """
        cached = self._album_listing
        if cached is not None:
            return cached
        listing = self.albums(
            deadline_seconds=deadline_seconds, page_delay=page_delay,
            cancel=cancel,
        )
        if listing.complete:
            self._album_listing = listing
        return listing

    def forget_album_listing(self):
        """Drop the remembered album listing (for example after a refresh)."""
        self._album_listing = None

    def album_tracks(self, album, **kwargs):
        album = self._context_name(album, 'Album', allow_utf8=True)
        self.stage = 'album track listing'
        return self._browse(
            BrowseContext.ALBUM_TRACKS, '0413', 'a413', album.encode('utf-8'),
            lambda row: parse_track_row(row, album=album), **kwargs,
        )

    def genres(self, **kwargs):
        self.stage = 'genre listing'
        return self._browse(BrowseContext.GENRE, '0404', 'a404', b'', parse_genre_row, **kwargs)

    def genre_tracks(self, genre, **kwargs):
        genre = self._context_name(genre, 'Genre', allow_utf8=True)
        self.stage = 'genre track listing'
        return self._browse(
            BrowseContext.GENRE_TRACKS, '0414', 'a414', genre.encode('utf-8'),
            parse_track_row, **kwargs,
        )

    def artist_list(self, **kwargs):
        self.stage = 'typed artist listing'
        return self._browse(BrowseContext.ARTIST, '0402', 'a402', b'', parse_artist_row, **kwargs)

    def artists(self):
        self.stage = "artist listing"
        return self._pages('0402', 'a402')

    def tracks(self, artist):
        if not artist or '\x00' in artist:
            raise ValueError('Artist must be a nonempty name')
        self.stage = 'track listing'
        return self._pages('0412', 'a412', artist.encode('utf-8'))

    def artist_tracks(self, artist, **kwargs):
        """Typed, completeness-aware artist track listing used by selection."""
        artist = self._context_name(artist, 'Artist', allow_utf8=True)
        self.stage = 'artist track listing'
        return self._browse(
            BrowseContext.ARTIST_TRACKS, '0412', 'a412', artist.encode('utf-8'),
            parse_track_row, **kwargs,
        )

    def _page(self, context, command, reply, suffix, position, parser, *,
              expected_id=None, expected_title=None, deadline_seconds=30.0):
        """Retrieve and validate one isolated six-row page for a position.

        Read-only. This is intentionally not used by the selection path; a
        successful isolated page does not prove that the full catalogue or
        sequential pagination is unchanged.
        """
        if not 0 < deadline_seconds <= 600:
            raise ValueError('deadline_seconds must be between 0 and 600')
        if expected_id is not None and (type(expected_id) is not int or expected_id < 0):
            raise ValueError('Expected track ID must be a non-negative integer')
        if expected_title is not None and (not isinstance(expected_title, str) or not expected_title):
            raise ValueError('Expected track title must be a nonempty string')
        position = self._validate_position(position)
        offset = (position // 6) * 6
        row_index = position % 6
        if offset > 0xffff:
            raise ValueError('Page offset cannot be represented in four hex characters')
        self.stage = f'{context.value} page retrieval'
        deadline = time.monotonic() + deadline_seconds
        frame = self._request_frame(
            command, reply, f'{offset:04x}'.encode('ascii') + suffix, deadline=deadline,
        )
        total, raw_rows = parse_page(frame.payload)
        if type(total) is not int or total < 0:
            raise ProtocolError('Invalid reported total')
        if position >= total:
            raise SelectionMismatchError('Requested position is outside the reported catalogue total')
        expected_page_size = min(6, total - offset)
        if len(raw_rows) > 6:
            raise ProtocolError('Library page exceeds observed six-row structure')
        if len(raw_rows) != expected_page_size:
            raise ProtocolError('Library page size does not match the reported total')
        rows = tuple(parser(row) for row in raw_rows)
        if row_index >= len(rows):
            raise ProtocolError('Requested row is missing from the page')
        target = rows[row_index]
        if type(target.id) is not int:
            raise ProtocolError('Invalid target device track ID')
        if expected_id is not None and target.id != expected_id:
            raise SelectionMismatchError('Target device track ID does not match the expected ID')
        if expected_title is not None and target.title != expected_title:
            raise SelectionMismatchError('Target track title does not match the expected title')
        return PageResult(
            context=context,
            offset=offset,
            row_index=row_index,
            reported_total=total,
            expected_page_size=expected_page_size,
            rows=rows,
            target=target,
            page_complete=len(rows) == expected_page_size,
        )

    def all_songs_page(self, position, *, expected_id=None, expected_title=None, deadline_seconds=30.0):
        """Read one isolated All Songs page for a zero-based position."""
        return self._page(
            BrowseContext.ALL_SONGS, '0401', 'a401', b'', position, parse_track_row,
            expected_id=expected_id, expected_title=expected_title,
            deadline_seconds=deadline_seconds,
        )

    def artist_tracks_page(self, artist, position, *, expected_id=None, expected_title=None,
                           deadline_seconds=30.0):
        """Read one isolated artist-track page for a zero-based position."""
        artist = self._context_name(artist, 'Artist', allow_utf8=True)
        return self._page(
            BrowseContext.ARTIST_TRACKS, '0412', 'a412', artist.encode('utf-8'), position,
            parse_track_row, expected_id=expected_id, expected_title=expected_title,
            deadline_seconds=deadline_seconds,
        )

    def album_tracks_page(self, album, position, *, expected_id=None, expected_title=None,
                          deadline_seconds=30.0):
        """Read one isolated album-track page for a zero-based position."""
        album = self._context_name(album, 'Album', allow_utf8=True)
        return self._page(
            BrowseContext.ALBUM_TRACKS, '0413', 'a413', album.encode('utf-8'), position,
            lambda row: parse_track_row(row, album=album),
            expected_id=expected_id, expected_title=expected_title,
            deadline_seconds=deadline_seconds,
        )

    def genre_tracks_page(self, genre, position, *, expected_id=None, expected_title=None,
                          deadline_seconds=30.0):
        """Read one isolated genre-track page for a zero-based position."""
        genre = self._context_name(genre, 'Genre', allow_utf8=True)
        return self._page(
            BrowseContext.GENRE_TRACKS, '0414', 'a414', genre.encode('utf-8'), position,
            parse_track_row, expected_id=expected_id, expected_title=expected_title,
            deadline_seconds=deadline_seconds,
        )

    def status(self):
        self.stage = 'playback status'
        return parse_status(self._request('0202', 'a202'))

    def watch(self, seconds=5.0):
        """Observe notifications on this connection for a bounded period."""
        if not 0 < seconds <= 60:
            raise ValueError('Watch duration must be between 0 and 60 seconds')
        if not self.identified:
            raise ConnectionError('Identity required')
        self.stage = 'observing playback'
        deadline = time.monotonic() + seconds
        events = []
        while time.monotonic() < deadline:
            try:
                frame = self._receive(deadline)
            except (socket.timeout, TimeoutError):
                if time.monotonic() >= deadline:
                    break
                raise
            if frame.command.lower() in ('a202', 'a103'):
                events.append({'command': frame.command.lower(), **self.playback.snapshot()})
        return {'events': events, 'observed': self.playback.snapshot()}

    def observe_events(self, *, deadline, cancel=None, on_event=None,
                       read_slice=0.25):
        """Passively process a202/a103 notifications until deadline/cancellation.

        No request is sent. Short read slices only check cancellation; they are
        not device polling. Transport closure propagates to the caller.
        """
        if not self.identified:
            raise ConnectionError('Identity required')
        if not isinstance(deadline, (int, float)):
            raise ValueError('A monotonic deadline is required')
        if not 0 < read_slice <= 5:
            raise ValueError('read_slice must be between 0 and 5 seconds')
        if cancel is not None and not callable(cancel):
            raise ValueError('cancel must be callable')
        events = []
        cancelled = False
        while True:
            if cancel is not None and cancel():
                cancelled = True
                break
            now = time.monotonic()
            if now >= deadline:
                break
            slice_deadline = min(deadline, now + read_slice)
            try:
                frame = self._receive(slice_deadline)
            except (socket.timeout, TimeoutError):
                continue
            command = frame.command.lower()
            if command not in ('a202', 'a103'):
                continue
            event = {'command': command, 'observed': self.playback.snapshot()}
            if command == 'a202':
                event['status'] = parse_status(frame.payload)
            else:
                event['progress_ms'] = progress_ms(frame.payload)
            events.append(event)
            if on_event is not None:
                on_event(event)
        return {
            'events': events,
            'observed': self.playback.snapshot(),
            'cancelled': cancelled,
        }

    def control(self, action, *, position_ms=None, require_playing=False,
                require_paused=False, require_pre_seek_progress=False,
                pre_seek_margin_ms=10000, expected_track_id=None):
        """Send one captured button/seek request. Never reconnect or retry.

        Results describe subsequent observations, not protocol acknowledgements.
        The device owns Previous's restart/previous-track timing threshold.
        ``require_playing`` and ``require_paused`` are opt-in state guards for
        pause-only/resume-only toggles. ``require_pre_seek_progress`` requires a
        fresh ``a103`` sample sufficiently different from the seek target before
        the write, so ordinary playback advancement cannot explain confirmation.
        ``expected_track_id`` refuses a seek, before any write, when the device
        is no longer playing the track the position was chosen for.
        """
        self.command_attempted = False
        if action not in ('toggle', 'next', 'previous', 'seek'):
            raise ValueError('Unknown playback control')
        if (type(require_playing) is not bool or type(require_paused) is not bool
                or type(require_pre_seek_progress) is not bool):
            raise ValueError('State/seek guards must be booleans')
        if type(pre_seek_margin_ms) is not int or pre_seek_margin_ms < 0:
            raise ValueError('pre_seek_margin_ms must be a non-negative integer')
        if require_playing and require_paused:
            raise ValueError('require_playing and require_paused are mutually exclusive')
        if require_playing and action != 'toggle':
            raise ValueError('require_playing applies only to toggle')
        if require_paused and action != 'toggle':
            raise ValueError('require_paused applies only to toggle')
        if require_pre_seek_progress and action != 'seek':
            raise ValueError('require_pre_seek_progress applies only to seek')
        if expected_track_id is not None:
            if action != 'seek':
                raise ValueError('expected_track_id applies only to seek')
            if type(expected_track_id) is not int or expected_track_id < 0:
                raise ValueError('expected_track_id must be a non-negative integer')
        self._require_writable()
        if action == 'seek':
            if type(position_ms) is not int or not 0 <= position_ms <= 0xffffffff:
                raise ValueError('Seek requires integer milliseconds in the unsigned 32-bit range')
        elif position_ms is not None:
            raise ValueError('Only seek accepts a position')
        self.stage = 'control preflight status'
        baseline = self.status()
        self._consume_pending()
        # Require a fresh, full LOCAL status. Cached/empty/partial state alone
        # cannot authorize a write on a newly connected controller.
        song = baseline.get('song', {})
        if baseline.get('work_mode') != 'LOCAL' or type(song.get('id')) is not int:
            raise ValueError('Full LOCAL song status required before playback control')
        current = self.playback.snapshot()
        state = current['status'].get('state')
        if type(state) is not int or state not in (0, 1):
            raise ValueError('Stable playing/paused state required; inspect status before trying again')
        if require_playing and state != 0:
            raise ValueError('Playing state required for this toggle; refusing to resume playback')
        if require_paused and state != 1:
            raise ValueError('Paused state required for this toggle; refusing to pause again')
        if action != 'toggle' and state != 0:
            raise ValueError('Next, Previous and seek are currently verified only during playback')
        if action == 'seek':
            duration = song.get('song_duration_time')
            if type(duration) is not int or duration <= 0 or position_ms >= duration:
                raise ValueError('Seek must be within the reported track duration')
            command = Frame('0103', f'{position_ms:08x}'.encode('ascii'))
        else:
            command = Frame('0201', {'toggle': b'0000', 'next': b'0001', 'previous': b'0002'}[action])
        initial_id = current['status'].get('song', {}).get('id')
        if expected_track_id is not None and initial_id != expected_track_id:
            raise ValueError('The song changed before the seek; nothing was sent')
        if action == 'seek' and require_pre_seek_progress:
            self.stage = 'pre-seek progress'
            pre_progress = self._await_fresh_progress(
                time.monotonic() + self.timeout,
            )
            current = self.playback.snapshot()
            current_id = current['status'].get('song', {}).get('id')
            if current_id != initial_id:
                raise ValueError('Track identity changed while establishing pre-seek progress')
            if current['status'].get('state') != 0:
                raise ValueError('Playback left state 0 while establishing pre-seek progress')
            if type(pre_progress) is not int:
                raise ValueError('Fresh pre-seek progress is required')
            if abs(pre_progress - position_ms) < pre_seek_margin_ms:
                raise ValueError('Pre-seek progress is too close to the requested seek position')
            initial_progress = pre_progress
        else:
            initial_progress = current['progress_ms']
        wanted_state = 1 - state
        self.stage = action + ' command'
        deadline = time.monotonic() + self.timeout
        self._notify_write_observer('before_send', command)
        self.command_attempted = True  # sendall can fail after a partial send.
        self.write_uncertain = True
        self._send(command, deadline)
        self._notify_write_observer('after_send', command)
        self.stage = action + ' observation'
        events = []
        while True:
            frame = self._receive(deadline)
            if frame.command.lower() not in ('a202', 'a103'):
                continue
            observed = self.playback.snapshot()
            events.append({'command': frame.command.lower(), **observed})
            status = observed['status']
            changed = status.get('song', {}).get('id') != initial_id
            effect = None
            if action == 'toggle' and frame.command.lower() == 'a202':
                if not changed and parse_status(frame.payload).get('state') == wanted_state:
                    effect = 'paused' if wanted_state == 1 else 'playing'
            elif action in ('next', 'previous'):
                if changed and status.get('state') == 0:
                    effect = 'track_changed'
                elif action == 'previous' and not changed and frame.command.lower() == 'a103':
                    # No guessed restart threshold; report the actual observation.
                    if observed['progress_ms'] == 0 or (initial_progress is not None and observed['progress_ms'] < initial_progress):
                        effect = 'progress_reset'
            elif action == 'seek' and frame.command.lower() == 'a103' and not changed:
                if observed['progress_ms'] == position_ms:
                    effect = 'seek_position_observed'
            if effect:
                self.write_uncertain = False
                return {'action': action, 'sent_ascii': command.encode().decode('ascii'),
                        'effect': effect, 'before': current, 'observed': observed,
                        'events': events, 'note': 'Observed after one request; no transaction ID or independent audio verification. No automatic retry.'}

    def toggle(self, *, require_playing=False, require_paused=False):
        return self.control(
            'toggle', require_playing=require_playing,
            require_paused=require_paused,
        )

    def next_track(self):
        return self.control('next')

    def previous_track(self):
        return self.control('previous')

    def seek(self, position_ms, *, require_pre_seek_progress=False,
             pre_seek_margin_ms=10000, expected_track_id=None):
        return self.control(
            'seek', position_ms=position_ms,
            require_pre_seek_progress=require_pre_seek_progress,
            pre_seek_margin_ms=pre_seek_margin_ms,
            expected_track_id=expected_track_id,
        )

    def settings(self, *, deadline=None):
        """Observed settings read; associated with storage availability."""
        self.stage = 'device settings request'
        result = json.loads(self._request('0501', 'a501', deadline=deadline))
        if not isinstance(result, dict) or not result:
            raise ProtocolError('Expected nonempty device settings object')
        return result

    def storage(self, *, deadline=None):
        """Observed mnt/ root listing, not proof of actual filesystem mount."""
        self.stage = 'checking USB storage'
        total, rows = parse_page(self._request('0408', 'a408', b'0000mnt/', deadline=deadline))
        if total != len(rows) or (total and not rows):
            raise ProtocolError('Inconsistent storage root listing')
        return rows

    @staticmethod
    def _known_usb(entries):
        return any(e.get('fileName') == 'udisk1' and e.get('filePath') == '/tmp/udisk1'
                   and e.get('isDir') is True for e in entries)

    def ensure_ready(self, *, readiness_timeout=20.0, poll_interval=0.5):
        """Establish storage readiness without unnecessary settings reads.

        Root first. If a recognised storage entry is already visible, skip the
        settings read (warm path). If the root is genuinely empty, retain the
        live-validated settings-initialisation sequence and poll for storage
        (cold path). Malformed or unrecognised roots, settings timeouts and
        unsuccessful confirmation fail closed before selection.
        """
        if not 0 < readiness_timeout <= 60 or not 0 < poll_interval <= 5:
            raise ValueError('Invalid readiness timeout or poll interval')
        start = time.monotonic()
        deadline = start + readiness_timeout
        before = self.storage(deadline=deadline)
        if self._known_usb(before):
            self.stage = 'ready for playback'
            return {'ready': True, 'initial_storage': before, 'storage': before,
                    'settings': None, 'settings_skipped': True,
                    'readiness_path': 'warm-root-visible',
                    'checks_after_settings': 0, 'settings_seconds': None,
                    'seconds_since_settings_request': None,
                    'total_seconds': round(time.monotonic() - start, 3)}
        if before:
            raise ProtocolError('Unrecognised storage entries; refusing readiness')
        settings_start = time.monotonic()
        settings = self.settings(deadline=deadline)
        settings_elapsed = time.monotonic() - settings_start
        attempts = 0
        while True:
            self.stage = 'initialising USB storage'
            if time.monotonic() >= deadline:
                raise TimeoutError('udisk1 not available within readiness deadline')
            entries = self.storage(deadline=deadline)
            attempts += 1
            if self._known_usb(entries):
                self.stage = 'ready for playback'
                return {'ready': True, 'initial_storage': before, 'storage': entries,
                        'settings': settings, 'settings_skipped': False,
                        'readiness_path': 'cold-settings-initialised',
                        'checks_after_settings': attempts,
                        'settings_seconds': round(settings_elapsed, 3),
                        'seconds_since_settings_request': round(time.monotonic() - settings_start, 3),
                        'total_seconds': round(time.monotonic() - start, 3)}
            if entries:
                raise ProtocolError('Unrecognised storage entries; refusing readiness')
            self.stage = 'initialising USB storage'
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))

    @staticmethod
    def _validate_position(position):
        if type(position) is not int or not 0 <= position <= 0xffff:
            raise ValueError('Position must be an integer in the four-hex-character range 0..65535')
        return position

    @staticmethod
    def _validate_expected(expected_title, expected_id):
        if not isinstance(expected_title, str) or not expected_title:
            raise ValueError('Expected track title required')
        if expected_id is not None and (type(expected_id) is not int or expected_id < 0):
            raise ValueError('Expected track ID must be a non-negative integer')

    @staticmethod
    def _require_complete(listing):
        if not listing.complete:
            raise ValueError(
                f'Fresh {listing.context.value} listing incomplete ({listing.reason}); refusing selection'
            )
        return listing

    @classmethod
    def _require_unique_context(cls, listing, name, label):
        cls._require_complete(listing)
        matches = [row for row in listing.rows if getattr(row, 'name', None) == name]
        if not matches:
            raise SelectionMismatchError(f'{label} {name!r} is not present in the fresh context listing')
        if len(matches) > 1:
            raise SelectionMismatchError(f'{label} {name!r} is ambiguous in the fresh context listing')
        return matches[0]

    def _validate_fast_options(self, fast, fallback_to_full, expected_id,
                               expected_total, allow_cold_start=False):
        if type(fast) is not bool or type(fallback_to_full) is not bool:
            raise ValueError('fast and fallback_to_full must be booleans')
        if type(allow_cold_start) is not bool:
            raise ValueError('allow_cold_start must be a boolean')
        if fallback_to_full and not fast:
            raise ValueError('fallback_to_full requires fast selection')
        if allow_cold_start and not fast:
            raise ValueError('allow_cold_start requires fast selection')
        if fast and expected_id is None:
            raise ValueError('Fast selection requires an expected device track ID')
        if expected_total is not None and (type(expected_total) is not int or expected_total < 0):
            raise ValueError('Expected total must be a non-negative integer')

    def _begin_operation(self):
        self.operation_token = object()
        return self.operation_token

    def _current_track_id(self):
        self.stage = 'current playback identity'
        status = self.status()
        song = status.get('song')
        if (status.get('work_mode') != 'LOCAL' or not isinstance(song, dict)
                or type(song.get('id')) is not int):
            raise ColdStartSelectionError('Fresh full LOCAL song identity required for fast selection')
        return song['id']

    def _fast_current_identity(self, timing=None):
        start = time.monotonic()
        try:
            return self._current_track_id()
        finally:
            if timing is not None:
                timing['current_identity_seconds'] = round(time.monotonic() - start, 6)

    def _build_target(self, *, context, context_name, position, track, expected_title,
                      expected_id, expected_total, selector, suffix, evidence):
        if self.identity is None:
            raise ConnectionError('Identity required')
        if expected_id is not None:
            if type(expected_id) is not int or expected_id < 0:
                raise ValueError('Expected device track ID is invalid')
            if track.id != expected_id:
                raise SelectionMismatchError('Track device ID does not match the expected ID')
        if track.title != expected_title:
            raise SelectionMismatchError('Track title does not match the expected title')
        if expected_total is not None and expected_total != evidence.reported_total:
            raise SelectionMismatchError('Reported catalogue total does not match the expected total')
        return SelectionTarget(
            device_identity=self.identity,
            context=context,
            context_name=context_name,
            position=position,
            track=track,
            expected_id=track.id,
            expected_title=expected_title,
            expected_total=evidence.reported_total,
            selector=selector,
            suffix=suffix,
            evidence=evidence,
            session_token=self.session_token,
            operation_token=self.operation_token,
            _token=_TARGET_TOKEN,
        )

    def _resolve_full_target(self, context, context_name, position, expected_title,
                             expected_id, expected_total, listing, selector, suffix):
        self.stage = 'validating target track'
        self._validate_position(position)
        self._require_complete(listing)
        if listing.context != context:
            raise ProtocolError('Listing context does not match the selection context')
        rows = listing.rows
        if position >= len(rows):
            raise SelectionMismatchError('Track position does not exist in the fresh context listing')
        track = rows[position]
        if not isinstance(track, Track):
            raise ProtocolError('Fresh context listing did not return typed tracks')
        evidence = SelectionEvidence(
            source=SelectionSource.FULL_LISTING,
            reported_total=listing.reported_total,
            listing_pages=listing.pages,
            listing_complete=listing.complete,
            note='Full-context listing',
        )
        return self._build_target(
            context=context, context_name=context_name, position=position, track=track,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, selector=selector, suffix=suffix,
            evidence=evidence,
        )

    def _resolve_page_target(self, context, context_name, position, expected_title,
                             expected_id, expected_total, page, selector, suffix):
        self.stage = 'validating target track'
        self._validate_position(position)
        if not isinstance(page, PageResult):
            raise ProtocolError('Targeted page result required')
        if page.context != context:
            raise ProtocolError('Page context does not match the selection context')
        if page.offset != (position // 6) * 6 or page.row_index != position % 6:
            raise SelectionMismatchError('Targeted page does not match the requested position')
        if not page.page_complete:
            raise ProtocolError('Targeted page is incomplete')
        if expected_id is not None and page.target.id != expected_id:
            raise SelectionMismatchError('Targeted page device ID does not match the expected ID')
        if page.target.title != expected_title:
            raise SelectionMismatchError('Targeted page title does not match the expected title')
        evidence = SelectionEvidence(
            source=SelectionSource.TARGETED_PAGE,
            reported_total=page.reported_total,
            page_offset=page.offset,
            page_row_index=page.row_index,
            page_size=len(page.rows),
            page_complete=page.page_complete,
            note=page.note,
        )
        return self._build_target(
            context=context, context_name=context_name, position=position, track=page.target,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, selector=selector, suffix=suffix,
            evidence=evidence,
        )

    def _execute_selection(self, target, *, prior_id=None, readiness=None, timing=None,
                           operation_start=None, operation_frames=None,
                           fallback_used=False, fallback_reason=None):
        """One validated selection write and its hardened confirmation.

        The caller must supply a SelectionTarget created by a resolver. This
        method revalidates its invariants and binds it to the current identified
        device before transmitting exactly one ``0100`` frame.
        """
        if not isinstance(target, SelectionTarget):
            raise ValueError('A validated SelectionTarget is required')
        if self.session_token is None or target.session_token is not self.session_token:
            raise ValueError('Selection target belongs to a different session')
        if self.operation_token is None or target.operation_token is not self.operation_token:
            raise ValueError('Selection target belongs to a different operation')
        if self.identity is None or target.device_identity != self.identity:
            raise ValueError('Selection target does not belong to the current identified device')
        self._validate_position(target.position)
        self._validate_expected(target.expected_title, target.expected_id)
        if target.selector != SELECTORS.get(target.context):
            raise ValueError('Selection target selector is inconsistent')
        if not target.suffix.isascii() or '\x00' in target.suffix:
            raise ValueError('Selection target suffix must be ASCII')
        command = Frame(
            '0100',
            f'{target.position:04x}'.encode('ascii')
            + target.selector.encode('ascii')
            + target.suffix.encode('ascii'),
        )
        command.encode()
        timing = dict(timing or {})
        operation_start = operation_start if operation_start is not None else time.monotonic()
        self.stage = 'sending playback command'
        self._drain_available()
        self._notify_write_observer('before_send', command)
        self.selection_attempted = True
        self.write_uncertain = True
        write_start = time.monotonic()
        self._send(command)
        write_seconds = time.monotonic() - write_start
        self._notify_write_observer('after_send', command)
        self.stage = 'confirming playback'
        deadline = time.monotonic() + max(10.0, self.timeout)
        matched_song = None
        matched_state = None
        first_progress = None
        observed_states = []
        prior_track_notifications = 0
        material_conflicts = 0
        matching_seconds = None
        playing_seconds = None
        progress_seconds = None
        while True:
            frame = self._receive(deadline)
            command_name = frame.command.lower()
            if command_name == 'a202':
                status = parse_status(frame.payload)
                state = status.get('state')
                if state is not None:
                    if type(state) is not int or state not in (0, 1, 2):
                        raise ProtocolError('Unexpected playback state during selection confirmation')
                    observed_states.append(state)
                song = status.get('song')
                if isinstance(song, dict):
                    matches = (
                        type(song.get('id')) is int
                        and song.get('id') == target.track.id
                        and type(song.get('pos_id')) is int
                        and song.get('pos_id') == target.position + 1
                        and song.get('song_name') == target.expected_title
                    )
                    if matches:
                        if matched_song is None:
                            first_progress = None
                            matching_seconds = time.monotonic() - write_start
                        matched_song = song
                        if state is not None:
                            if matched_state != state:
                                first_progress = None
                            matched_state = state
                            if state == 0 and playing_seconds is None:
                                playing_seconds = time.monotonic() - write_start
                    else:
                        if matched_song is None and prior_id is not None and song.get('id') == prior_id:
                            prior_track_notifications += 1
                            first_progress = None
                            matched_state = None
                        elif prior_id is None:
                            # Conservative path: reset and allow a later matching status.
                            matched_song = None
                            matched_state = None
                            first_progress = None
                            material_conflicts += 1
                        else:
                            material_conflicts += 1
                            raise ProtocolError('Conflicting track identity after selection')
                elif matched_song is not None and state is not None:
                    if state != matched_state:
                        matched_state = state
                        first_progress = None
                        if state == 0 and playing_seconds is None:
                            playing_seconds = time.monotonic() - write_start
            elif command_name == 'a103' and matched_song is not None and matched_state == 0:
                progress = progress_ms(frame.payload)
                if first_progress is None:
                    first_progress = progress
                elif progress > first_progress:
                    self.write_uncertain = False
                    progress_seconds = time.monotonic() - write_start
                    timings = SelectionTimings(
                        connection_seconds=self.connection_seconds,
                        identity_seconds=self.identity_seconds,
                        readiness_seconds=(readiness or {}).get('total_seconds'),
                        context_validation_seconds=timing.get('context_validation_seconds'),
                        page_retrieval_seconds=timing.get('page_retrieval_seconds'),
                        selection_write_seconds=round(write_seconds, 6),
                        matching_status_seconds=(round(matching_seconds, 6)
                                                 if matching_seconds is not None else None),
                        playing_state_seconds=(round(playing_seconds, 6)
                                               if playing_seconds is not None else None),
                        current_identity_seconds=timing.get('current_identity_seconds'),
                        progress_confirmation_seconds=round(progress_seconds, 6),
                        total_seconds=round(time.monotonic() - operation_start, 6),
                        network_requests=((self.frames_sent - operation_frames)
                                          if operation_frames is not None else None),
                    )
                    return {
                        'context': target.context.value,
                        'selector': target.selector,
                        'suffix': target.suffix,
                        'source': target.evidence.source.value,
                        'fallback_used': fallback_used,
                        'fallback_reason': fallback_reason,
                        'readiness': readiness,
                        'track': target.track,
                        'position': target.position,
                        'pos_id': target.position + 1,
                        'expected_id': target.expected_id,
                        'expected_total': target.expected_total,
                        'evidence': target.evidence,
                        'timings': timings,
                        'prior_id': prior_id,
                        'prior_track_notifications': prior_track_notifications,
                        'material_conflicts': material_conflicts,
                        'reported_song': matched_song,
                        'observed_states': observed_states,
                        'confirmation_state': matched_state,
                        'progress_ms': [first_progress, progress],
                        'sent_ascii': command.encode().decode('ascii'),
                        'note': 'Device-reported progression associated with the matching post-write track status and observed state 0. No transaction ID: audible output and command causality are not independently verified. Response artist/album strings are informational and may be truncated. No automatic retry.',
                    }
                else:
                    first_progress = progress

    def _select(self, selector, suffix, listing, position, expected_title, *,
                expected_id=None, readiness=None, prior_id=None):
        """Compatibility wrapper: resolve from a full listing, then write once."""
        self._begin_operation()
        operation_frames = self.frames_sent
        context_name = suffix or None
        target = self._resolve_full_target(
            listing.context, context_name, position, expected_title, expected_id, None,
            listing, selector, suffix,
        )
        return self._execute_selection(
            target, prior_id=prior_id, readiness=readiness,
            operation_frames=operation_frames,
        )

    def _run_selection(self, *, context, context_name, position, expected_title, expected_id,
                       expected_total, fast, fallback_to_full, readiness_timeout,
                       full_listing, fast_target, cancel=None,
                       reject_current_track=False, allow_cold_start=False):
        self._require_writable()
        self._validate_position(position)
        self._validate_expected(expected_title, expected_id)
        self._validate_fast_options(
            fast, fallback_to_full, expected_id, expected_total,
            allow_cold_start,
        )
        self._begin_operation()
        operation_frames = self.frames_sent
        self.selection_attempted = False
        operation_start = time.monotonic()
        if cancel is not None and cancel():
            raise RuntimeError('Operation cancelled before transmission')
        readiness = self.ensure_ready(readiness_timeout=readiness_timeout)
        if cancel is not None and cancel():
            raise RuntimeError('Operation cancelled before transmission')
        timing = {}
        fallback_used = False
        fallback_reason = None
        prior_id = None
        if fast:
            if cancel is not None and cancel():
                raise RuntimeError('Operation cancelled before transmission')
            prior_id = None
            if allow_cold_start:
                try:
                    prior_id = self._fast_current_identity(timing)
                except ColdStartSelectionError:
                    prior_id = None
            else:
                prior_id = self._fast_current_identity(timing)
            if prior_id is not None and prior_id == expected_id:
                raise ValueError('Fast selection of the currently playing track is not supported')
            try:
                target = fast_target(timing)
            except ProtocolError as exc:
                if not fallback_to_full:
                    raise
                fallback_used = True
                fallback_reason = str(exc)
                context_start = time.monotonic()
                try:
                    listing = self._require_complete(full_listing())
                finally:
                    timing['context_validation_seconds'] = round(
                        time.monotonic() - context_start, 6
                    )
                target = self._resolve_full_target(
                    context, context_name, position, expected_title, expected_id,
                    expected_total, listing, SELECTORS[context], context_name or '',
                )
            if prior_id is not None:
                # Refresh the current identity immediately before the write so
                # a long album/genre context validation cannot leave a stale
                # same-track check or prior-track conflict baseline.  A cold
                # start has no prior identity to refresh; the targeted page
                # and post-write confirmation remain authoritative.
                try:
                    final_prior_id = self._fast_current_identity(timing)
                except ColdStartSelectionError:
                    if not allow_cold_start:
                        raise
                    final_prior_id = None
                if final_prior_id == expected_id:
                    raise ValueError('Fast selection of the currently playing track is not supported')
                prior_id = final_prior_id
        else:
            context_start = time.monotonic()
            try:
                listing = self._require_complete(full_listing())
            finally:
                timing['context_validation_seconds'] = round(
                    time.monotonic() - context_start, 6
                )
            target = self._resolve_full_target(
                context, context_name, position, expected_title, expected_id,
                expected_total, listing, SELECTORS[context], context_name or '',
            )
        if reject_current_track and not fast:
            prior_id = self._fast_current_identity(timing)
            if prior_id == target.track.id:
                raise ValueError('Selection of the currently playing track is not supported')
        if cancel is not None and cancel():
            raise RuntimeError('Operation cancelled before transmission')
        return self._execute_selection(
            target, prior_id=prior_id, readiness=readiness, timing=timing,
            operation_start=operation_start, operation_frames=operation_frames,
            fallback_used=fallback_used, fallback_reason=fallback_reason,
        )

    def play_all(self, position, expected_title, *, expected_id=None, expected_total=None,
                 fast=False, fallback_to_full=False, readiness_timeout=20.0,
                 listing_deadline=180.0, page_delay=0.05, cancel=None,
                 reject_current_track=False, allow_cold_start=False):
        """Select from All Songs using selector ``0001``; full listing by default."""
        def full_listing():
            return self.all_songs(deadline_seconds=listing_deadline,
                                  page_delay=page_delay, cancel=cancel)

        def fast_target(timing):
            page_start = time.monotonic()
            try:
                page = self.all_songs_page(
                    position, expected_id=expected_id, expected_title=expected_title,
                    deadline_seconds=listing_deadline,
                )
            finally:
                timing['page_retrieval_seconds'] = round(time.monotonic() - page_start, 6)
            return self._resolve_page_target(
                BrowseContext.ALL_SONGS, None, position, expected_title, expected_id,
                expected_total, page, SELECTORS[BrowseContext.ALL_SONGS], '',
            )

        return self._run_selection(
            context=BrowseContext.ALL_SONGS, context_name=None, position=position,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, fast=fast, fallback_to_full=fallback_to_full,
            readiness_timeout=readiness_timeout, full_listing=full_listing,
            fast_target=fast_target, cancel=cancel,
            reject_current_track=reject_current_track,
            allow_cold_start=allow_cold_start,
        )

    def play_artist(self, artist, position, expected_title, *, expected_id=None,
                    expected_total=None, fast=False, fallback_to_full=False,
                    readiness_timeout=20.0, listing_deadline=120.0, page_delay=0.05,
                    cancel=None, reject_current_track=False, allow_cold_start=False):
        """Select from an artist context using selector ``0002``; full listing by default."""
        artist = self._context_name(artist, 'Artist')

        def full_listing():
            return self.artist_tracks(artist, deadline_seconds=listing_deadline,
                                      page_delay=page_delay, cancel=cancel)

        def fast_target(timing):
            page_start = time.monotonic()
            try:
                page = self.artist_tracks_page(
                    artist, position, expected_id=expected_id, expected_title=expected_title,
                    deadline_seconds=listing_deadline,
                )
            finally:
                timing['page_retrieval_seconds'] = round(time.monotonic() - page_start, 6)
            return self._resolve_page_target(
                BrowseContext.ARTIST_TRACKS, artist, position, expected_title, expected_id,
                expected_total, page, SELECTORS[BrowseContext.ARTIST_TRACKS], artist,
            )

        return self._run_selection(
            context=BrowseContext.ARTIST_TRACKS, context_name=artist, position=position,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, fast=fast, fallback_to_full=fallback_to_full,
            readiness_timeout=readiness_timeout, full_listing=full_listing,
            fast_target=fast_target, cancel=cancel,
            reject_current_track=reject_current_track,
            allow_cold_start=allow_cold_start,
        )

    def play_album(self, album, position, expected_title, *, expected_id=None,
                   expected_total=None, fast=False, fallback_to_full=False,
                   readiness_timeout=20.0, listing_deadline=120.0, page_delay=0.05,
                   cancel=None, reject_current_track=False, allow_cold_start=False,
                   context_name_verified=False):
        """Select from an album context using selector ``0003``; full listing by default.

        Fast selection normally lists every album on the device first, to
        prove the name is unique. ``context_name_verified`` states that the
        caller's published catalogue already shows the name exactly once, and
        skips only that listing. The album's own page is still read
        from the device and must match the expected position, device ID, title
        and total before anything is sent; a mismatch is refused, not retried.
        """
        if type(context_name_verified) is not bool:
            raise ValueError('context_name_verified must be a boolean')
        if context_name_verified and (not fast or expected_id is None
                                      or expected_total is None):
            raise ValueError(
                'context_name_verified requires fast selection with an '
                'expected device track ID and total'
            )
        album = self._context_name(album, 'Album')

        def full_listing():
            self._require_unique_context(
                self._albums_for_selection(listing_deadline, page_delay, cancel),
                album, 'Album',
            )
            return self.album_tracks(album, deadline_seconds=listing_deadline,
                                     page_delay=page_delay, cancel=cancel)

        def fast_target(timing):
            if not context_name_verified:
                context_start = time.monotonic()
                try:
                    self._require_unique_context(
                        self._albums_for_selection(listing_deadline, page_delay, None),
                        album, 'Album',
                    )
                finally:
                    timing['context_validation_seconds'] = round(
                        time.monotonic() - context_start, 6
                    )
            page_start = time.monotonic()
            try:
                page = self.album_tracks_page(
                    album, position, expected_id=expected_id, expected_title=expected_title,
                    deadline_seconds=listing_deadline,
                )
            finally:
                timing['page_retrieval_seconds'] = round(time.monotonic() - page_start, 6)
            return self._resolve_page_target(
                BrowseContext.ALBUM_TRACKS, album, position, expected_title, expected_id,
                expected_total, page, SELECTORS[BrowseContext.ALBUM_TRACKS], album,
            )

        return self._run_selection(
            context=BrowseContext.ALBUM_TRACKS, context_name=album, position=position,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, fast=fast, fallback_to_full=fallback_to_full,
            readiness_timeout=readiness_timeout, full_listing=full_listing,
            fast_target=fast_target, cancel=cancel,
            reject_current_track=reject_current_track,
            allow_cold_start=allow_cold_start,
        )

    def play_genre(self, genre, position, expected_title, *, expected_id=None,
                   expected_total=None, fast=False, fallback_to_full=False,
                   readiness_timeout=20.0, listing_deadline=120.0, page_delay=0.05,
                   cancel=None, reject_current_track=False, allow_cold_start=False):
        """Select from a genre context using selector ``000a``; full listing by default."""
        genre = self._context_name(genre, 'Genre')

        def full_listing():
            self._require_unique_context(
                self.genres(deadline_seconds=listing_deadline, page_delay=page_delay,
                           cancel=cancel),
                genre, 'Genre',
            )
            return self.genre_tracks(genre, deadline_seconds=listing_deadline,
                                     page_delay=page_delay, cancel=cancel)

        def fast_target(timing):
            context_start = time.monotonic()
            try:
                self._require_unique_context(
                    self.genres(deadline_seconds=listing_deadline, page_delay=page_delay),
                    genre, 'Genre',
                )
            finally:
                timing['context_validation_seconds'] = round(
                    time.monotonic() - context_start, 6
                )
            page_start = time.monotonic()
            try:
                page = self.genre_tracks_page(
                    genre, position, expected_id=expected_id, expected_title=expected_title,
                    deadline_seconds=listing_deadline,
                )
            finally:
                timing['page_retrieval_seconds'] = round(time.monotonic() - page_start, 6)
            return self._resolve_page_target(
                BrowseContext.GENRE_TRACKS, genre, position, expected_title, expected_id,
                expected_total, page, SELECTORS[BrowseContext.GENRE_TRACKS], genre,
            )

        return self._run_selection(
            context=BrowseContext.GENRE_TRACKS, context_name=genre, position=position,
            expected_title=expected_title, expected_id=expected_id,
            expected_total=expected_total, fast=fast, fallback_to_full=fallback_to_full,
            readiness_timeout=readiness_timeout, full_listing=full_listing,
            fast_target=fast_target, cancel=cancel,
            reject_current_track=reject_current_track,
            allow_cold_start=allow_cold_start,
        )

    def play(self, artist, position, expected_title, *, readiness_timeout=20.0,
             listing_deadline=120.0, page_delay=0.05, expected_id=None,
             expected_total=None, fast=False, fallback_to_full=False,
             cancel=None):
        """Compatibility wrapper for the captured artist-context selection."""
        return self.play_artist(
            artist, position, expected_title, expected_id=expected_id,
            expected_total=expected_total, fast=fast, fallback_to_full=fallback_to_full,
            readiness_timeout=readiness_timeout, listing_deadline=listing_deadline,
            page_delay=page_delay, cancel=cancel,
        )
