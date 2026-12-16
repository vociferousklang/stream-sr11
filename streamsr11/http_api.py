"""Minimal loopback-only HTTP/JSON and SSE adapter for StreamSR11Service.

The adapter contains no device protocol logic. It maps typed service methods to
versioned JSON endpoints and uses the service's bounded event subscriptions for
server-sent events. Standard library only; no network listener is created until
``LocalHTTPAPI.start()`` is called.
"""
from collections import deque
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
import hmac
import ipaddress
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import select
import socket
import sys
import threading
import time
from typing import Any, Mapping, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse, urlsplit
import uuid

from .cached_library import (
    CachedLibraryError,
    CachedLibraryNotFound,
    CachedLibraryStaleError,
    CachedLibraryUnavailable,
)
from .library import BrowseContext
from .album_info import AlbumInfoError
from .enrichment import (
    ArtworkEnrichmentService,
    EnrichmentError,
    EnrichmentJobManager,
    EnrichmentUnavailable,
)
from .discovery import FinderBusy
from .dlna import PAGE as DLNA_PAGE, DlnaBusy, DlnaError, DlnaNotFound
from .library_scan import ScanBusy
from .library_store import LibraryNotFoundError
from .queue import (
    PlaybackQueue,
    QueueError,
    QueueStaleError,
    QueueUncertain,
    QueueUnavailable,
)
from .metadata import (
    ArtworkUnavailable,
    DownloadRejected,
    MetadataError,
    ProviderResponseError,
    ProviderThrottled,
    ProviderUnavailable,
)
from .playlists import PlaylistError, PlaylistNotFound
from .user_library import DlnaFavourite, UserLibraryError
from .service import (
    CommandResult,
    DuplicateRequestError,
    EventTimeout,
    LibraryKind,
    LibraryRequest,
    SelectionRequest,
    ServiceBusy,
    ServiceCancelled,
    ServiceError,
    ServiceJournalBusy,
    ServiceNotRunning,
    ServiceOwnershipError,
    ServiceReconciliationRefused,
    ServiceUncertaintyBlocked,
    ServiceUnavailable,
    SubscriptionClosed,
    StreamSR11Service,
)


class APIError(Exception):
    """HTTP-mappable API error without internal details."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message


def _valid_origin(origin):
    """Accept a single ASCII HTTP(S) origin, without credentials or URL suffixes."""
    if not isinstance(origin, str) or not origin.startswith(("http://", "https://")):
        return False
    if any(not "!" <= ch <= "~" or ch in "\\*?#@," for ch in origin):
        return False
    try:
        parts = urlsplit(origin)
        # Accessing port validates its format and range.
        return bool(parts.hostname and not parts.path and not parts.netloc.endswith(":")
                    and parts.port != 0)
    except ValueError:
        return False


@dataclass(frozen=True)
class HTTPAPIConfig:
    host: str = "127.0.0.1"
    port: int = 0
    token: Optional[str] = None
    allowed_origins: Tuple[str, ...] = ()
    max_request_bytes: int = 1_048_576
    max_connections: int = 64
    event_buffer: int = 256
    request_timeout: float = 10.0
    heartbeat_seconds: float = 15.0
    sse_write_timeout: float = 5.0
    shutdown_service: bool = True

    def __post_init__(self):
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError as exc:
            raise ValueError("host must be an explicit loopback IPv4/IPv6 address") from exc
        if not address.is_loopback:
            raise ValueError("HTTP API must bind to a loopback address")
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if self.token is not None and (
                not isinstance(self.token, str) or not self.token):
            raise ValueError("token must be a nonempty string when supplied")
        if type(self.allowed_origins) is not tuple:
            raise ValueError("allowed_origins must be a tuple")
        for origin in self.allowed_origins:
            if not _valid_origin(origin):
                raise ValueError("allowed_origins must contain exact http(s) origins")
        if not 1024 <= self.max_request_bytes <= 10_485_760:
            raise ValueError("max_request_bytes must be between 1 KiB and 10 MiB")
        if type(self.max_connections) is not int or not 1 <= self.max_connections <= 1024:
            raise ValueError("max_connections must be between 1 and 1024")
        if type(self.event_buffer) is not int or not 1 <= self.event_buffer <= 10000:
            raise ValueError("event_buffer must be between 1 and 10000")
        if not 0.1 <= self.request_timeout <= 300:
            raise ValueError("request_timeout must be between 0.1 and 300 seconds")
        if not 1 <= self.heartbeat_seconds <= 300:
            raise ValueError("heartbeat_seconds must be between 1 and 300")
        if not 0 < self.sse_write_timeout <= 60:
            raise ValueError("sse_write_timeout must be between 0 and 60 seconds")


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        # Public models do not expose paths; refuse accidental leakage.
        return value.name
    return value


class _ThreadingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(self, address, handler, api):
        self.api = api
        self.permits = threading.BoundedSemaphore(api.config.max_connections)
        self._handler_lock = threading.Lock()
        self._handler_threads = set()
        self._active_requests = {}
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        # Bound handler threads before spawning, not after the request headers
        # have been parsed, so idle or slow clients cannot exhaust the pool.
        if not self.permits.acquire(blocking=False):
            body = b'{"error":"busy","message":"connection limit"}'
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        with self._handler_lock:
            self._active_requests[id(request)] = request
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release_permit(request)
            raise

    def process_request_thread(self, request, client_address):
        with self._handler_lock:
            self._handler_threads.add(threading.current_thread())
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._handler_lock:
                self._handler_threads.discard(threading.current_thread())

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            self._release_permit(request)

    def _release_permit(self, request):
        with self._handler_lock:
            if self._active_requests.pop(id(request), None) is None:
                return
        self.permits.release()

    def close_active_connections(self):
        with self._handler_lock:
            sockets = list(self._active_requests.values())
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def join_threads(self, timeout):
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._handler_lock:
                threads = [t for t in self._handler_threads
                           if t is not threading.current_thread()]
            if not threads:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            for thread in threads:
                thread.join(min(remaining, 0.1))


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "StreamSR11HTTP/0.6"
    sys_version = ""

    def log_message(self, fmt, *args):
        # Do not log tokens, paths or request bodies.
        return

    # --- dispatch ------------------------------------------------------

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def _handle(self, method):
        try:
            self.connection.settimeout(self.server.api.config.request_timeout)
        except OSError:
            return
        try:
            self._dispatch(method)
        except APIError as exc:
            if getattr(self, "_body", None) is None and self._body_pending():
                self.close_connection = True
            try:
                self._send_json(exc.status, {
                    "error": exc.code, "message": exc.message,
                })
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        except socket.timeout:
            self.close_connection = True
            try:
                self._send_json(408, {
                    "error": "request_timeout",
                    "message": "request was not completed in time",
                })
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            if getattr(self, "_body", None) is None and self._body_pending():
                self.close_connection = True
            try:
                self._send_json(500, {
                    "error": "internal_error", "message": "request failed",
                })
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _dispatch(self, method):
        api = self.server.api
        self._body = None
        parsed = urlparse(self.path)
        path = parsed.path
        if method == "OPTIONS":
            if self._body_pending():
                self._consume_body()
            self._check_host_and_origin(require_auth=False)
            self._send_cors_preflight()
            return
        self._check_security(require_auth=True)
        if method == "POST" or self._body_pending():
            self._consume_body()
        if method == "GET":
            self._route_get(path)
        elif method == "POST":
            self._route_post(path)
        elif method == "DELETE":
            self._route_delete(path)
        else:
            raise APIError(405, "method_not_allowed", "unsupported method")

    # --- security ------------------------------------------------------

    def _check_host_and_origin(self, *, require_auth: bool):
        api = self.server.api
        host = self.headers.get("Host")
        if host not in api.allowed_hosts:
            raise APIError(403, "invalid_host", "Host header is not an allowed local host")
        if "Origin" in self.headers and self._origin_allowed() is None:
            raise APIError(403, "invalid_origin", "Origin is not allowed")
        if require_auth:
            expected = f"Bearer {api.token}"
            supplied = self.headers.get("Authorization", "")
            if not hmac.compare_digest(supplied, expected):
                raise APIError(401, "unauthorized", "valid bearer token required")

    def _check_security(self, *, require_auth):
        self._check_host_and_origin(require_auth=require_auth)

    def _origin_allowed(self) -> Optional[str]:
        origins = self.headers.get_all("Origin", [])
        if len(origins) != 1:
            return None
        # Send only a server-owned value, never the incoming header.
        for allowed in self.server.api.allowed_origins:
            if allowed == origins[0] and _valid_origin(allowed):
                return allowed
        return None

    def _send_cors_preflight(self):
        origin = self._origin_allowed()
        if origin is None:
            raise APIError(403, "invalid_origin", "Origin is required for preflight")
        self.send_response(204)
        self._security_headers()
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # --- body / responses ---------------------------------------------

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: Any):
        body = json.dumps(_jsonable(payload), separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        if self.close_connection:
            self.send_header("Connection", "close")
        origin = self._origin_allowed()
        if origin is not None:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _send_bytes(self, status: int, data: bytes, content_type: str,
                    *, etag: Optional[str] = None):
        if etag is not None and self.headers.get("If-None-Match") == f'"{etag}"':
            self.send_response(304)
            self.send_header("ETag", f'"{etag}"')
            self.send_header("Cache-Control", "private, max-age=3600")
            self._security_headers()
            self.end_headers()
            return
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "private, max-age=3600")
        if etag is not None:
            self.send_header("ETag", f'"{etag}"')
        if self.close_connection:
            self.send_header("Connection", "close")
        origin = self._origin_allowed()
        if origin is not None:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _body_pending(self) -> bool:
        if getattr(self, "_body", None) is not None:
            return False
        if self.headers.get("Transfer-Encoding"):
            return True
        try:
            return int(self.headers.get("Content-Length") or 0) > 0
        except (TypeError, ValueError):
            return True

    def _consume_body(self) -> bytes:
        """Read exactly one request body, once, with bounded size.

        Every route consumes the body even when it does not need it, so a
        keep-alive connection cannot turn the next request into ``{}POST``.
        """
        if getattr(self, "_body", None) is not None:
            return self._body
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise APIError(
                400, "invalid_body", "chunked requests are not supported",
            )
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._body = b""
            return self._body
        try:
            length = int(length_header)
        except (TypeError, ValueError) as exc:
            self.close_connection = True
            raise APIError(400, "invalid_body", "invalid Content-Length") from exc
        if length < 0:
            self.close_connection = True
            raise APIError(400, "invalid_body", "invalid Content-Length")
        if length > self.server.api.config.max_request_bytes:
            self.close_connection = True
            raise APIError(413, "request_too_large", "request body exceeds limit")
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            self.close_connection = True
            raise APIError(400, "invalid_body", "incomplete request body")
        self._body = body
        return body

    def _read_json(self) -> dict:
        body = self._consume_body()
        if not body:
            return {}
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            raise APIError(415, "unsupported_media_type", "application/json required")
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise APIError(400, "invalid_json", "request body is not valid JSON") from exc
        if not isinstance(value, dict):
            raise APIError(422, "invalid_body", "JSON object required")
        return value

    # --- routes --------------------------------------------------------

    def _route_get(self, path):
        if path == "/v1/queue":
            self._route_queue_get(path)
            return
        if path == "/v1/local/health" or path.startswith("/v1/local/"):
            self._route_local_get(path)
            return
        service = self.server.api.service
        if service is None:
            raise APIError(
                503, "service_not_running", "live service is not running",
            )
        if path == "/v1/health":
            self._send_json(200, {"status": "ok", "service": service.status()})
        elif path == "/v1/status":
            self._send_json(200, service.status())
        elif path == "/v1/capabilities":
            self._send_json(200, service.capabilities())
        elif path == "/v1/now-playing":
            self._send_json(200, service.now_playing())
        elif path == "/v1/uncertainty":
            self._send_json(200, service.uncertainty())
        elif path == "/v1/commands/last":
            result = service.last_command
            if result is None:
                raise APIError(404, "no_command", "no command outcome is available")
            self._send_json(200, result)
        elif path.startswith("/v1/commands/"):
            request_id = unquote(path[len("/v1/commands/"):])
            if not request_id or "/" in request_id or len(request_id) > 256:
                raise APIError(404, "not_found", "unknown command outcome")
            try:
                outcome = service.command_outcome(request_id)
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            if outcome is None:
                raise APIError(
                    404, "no_command",
                    "no durable outcome exists for this request",
                )
            self._send_json(200, outcome)
        elif path == "/v1/events":
            self._sse()
        else:
            raise APIError(404, "not_found", "unknown endpoint")

    def _route_local_get(self, path):
        if path.startswith("/v1/local/user/"):
            self._route_user_get(path)
            return
        if path == "/v1/local/scan":
            self._send_json(200, self._scanner().status())
            return
        if path in ("/v1/local/dlna/player", "/v1/local/dlna/player/queue"):
            self._route_dlna_player_get(path)
            return
        if path.startswith("/v1/local/dlna/"):
            self._route_dlna_get(path)
            return
        library = self.server.api.cached_library
        if library is None:
            raise APIError(
                503, "cache_unavailable", "cached library is not configured",
            )
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query, keep_blank_values=True)
        segments = [unquote(part) for part in path.strip("/").split("/")]
        try:
            if path == "/v1/local/health":
                self._send_json(200, library.health())
                return
            if path == "/v1/local/stats":
                self._send_json(200, library.stats())
                return
            if len(segments) < 3 or segments[0] != "v1" or segments[1] != "local":
                raise APIError(404, "not_found", "unknown endpoint")
            kind = segments[2]
            if kind == "album-info":
                if len(segments) != 4:
                    raise APIError(404, "not_found", "unknown endpoint")
                album_id = _path_int(segments[3], "album_id")
                try:
                    self._send_json(200, self._album_info().saved(album_id))
                except EnrichmentUnavailable as exc:
                    raise APIError(404, "not_found", str(exc)) from exc
                except AlbumInfoError as exc:
                    raise APIError(
                        503, "album_info_unavailable", str(exc),
                    ) from exc
                return
            if kind == "enrichment":
                enrichment = self.server.api.enrichment
                jobs = self.server.api.enrichment_jobs
                if enrichment is None:
                    raise APIError(
                        503, "enrichment_unavailable",
                        "online artwork enrichment is not configured",
                    )
                if len(segments) == 4 and segments[3] == "coverage":
                    self._send_json(200, enrichment.coverage())
                    return
                if len(segments) == 4 and segments[3] == "missing":
                    self._send_json(200, {
                        "items": enrichment.missing_artwork_albums(
                            limit=_query_int(params, "limit", 100, 1, 1000),
                        ),
                    })
                    return
                if len(segments) == 4 and segments[3] == "jobs":
                    if jobs is None:
                        raise APIError(
                            503, "enrichment_unavailable",
                            "background enrichment is not configured",
                        )
                    self._send_json(200, {"items": jobs.list()})
                    return
                if len(segments) == 5 and segments[3] == "albums":
                    album_id = _path_int(segments[4], "album_id")
                    try:
                        info = enrichment.album_lookup_info(album_id)
                    except EnrichmentUnavailable as exc:
                        raise APIError(
                            404, "not_found", str(exc),
                        ) from exc
                    self._send_json(200, info)
                    return
                if (
                    len(segments) == 5 and segments[3] == "jobs"
                    and jobs is not None
                ):
                    job = jobs.get(segments[4])
                    if job is None:
                        raise APIError(404, "not_found", "unknown enrichment job")
                    self._send_json(200, job)
                    return
                raise APIError(404, "not_found", "unknown endpoint")
            if kind == "albums":
                if len(segments) == 3:
                    self._send_json(200, library.albums(
                        limit=_query_int(params, "limit", 100, 1, 1000),
                        offset=_query_int(params, "offset", 0, 0, 10_000_000),
                        sort=_query_text(params, "sort", "name"),
                        search=_query_text(params, "q", None),
                    ))
                elif len(segments) == 4:
                    self._send_json(200, library.album(
                        _path_int(segments[3], "album_id"),
                    ))
                else:
                    raise APIError(404, "not_found", "unknown endpoint")
            elif kind == "artists":
                if len(segments) == 3:
                    self._send_json(200, library.artists(
                        limit=_query_int(params, "limit", 100, 1, 1000),
                        offset=_query_int(params, "offset", 0, 0, 10_000_000),
                        sort=_query_text(params, "sort", "name"),
                        search=_query_text(params, "q", None),
                    ))
                elif len(segments) == 4:
                    self._send_json(200, library.artist(
                        _path_int(segments[3], "artist_id"),
                    ))
                else:
                    raise APIError(404, "not_found", "unknown endpoint")
            elif kind == "genres":
                if len(segments) == 3:
                    self._send_json(200, library.genres(
                        limit=_query_int(params, "limit", 100, 1, 1000),
                        offset=_query_int(params, "offset", 0, 0, 10_000_000),
                        sort=_query_text(params, "sort", "name"),
                        search=_query_text(params, "q", None),
                    ))
                elif len(segments) == 4:
                    self._send_json(200, library.genre(
                        _path_int(segments[3], "genre_id"),
                    ))
                else:
                    raise APIError(404, "not_found", "unknown endpoint")
            elif kind == "tracks":
                if len(segments) == 5 and segments[3] == "by-device":
                    self._send_json(200, library.track_by_device_id(
                        _path_int(segments[4], "device_track_id"),
                    ))
                elif len(segments) == 3:
                    self._send_json(200, library.tracks(
                        limit=_query_int(params, "limit", 200, 1, 1000),
                        offset=_query_int(params, "offset", 0, 0, 10_000_000),
                        sort=_query_text(params, "sort", "title"),
                        search=_query_text(params, "q", None),
                        album_id=_query_int_optional(params, "album_id"),
                        artist_id=_query_int_optional(params, "artist_id"),
                        genre_id=_query_int_optional(params, "genre_id"),
                    ))
                else:
                    raise APIError(404, "not_found", "unknown endpoint")
            elif kind == "selection-preview":
                if len(segments) != 4:
                    raise APIError(404, "not_found", "unknown endpoint")
                self._send_json(200, library.selection_preview(
                    _path_int(segments[3], "device_track_id"),
                ))
            elif kind == "search":
                if len(segments) != 3:
                    raise APIError(404, "not_found", "unknown endpoint")
                query = _query_text(params, "q", None)
                if query is None or not query.strip():
                    raise APIError(
                        422, "invalid_request", "q must be nonempty",
                    )
                self._send_json(200, library.search(
                    query,
                    limit=_query_int(params, "limit", 20, 1, 500),
                    offset=_query_int(params, "offset", 0, 0, 10_000_000),
                    scope=_query_text(params, "scope", "all"),
                ))
            elif kind == "artwork":
                if len(segments) != 4:
                    raise APIError(404, "not_found", "unknown endpoint")
                size = _query_text(params, "size", "thumb")
                if size not in (None, "thumb"):
                    raise APIError(
                        422, "invalid_request", "only cached thumbnails are available",
                    )
                data, media_type, sha256 = library.artwork_thumbnail(
                    _path_int(segments[3], "album_id"),
                )
                self._send_bytes(200, data, media_type, etag=sha256)
            else:
                raise APIError(404, "not_found", "unknown endpoint")
        except APIError:
            raise
        except CachedLibraryUnavailable as exc:
            raise APIError(503, "cache_unavailable", str(exc)) from exc
        except CachedLibraryStaleError as exc:
            raise APIError(409, "stale_catalogue", str(exc)) from exc
        except (CachedLibraryNotFound, LibraryNotFoundError) as exc:
            raise APIError(404, "not_found", str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise APIError(422, "invalid_request", str(exc)) from exc
        except CachedLibraryError as exc:
            raise APIError(500, "cache_error", "cached library operation failed") from exc

    def _route_post(self, path):
        if path.startswith("/v1/queue"):
            self._route_queue_post(path)
            return
        if path.startswith("/v1/local/user/"):
            self._route_user_post(path)
            return
        if path == "/v1/local/find":
            self._route_find_post()
            return
        if path == "/v1/local/dlna/search":
            self._read_json()
            self._send_dlna(self.server.api.dlna, lambda dlna: dlna.search())
            return
        if path.startswith("/v1/local/dlna/player/"):
            self._route_dlna_player_post(path.rpartition("/")[2])
            return
        if path in ("/v1/local/scan", "/v1/local/scan/cancel",
                    "/v1/local/scan/address"):
            self._route_scan_post(path)
            return
        if path.startswith("/v1/local/"):
            self._route_local_post(path)
            return
        service = self.server.api.service
        if service is None:
            raise APIError(
                503, "service_not_running", "live service is not running",
            )
        if path == "/v1/service/start":
            self._read_json()
            try:
                service.start()
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, service.status())
        elif path == "/v1/service/ready":
            body = self._read_json()
            timeout = body.get("readiness_timeout", 8.0)
            if type(timeout) not in (int, float) or not 0 < timeout <= 60:
                raise APIError(
                    422, "invalid_body",
                    "readiness_timeout must be between 0 and 60 seconds",
                )
            try:
                result = service.warm_storage(
                    readiness_timeout=float(timeout),
                )
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, result)
        elif path == "/v1/service/shutdown":
            self._read_json()
            try:
                service.shutdown()
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, service.status())
        elif path == "/v1/uncertainty/reconcile":
            # Explicit operator recovery: local journal only, no device write.
            body = self._read_json()
            intent_id = _required_string(body, "intent_id")
            decision = _required_string(body, "decision")
            note = _required_string(body, "note")
            reconcile = getattr(service, "reconcile_uncertainty", None)
            if not callable(reconcile):
                raise APIError(
                    501, "not_supported",
                    "this service does not support explicit reconciliation",
                )
            try:
                result = reconcile(intent_id, decision, note=note)
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, {
                "reconciliation": result,
                "uncertainty": service.uncertainty(),
                "status": service.status(),
            })
        elif path == "/v1/uncertainty/recover-commit":
            # Finish an interrupted durable commit: local journal only.
            body = self._read_json()
            intent_id = _required_string(body, "intent_id")
            recover = getattr(service, "recover_pending_commit", None)
            if not callable(recover):
                raise APIError(
                    501, "not_supported",
                    "this service does not support commit recovery",
                )
            try:
                result = recover(intent_id)
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, {
                "recovery": result,
                "uncertainty": service.uncertainty(),
                "status": service.status(),
            })
        elif path in (
            "/v1/commands/play", "/v1/commands/pause",
            "/v1/commands/next", "/v1/commands/previous",
        ):
            body = self._read_json()
            request_id = _optional_string(body, "request_id")
            operation = path.rsplit("/", 1)[-1]
            try:
                result = getattr(service, _COMMAND_METHODS[operation])(
                    request_id=request_id,
                )
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, result)
        elif path == "/v1/commands/seek":
            body = self._read_json()
            position_ms = body.get("position_ms")
            if type(position_ms) is not int or not 0 <= position_ms <= 0xffffffff:
                raise APIError(422, "invalid_body", "position_ms must be an unsigned 32-bit integer")
            request_id = _optional_string(body, "request_id")
            require_progress = _optional_bool(body, "require_pre_seek_progress", False)
            margin = body.get("pre_seek_margin_ms", 10000)
            if type(margin) is not int or margin < 0:
                raise APIError(422, "invalid_body", "pre_seek_margin_ms must be a non-negative integer")
            expected_track_id = body.get("expected_track_id")
            if expected_track_id is not None and (
                    type(expected_track_id) is not int or expected_track_id < 0):
                raise APIError(422, "invalid_body", "expected_track_id must be a non-negative integer")
            try:
                result = service.seek(
                    position_ms, request_id=request_id,
                    require_pre_seek_progress=require_progress,
                    pre_seek_margin_ms=margin,
                    expected_track_id=expected_track_id,
                )
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, result)
        elif path == "/v1/commands/select":
            body = self._read_json()
            expected_generation = body.get("expected_generation_id")
            if expected_generation is not None:
                if (type(expected_generation) is not int
                        or expected_generation < 1):
                    raise APIError(
                        422, "invalid_body",
                        "expected_generation_id must be a positive integer",
                    )
                library = self.server.api.cached_library
                if library is None:
                    raise APIError(
                        503, "cache_unavailable",
                        "cached library is not configured",
                    )
                try:
                    current = library.current_generation_id()
                except CachedLibraryUnavailable as exc:
                    raise APIError(
                        503, "cache_unavailable", str(exc),
                    ) from exc
                except CachedLibraryStaleError as exc:
                    raise APIError(
                        409, "stale_catalogue", str(exc),
                    ) from exc
                if current != expected_generation:
                    raise APIError(
                        409, "stale_catalogue",
                        "the catalogue changed; refresh the library and "
                        "reselect the track",
                    )
            try:
                request = _selection_request(body)
                result = service.select_track(request)
            except APIError:
                raise
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, result)
        elif path == "/v1/app/select":
            body = self._read_json()
            library = self.server.api.cached_library
            if library is None:
                raise APIError(
                    503, "cache_unavailable",
                    "cached library is not configured",
                )
            expected_generation = body.get("expected_generation_id")
            expected_profile = body.get("expected_profile_key")
            expected_device_id = body.get("expected_device_track_id")
            expected_title = body.get("expected_title")
            expected_total = body.get("expected_total")
            request_id = body.get("request_id")
            if (type(expected_generation) is not int
                    or expected_generation < 1):
                raise APIError(
                    422, "invalid_body",
                    "expected_generation_id must be a positive integer",
                )
            if (not isinstance(expected_profile, str)
                    or not expected_profile):
                raise APIError(
                    422, "invalid_body",
                    "expected_profile_key must be a nonempty string",
                )
            if (type(expected_device_id) is not int
                    or expected_device_id < 1):
                raise APIError(
                    422, "invalid_body",
                    "expected_device_track_id must be a positive integer",
                )
            if not isinstance(expected_title, str) or not expected_title:
                raise APIError(
                    422, "invalid_body",
                    "expected_title must be a nonempty string",
                )
            if expected_total is not None and (
                    type(expected_total) is not int or expected_total < 1):
                raise APIError(
                    422, "invalid_body",
                    "expected_total must be a positive integer",
                )
            if (not isinstance(request_id, str) or not request_id
                    or len(request_id) > 128):
                raise APIError(
                    422, "invalid_body",
                    "request_id must be a short nonempty string",
                )
            readiness = body.get("readiness_timeout", 20.0)
            if (not isinstance(readiness, (int, float))
                    or not 0 < readiness <= 60):
                raise APIError(
                    422, "invalid_body",
                    "invalid readiness_timeout",
                )
            try:
                preview = library.selection_preview(expected_device_id)
            except CachedLibraryUnavailable as exc:
                raise APIError(503, "cache_unavailable", str(exc)) from exc
            except CachedLibraryStaleError as exc:
                raise APIError(409, "stale_catalogue", str(exc)) from exc
            except (CachedLibraryNotFound, LibraryNotFoundError) as exc:
                raise APIError(
                    409, "stale_selection",
                    "the displayed track is no longer in the current catalogue",
                ) from exc
            except (ValueError, TypeError) as exc:
                raise APIError(422, "invalid_request", str(exc)) from exc
            if preview["generation_id"] != expected_generation:
                raise APIError(
                    409, "stale_catalogue",
                    "the catalogue changed; refresh the library and reselect",
                )
            if preview["device_profile_key"] != expected_profile:
                raise APIError(
                    409, "stale_selection",
                    "the displayed track belongs to a different catalogue profile",
                )
            if preview["title"] != expected_title:
                raise APIError(
                    409, "stale_selection",
                    "the device track ID now refers to a different track; "
                    "refresh and reselect",
                )
            if (expected_total is not None
                    and preview["all_songs_total"] != expected_total):
                raise APIError(
                    409, "stale_selection",
                    "the All Songs total changed; refresh and reselect",
                )
            # Cold start: the device may have no fresh LOCAL current track.
            # Fast selection needs that identity; the established full-context
            # selection path does not. Use fast only when a LOCAL current
            # track is actually available.
            current = service.now_playing()
            has_local_current = (
                current.connected
                and current.track_id is not None
                and current.work_mode == "LOCAL"
                and current.track_freshness == "fresh"
            )
            try:
                request = SelectionRequest(
                    context=BrowseContext.ALL_SONGS,
                    position=preview["all_songs_position"],
                    expected_title=preview["title"],
                    expected_id=preview["device_track_id"],
                    expected_total=preview["all_songs_total"],
                    fast=True,
                    fallback_to_full=False,
                    reject_current_track=has_local_current,
                    readiness_timeout=float(readiness),
                    listing_deadline=(
                        120.0 if has_local_current else 30.0
                    ),
                    allow_cold_start=not has_local_current,
                    request_id=request_id,
                )
                result = service.select_track(request)
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            self._send_json(200, result)
        elif path == "/v1/library/query":
            body = self._read_json()
            try:
                request = _library_request(body)
            except APIError:
                raise
            operation_id = body.get("operation_id")
            if operation_id is None:
                operation_id = uuid.uuid4().hex
            elif not isinstance(operation_id, str) or not operation_id or len(operation_id) > 128:
                raise APIError(422, "invalid_body", "operation_id must be a short nonempty string")
            cancel = threading.Event()
            if not self.server.api._register_operation(operation_id, cancel):
                raise APIError(409, "operation_exists", "operation_id is already active")
            try:
                result = service.library(request, cancel=cancel)
            except Exception as exc:
                raise _translate_service_error(exc) from exc
            finally:
                self.server.api._unregister_operation(operation_id)
            payload = _jsonable(result)
            payload["operation_id"] = operation_id
            self._send_json(200, payload)
        else:
            raise APIError(404, "not_found", "unknown endpoint")

    def _route_user_get(self, path):
        if path == "/v1/local/user/playlists" or path.startswith(
                "/v1/local/user/playlists/"):
            self._route_playlists_get(path)
            return
        params = parse_qs(urlparse(self.path).query, keep_blank_values=True)

        def respond(user):
            if path == "/v1/local/user/favourites":
                return user.favourites()
            if path == "/v1/local/user/history":
                return user.history(
                    limit=_query_int(params, "limit", 100, 1, 1000),
                )
            raise APIError(404, "not_found", "unknown endpoint")

        self._send_user(respond)

    def _route_user_post(self, path):
        if path == "/v1/local/user/playlists" or path.startswith(
                "/v1/local/user/playlists/"):
            self._route_playlists_post(path)
            return
        body = self._read_json()

        def respond(user):
            if path == "/v1/local/user/favourites":
                favourite = body.get("favourite")
                if type(favourite) is not bool:
                    raise APIError(
                        422, "invalid_body", "favourite must be a boolean",
                    )
                return user.set_favourite(
                    _required_string(body, "kind"),
                    _required_int(body, "id"), favourite,
                )
            if path == "/v1/local/user/favourites/dlna":
                favourite = body.get("favourite")
                if type(favourite) is not bool:
                    raise APIError(
                        422, "invalid_body", "favourite must be a boolean",
                    )
                return user.set_dlna_favourite(
                    _dlna_favourite(body), favourite,
                )
            if path == "/v1/local/user/history/clear":
                return user.clear_history()
            raise APIError(404, "not_found", "unknown endpoint")

        self._send_user(respond)

    def _route_playlists_get(self, path):
        parts = path.split("/")[5:]  # after /v1/local/user/playlists

        def respond(playlists):
            if not parts:
                return playlists.summaries()
            if len(parts) == 1:
                return playlists.detail(_path_int(parts[0], "playlist id"))
            raise APIError(404, "not_found", "unknown endpoint")

        self._send_playlists(respond)

    def _route_playlists_post(self, path):
        parts = path.split("/")[5:]
        body = self._read_json()

        def songs():
            track_ids = body.get("track_ids", [])
            if (not isinstance(track_ids, list) or len(track_ids) > 5000
                    or any(type(value) is not int for value in track_ids)):
                raise APIError(
                    422, "invalid_body", "track_ids must be a list of integers",
                )
            return track_ids, _optional_int(body, "album_id")

        def respond(playlists):
            if not parts:
                track_ids, album_id = songs()
                return playlists.create(
                    _required_string(body, "name"), track_ids, album_id,
                )
            if len(parts) != 2:
                raise APIError(404, "not_found", "unknown endpoint")
            playlist_id = _path_int(parts[0], "playlist id")
            action = parts[1]
            if action == "rename":
                return playlists.rename(
                    playlist_id, _required_string(body, "name"),
                )
            if action == "delete":
                return playlists.delete(playlist_id)
            if action == "add":
                track_ids, album_id = songs()
                return playlists.add(playlist_id, track_ids, album_id)
            if action == "remove":
                return playlists.remove(
                    playlist_id, _required_int(body, "entry"),
                )
            if action == "move":
                index = _required_int(body, "index")
                if index < 0:
                    raise APIError(422, "invalid_body", "index is invalid")
                return playlists.move(
                    playlist_id, _required_int(body, "entry"), index,
                )
            raise APIError(404, "not_found", "unknown endpoint")

        self._send_playlists(respond)

    def _send_playlists(self, respond):
        """Saved playlists: a local file only, never the device."""
        playlists = self.server.api.playlists
        if playlists is None:
            raise APIError(
                503, "playlists_unavailable", "playlists are unavailable",
            )
        try:
            self._send_json(200, respond(playlists))
        except APIError:
            raise
        except PlaylistNotFound as exc:
            raise APIError(404, "not_found", str(exc)) from exc
        except PlaylistError as exc:
            raise APIError(503, "playlists_unavailable", str(exc)) from exc
        except CachedLibraryUnavailable as exc:
            raise APIError(503, "cache_unavailable", str(exc)) from exc
        except CachedLibraryStaleError as exc:
            raise APIError(409, "stale_catalogue", str(exc)) from exc
        except (CachedLibraryNotFound, LibraryNotFoundError) as exc:
            raise APIError(404, "not_found", str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise APIError(422, "invalid_request", str(exc)) from exc

    def _send_user(self, respond):
        """Favourites and history: local file only, never the device."""
        user = self.server.api.user_library
        if user is None:
            raise APIError(
                503, "user_library_unavailable",
                "favourites and play history are unavailable",
            )
        try:
            self._send_json(200, respond(user))
        except APIError:
            raise
        except UserLibraryError as exc:
            raise APIError(503, "user_library_unavailable", str(exc)) from exc
        except CachedLibraryUnavailable as exc:
            raise APIError(503, "cache_unavailable", str(exc)) from exc
        except CachedLibraryStaleError as exc:
            raise APIError(409, "stale_catalogue", str(exc)) from exc
        except (CachedLibraryNotFound, LibraryNotFoundError) as exc:
            raise APIError(404, "not_found", str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise APIError(422, "invalid_request", str(exc)) from exc

    def _scanner(self):
        scanner = self.server.api.scanner
        if scanner is None:
            raise APIError(
                503, "scan_unavailable", "library scanning is not available",
            )
        return scanner

    def _route_find_post(self):
        """Listen for SR11s; takes up to about 30 seconds, sends nothing."""
        finder = self.server.api.finder
        self._read_json()
        if finder is None:
            raise APIError(
                503, "find_unavailable", "looking for an SR11 is not available",
            )
        try:
            result = finder.find()
        except FinderBusy as exc:
            raise APIError(409, "find_busy", str(exc)) from exc
        self._send_json(200, result)

    def _route_dlna_get(self, path):
        params = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        if path == "/v1/local/dlna/browse":
            self._send_dlna(self.server.api.dlna, lambda dlna: dlna.browse(
                _query_long_text(params, "server"),
                _query_long_text(params, "id"),
                _query_int(params, "offset", 0, 0, 10_000_000),
                _query_int(params, "limit", DLNA_PAGE, 1, 1000),
            ))
        elif path == "/v1/local/dlna/art":
            self._send_dlna(
                self.server.api.dlna, lambda dlna: dlna.art(_query_long_text(params, "key")),
                picture=True,
            )
        else:
            raise APIError(404, "not_found", "unknown endpoint")

    def _route_dlna_player_get(self, path):
        self._send_dlna(
            self.server.api.dlna_player,
            lambda player: player.queue() if path.endswith("/queue")
            else player.status(),
        )

    def _route_dlna_player_post(self, action):
        body = self._read_json()
        if action in ("play", "add"):
            place = (_required_long_text(body, "server"),
                     _required_long_text(body, "id"),
                     _optional_int(body, "position"))
            if place[2] is not None and place[2] < 0:
                raise APIError(422, "invalid_body", "position is invalid")
            song_id = body.get("song")
            if song_id is not None:
                song_id = _required_long_text(body, "song")
            if action == "play":
                def respond(player):
                    return player.play(*place, song_id=song_id)
            else:
                upcoming = _optional_bool(body, "upcoming", False)

                def respond(player):
                    return player.add(*place, upcoming=upcoming,
                                      song_id=song_id)
        elif action in ("pause", "resume", "next", "previous", "clear"):
            def respond(player):
                return getattr(player, action)()
        elif action in ("jump", "remove"):
            entry = _required_int(body, "entry")

            def respond(player):
                return getattr(player, action)(entry)
        elif action == "seek":
            position = _required_int(body, "position_ms")
            if position < 0:
                raise APIError(422, "invalid_body", "position_ms is invalid")

            def respond(player):
                return player.seek(position)
        else:
            raise APIError(404, "not_found", "unknown endpoint")
        self._send_dlna(self.server.api.dlna_player, respond)

    def _send_dlna(self, dlna, respond, *, picture=False):
        """DLNA devices; nothing here uses the SR11's own connection."""
        if dlna is None:
            raise APIError(
                503, "dlna_unavailable", "DLNA servers are not available",
            )
        try:
            result = respond(dlna)
        except DlnaBusy as exc:
            raise APIError(409, "dlna_busy", str(exc)) from exc
        except DlnaNotFound as exc:
            raise APIError(404, "not_found", str(exc)) from exc
        except DlnaError as exc:
            raise APIError(502, "dlna_failed", str(exc)) from exc
        if picture:
            kind, data = result
            self._send_bytes(200, data, kind)
        else:
            self._send_json(200, result)

    def _route_scan_post(self, path):
        scanner = self._scanner()
        body = self._read_json()
        if path.endswith("/cancel"):
            self._send_json(200, scanner.cancel())
            return
        host = _optional_string(body, "host")
        try:
            if path.endswith("/address"):
                status = scanner.check_address(host)
            else:
                status = scanner.start(host)
        except ScanBusy as exc:
            raise APIError(409, "scan_busy", str(exc)) from exc
        except Exception as exc:
            raise _translate_service_error(exc) from exc
        self._send_json(202, status)

    def _album_info(self):
        info = self.server.api.album_info
        if info is None:
            raise APIError(
                503, "album_info_unavailable", "album info is not configured",
            )
        return info

    def _route_album_info_post(self, segments):
        if len(segments) != 5:
            raise APIError(404, "not_found", "unknown endpoint")
        album_id = _path_int(segments[3], "album_id")
        info = self._album_info()
        body = self._read_json()
        if segments[4] == "lookup":
            refresh = body.get("refresh", False)
            if type(refresh) is not bool:
                raise APIError(
                    422, "invalid_body", "refresh must be a boolean",
                )
            self._send_json(200, info.lookup(
                album_id, refresh=refresh,
                release_group_id=_optional_string(body, "release_group_id"),
            ))
        elif segments[4] == "reject":
            self._send_json(200, info.reject(album_id))
        else:
            raise APIError(404, "not_found", "unknown endpoint")

    def _route_local_post(self, path):
        enrichment = self.server.api.enrichment
        jobs = self.server.api.enrichment_jobs
        if enrichment is None:
            raise APIError(
                503, "enrichment_unavailable",
                "online artwork enrichment is not configured",
            )
        segments = [unquote(part) for part in path.strip("/").split("/")]
        try:
            if segments[:3] == ["v1", "local", "album-info"]:
                self._route_album_info_post(segments)
                return
            if segments[:3] != ["v1", "local", "enrichment"]:
                if (
                    len(segments) == 4
                    and segments[:3] == ["v1", "local", "artwork"]
                ):
                    album_id = _path_int(segments[3], "album_id")
                    data = self._read_raw_body(
                        allowed_prefixes=("image/",),
                        default_content_type="application/octet-stream",
                    )
                    result = enrichment.import_manual_artwork(
                        album_id, data,
                        original_name=f"manual-album-{album_id}",
                    )
                    self._send_json(200, result.as_dict())
                    return
                raise APIError(404, "not_found", "unknown endpoint")
            if len(segments) == 4 and segments[3] == "run":
                if jobs is None:
                    raise APIError(
                        503, "enrichment_unavailable",
                        "background enrichment is not configured",
                    )
                body = self._read_json()
                album_ids = body.get("album_ids")
                if album_ids is not None:
                    if (
                        not isinstance(album_ids, list)
                        or any(type(value) is not int for value in album_ids)
                    ):
                        raise APIError(
                            422, "invalid_body",
                            "album_ids must be a list of integers",
                        )
                limit = body.get("limit")
                if limit is not None and (
                    type(limit) is not int or limit < 1
                ):
                    raise APIError(
                        422, "invalid_body", "limit must be a positive integer",
                    )
                auto_accept = body.get("auto_accept", True)
                if type(auto_accept) is not bool:
                    raise APIError(
                        422, "invalid_body", "auto_accept must be a boolean",
                    )
                force = body.get("force", False)
                if type(force) is not bool:
                    raise APIError(
                        422, "invalid_body", "force must be a boolean",
                    )
                job_id = jobs.start(
                    album_ids=album_ids, limit=limit,
                    auto_accept=auto_accept, force=force,
                )
                self._send_json(202, jobs.get(job_id))
                return
            if len(segments) == 6 and segments[3] == "albums":
                album_id = _path_int(segments[4], "album_id")
                action = segments[5]
                body = self._read_json()
                if action == "find":
                    title = _optional_string(body, "title")
                    artist = _optional_string(body, "artist")
                    search = getattr(enrichment, "search_album", None) \
                        or enrichment.find_candidates
                    match = search(album_id, title=title, artist=artist)
                    self._send_json(200, match.as_dict())
                    return
                if action == "apply":
                    candidate_id = _optional_string(body, "candidate_id")
                    if not candidate_id:
                        raise APIError(
                            422, "invalid_body",
                            "candidate_id is required",
                        )
                    apply = getattr(enrichment, "apply_album_candidate", None) \
                        or enrichment.apply_candidate
                    result = apply(
                        album_id, candidate_id,
                        title=_optional_string(body, "title"),
                        artist=_optional_string(body, "artist"),
                    )
                    self._send_json(200, result.as_dict())
                    return
                if action == "remove":
                    reject = body.get("reject", False)
                    if type(reject) is not bool:
                        raise APIError(
                            422, "invalid_body", "reject must be a boolean",
                        )
                    self._send_json(
                        200, enrichment.remove_artwork(album_id, reject=reject),
                    )
                    return
                if action == "reject":
                    candidate_id = _optional_string(body, "candidate_id")
                    if not candidate_id:
                        raise APIError(
                            422, "invalid_body",
                            "candidate_id is required",
                        )
                    self._send_json(200, enrichment.reject_candidate(
                        album_id, candidate_id,
                        release_group_id=_optional_string(
                            body, "release_group_id",
                        ),
                    ))
                    return
                if action == "skip":
                    skip = body.get("skip")
                    if type(skip) is not bool:
                        raise APIError(
                            422, "invalid_body", "skip must be a boolean",
                        )
                    self._send_json(
                        200, enrichment.set_skip_lookup(album_id, skip),
                    )
                    return
                if action == "clear-rejections":
                    self._send_json(200, enrichment.clear_rejections(album_id))
                    return
            if (
                len(segments) == 6 and segments[3] == "jobs"
                and segments[5] == "cancel"
            ):
                if jobs is None:
                    raise APIError(
                        503, "enrichment_unavailable",
                        "background enrichment is not configured",
                    )
                job_id = segments[4]
                if not jobs.cancel(job_id):
                    raise APIError(
                        409, "job_not_running",
                        "the enrichment job is not running",
                    )
                self._send_json(200, jobs.get(job_id))
                return
            raise APIError(404, "not_found", "unknown endpoint")
        except APIError:
            raise
        except ProviderThrottled as exc:
            raise APIError(429, "provider_throttled", str(exc)) from exc
        except ProviderUnavailable as exc:
            raise APIError(503, "provider_unavailable", str(exc)) from exc
        except (ArtworkUnavailable,) as exc:
            raise APIError(404, "artwork_unavailable", str(exc)) from exc
        except (DownloadRejected, ProviderResponseError) as exc:
            raise APIError(502, "provider_error", str(exc)) from exc
        except AlbumInfoError as exc:
            raise APIError(503, "album_info_unavailable", str(exc)) from exc
        except EnrichmentUnavailable as exc:
            raise APIError(503, "enrichment_unavailable", str(exc)) from exc
        except EnrichmentError as exc:
            raise APIError(409, "enrichment_error", str(exc)) from exc
        except MetadataError as exc:
            raise APIError(502, "provider_error", str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise APIError(422, "invalid_request", str(exc)) from exc

    def _read_raw_body(self, *, allowed_prefixes, default_content_type):
        body = self._consume_body()
        if not body:
            raise APIError(422, "invalid_body", "request body is empty")
        content_type = (
            self.headers.get("Content-Type") or default_content_type
        ).split(";")[0].strip().lower()
        if not any(content_type.startswith(prefix) for prefix in allowed_prefixes):
            raise APIError(
                415, "unsupported_media_type",
                "an image content type is required",
            )
        return body

    def _route_queue_get(self, path):
        queue = self.server.api.queue
        if queue is None:
            raise APIError(
                503, "queue_unavailable", "playback queue is not configured",
            )
        if path != "/v1/queue":
            raise APIError(404, "not_found", "unknown endpoint")
        params = parse_qs(urlparse(self.path).query)
        known = _query_text(params, "unless", "")
        snapshot = queue.snapshot()
        if known and known == snapshot["tag"]:
            snapshot = {"tag": known, "unchanged": True}
        self._send_json(200, snapshot)

    def _route_queue_post(self, path):
        queue = self.server.api.queue
        if queue is None:
            raise APIError(
                503, "queue_unavailable", "playback queue is not configured",
            )
        body = self._read_json()
        try:
            if path == "/v1/queue/play-album":
                album_id = _required_int(body, "album_id")
                start = body.get("start_device_track_id")
                if start is not None and type(start) is not int:
                    raise APIError(
                        422, "invalid_body",
                        "start_device_track_id must be an integer",
                    )
                expected_title = _optional_string(body, "expected_start_title")
                self._send_json(200, queue.play_album(
                    album_id, start_device_track_id=start,
                    expected_generation_id=_optional_int(
                        body, "expected_generation_id",
                    ),
                    expected_profile_key=_optional_string(
                        body, "expected_profile_key",
                    ),
                    expected_start_title=expected_title,
                ))
                return
            if path == "/v1/queue/play-entry":
                entry_id = _required_string(body, "entry_id")
                self._send_json(200, queue.play_entry(entry_id))
                return
            if path == "/v1/queue/play":
                self._send_json(200, queue.play_queue())
                return
            if path == "/v1/queue/add-album":
                album_id = _required_int(body, "album_id")
                position = _optional_int(body, "position")
                self._send_json(200, queue.add_album(
                    album_id, position=position,
                    expected_generation_id=_optional_int(
                        body, "expected_generation_id",
                    ),
                    expected_profile_key=_optional_string(
                        body, "expected_profile_key",
                    ),
                ))
                return
            if path == "/v1/queue/add-track":
                device_track_id = _required_int(body, "device_track_id")
                position = _optional_int(body, "position")
                self._send_json(200, queue.add_track(
                    device_track_id, position=position,
                    expected_generation_id=_optional_int(
                        body, "expected_generation_id",
                    ),
                    expected_profile_key=_optional_string(
                        body, "expected_profile_key",
                    ),
                    expected_title=_optional_string(body, "expected_title"),
                ))
                return
            if path == "/v1/queue/remove":
                entry_id = _required_string(body, "entry_id")
                self._send_json(200, queue.remove(entry_id))
                return
            if path == "/v1/queue/reorder":
                entry_id = _required_string(body, "entry_id")
                new_index = _required_int(body, "new_index")
                self._send_json(200, queue.reorder(entry_id, new_index))
                return
            if path == "/v1/queue/clear-upcoming":
                self._send_json(200, queue.clear_upcoming())
                return
            if path == "/v1/queue/clear":
                self._send_json(200, queue.clear())
                return
            if path == "/v1/queue/detach":
                message = _optional_string(body, "message")
                self._send_json(200, queue.detach_external(
                    message or "queue paused for external playback",
                ))
                return
            if path == "/v1/queue/replace":
                device_track_ids = body.get("device_track_ids")
                if (
                    not isinstance(device_track_ids, list)
                    or any(type(value) is not int for value in device_track_ids)
                ):
                    raise APIError(
                        422, "invalid_body",
                        "device_track_ids must be a list of integers",
                    )
                entries = queue.entries_for_tracks(device_track_ids)
                self._send_json(200, queue.replace(
                    entries,
                    expected_generation_id=_optional_int(
                        body, "expected_generation_id",
                    ),
                    expected_profile_key=_optional_string(
                        body, "expected_profile_key",
                    ),
                ))
                return
            if path == "/v1/queue/next":
                self._send_json(200, queue.next())
                return
            if path == "/v1/queue/previous":
                self._send_json(200, queue.previous())
                return
            if path == "/v1/queue/shuffle":
                enabled = body.get("enabled")
                if type(enabled) is not bool:
                    raise APIError(
                        422, "invalid_body", "enabled must be a boolean",
                    )
                self._send_json(200, queue.set_shuffle(enabled))
                return
            if path == "/v1/queue/repeat":
                mode = _required_string(body, "mode")
                self._send_json(200, queue.set_repeat(mode))
                return
            raise APIError(404, "not_found", "unknown endpoint")
        except APIError:
            raise
        except QueueUnavailable as exc:
            raise APIError(503, "queue_unavailable", str(exc)) from exc
        except QueueStaleError as exc:
            raise APIError(409, "stale_queue", str(exc)) from exc
        except QueueUncertain as exc:
            raise APIError(409, "queue_uncertain", str(exc)) from exc
        except QueueError as exc:
            raise APIError(422, "queue_error", str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise APIError(422, "invalid_request", str(exc)) from exc

    def _route_delete(self, path):
        if self.server.api.service is None:
            raise APIError(
                503, "service_not_running", "live service is not running",
            )
        prefix = "/v1/library/"
        if not path.startswith(prefix):
            raise APIError(404, "not_found", "unknown endpoint")
        operation_id = path[len(prefix):]
        if not operation_id or "/" in operation_id:
            raise APIError(404, "not_found", "unknown operation")
        cancel = self.server.api._cancel_operation(operation_id)
        if cancel is None:
            raise APIError(404, "not_found", "unknown operation")
        cancel.set()
        self._send_json(202, {
            "operation_id": operation_id, "cancelled": True,
        })

    # --- SSE -----------------------------------------------------------

    def _sse(self):
        api = self.server.api
        service = api.service
        if service is None:
            raise APIError(
                503, "service_not_running", "live service is not running",
            )
        subscription = service.subscribe(max_buffer=api.config.event_buffer)
        api._register_sse(subscription)
        self.close_connection = True
        try:
            snapshot = self._snapshot_payload()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self._security_headers()
            origin = self._origin_allowed()
            if origin is not None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.connection.settimeout(api.config.sse_write_timeout)
            self._write_sse("snapshot", 0, snapshot)
            last_dropped = 0
            last_heartbeat = time.monotonic()
            while True:
                if self._client_gone():
                    break
                now = time.monotonic()
                wait = max(0.01, min(
                    0.2, api.config.heartbeat_seconds - (now - last_heartbeat),
                ))
                try:
                    event = subscription.next(timeout=wait)
                except EventTimeout:
                    if self._client_gone():
                        break
                    if time.monotonic() - last_heartbeat >= api.config.heartbeat_seconds:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
                        last_heartbeat = time.monotonic()
                    continue
                except SubscriptionClosed:
                    break
                if subscription.dropped > last_dropped:
                    last_dropped = subscription.dropped
                    self._write_sse("resync", 0, {
                        **self._snapshot_payload(),
                        "dropped_events": last_dropped,
                    })
                self._write_sse(event.kind.value, event.sequence, event.data)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        finally:
            try:
                subscription.close()
            except Exception:
                pass
            api._unregister_sse(subscription)

    def _client_gone(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b''
        except OSError:
            return True

    def _snapshot_payload(self):
        service = self.server.api.service
        return {
            "status": service.status(),
            "now_playing": service.now_playing(),
            "capabilities": service.capabilities(),
            "uncertainty": service.uncertainty(),
            "last_command": service.last_command,
        }

    def _write_sse(self, event: str, event_id: int, data: Any):
        body = json.dumps(_jsonable(data), separators=(",", ":"), ensure_ascii=False)
        self.wfile.write(f"id: {event_id}\nevent: {event}\ndata: {body}\n\n".encode("utf-8"))
        self.wfile.flush()


def _query_text(params, key, default):
    values = params.get(key)
    if not values:
        return default
    value = values[0]
    if not isinstance(value, str) or len(value) > 256:
        raise APIError(422, "invalid_request", f"{key} is invalid")
    return value


def _query_long_text(params, key):
    """A required name chosen by a DLNA server, which can be a whole path."""
    value = (params.get(key) or [""])[0]
    if not value or len(value) > 8192:
        raise APIError(422, "invalid_request", f"{key} is invalid")
    return value


def _required_long_text(body, name):
    value = body.get(name)
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise APIError(422, "invalid_body", f"{name} is invalid")
    return value


def _query_int(params, key, default, minimum, maximum):
    values = params.get(key)
    if not values:
        return default
    try:
        value = int(values[0])
    except (TypeError, ValueError) as exc:
        raise APIError(422, "invalid_request", f"{key} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise APIError(
            422, "invalid_request",
            f"{key} must be between {minimum} and {maximum}",
        )
    return value


def _query_int_optional(params, key):
    values = params.get(key)
    if not values:
        return None
    return _query_int(params, key, 0, 1, 2_147_483_647)


def _path_int(value, name):
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise APIError(422, "invalid_request", f"{name} must be an integer") from exc
    if parsed < 1:
        raise APIError(422, "invalid_request", f"{name} must be positive")
    return parsed


def _required_int(body, name):
    value = body.get(name)
    if type(value) is not int:
        raise APIError(422, "invalid_body", f"{name} must be an integer")
    return value


def _optional_int(body, name):
    value = body.get(name)
    if value is None:
        return None
    if type(value) is not int:
        raise APIError(422, "invalid_body", f"{name} must be an integer")
    return value


def _required_string(body, name):
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise APIError(422, "invalid_body", f"{name} must be a nonempty string")
    return value


def _optional_string(body, key):
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise APIError(422, "invalid_body", f"{key} must be a nonempty string")
    return value


def _dlna_favourite(body) -> DlnaFavourite:
    duration = body.get("duration_ms")
    if duration is not None and (type(duration) is not int or duration < 0):
        raise APIError(422, "invalid_body", "duration_ms is invalid")
    try:
        return DlnaFavourite(
            kind=_required_string(body, "kind"),
            server_id=_required_long_text(body, "server"),
            object_id=_required_long_text(body, "id"),
            list_id=_required_long_text(body, "list"),
            server_name=_required_long_text(body, "server_name"),
            title=_required_long_text(body, "title"),
            artist=_optional_string(body, "artist"),
            album=_optional_string(body, "album"),
            duration_ms=duration,
        )
    except ValueError as exc:
        raise APIError(422, "invalid_body", str(exc)) from exc


def _optional_bool(body, key, default):
    value = body.get(key, default)
    if type(value) is not bool:
        raise APIError(422, "invalid_body", f"{key} must be a boolean")
    return value


def _selection_request(body) -> SelectionRequest:
    context = body.get("context")
    if not isinstance(context, str):
        raise APIError(422, "invalid_body", "context is required")
    aliases = {
        "artist": BrowseContext.ARTIST_TRACKS,
        "album": BrowseContext.ALBUM_TRACKS,
        "genre": BrowseContext.GENRE_TRACKS,
    }
    if context in aliases:
        context_value = aliases[context]
    else:
        try:
            context_value = BrowseContext(context)
        except ValueError as exc:
            raise APIError(422, "invalid_body", "unsupported context") from exc
    position = body.get("position")
    if type(position) is not int:
        raise APIError(422, "invalid_body", "position must be an integer")
    expected_title = body.get("expected_title")
    if not isinstance(expected_title, str) or not expected_title:
        raise APIError(422, "invalid_body", "expected_title is required")
    expected_id = body.get("expected_id")
    if expected_id is not None and type(expected_id) is not int:
        raise APIError(422, "invalid_body", "expected_id must be an integer")
    expected_total = body.get("expected_total")
    if expected_total is not None and type(expected_total) is not int:
        raise APIError(422, "invalid_body", "expected_total must be an integer")
    context_name = body.get("context_name")
    if context_name is not None and not isinstance(context_name, str):
        raise APIError(422, "invalid_body", "context_name must be a string")
    return SelectionRequest(
        context=context_value,
        position=position,
        expected_title=expected_title,
        context_name=context_name,
        expected_id=expected_id,
        expected_total=expected_total,
        fast=_optional_bool(body, "fast", False),
        fallback_to_full=_optional_bool(body, "fallback_to_full", False),
        reject_current_track=_optional_bool(body, "reject_current_track", False),
        readiness_timeout=body.get("readiness_timeout", 20.0),
        listing_deadline=body.get("listing_deadline", 120.0),
        page_delay=body.get("page_delay", 0.05),
        request_id=_optional_string(body, "request_id"),
    )


def _library_request(body) -> LibraryRequest:
    kind = body.get("kind")
    if not isinstance(kind, str):
        raise APIError(422, "invalid_body", "kind is required")
    try:
        kind_value = LibraryKind(kind)
    except ValueError as exc:
        raise APIError(422, "invalid_body", "unsupported library kind") from exc
    name = body.get("name")
    if name is not None and not isinstance(name, str):
        raise APIError(422, "invalid_body", "name must be a string")
    deadline = body.get("deadline_seconds", 120.0)
    page_delay = body.get("page_delay", 0.05)
    max_pages = body.get("max_pages", 10000)
    if not isinstance(deadline, (int, float)) or not 0 < deadline <= 600:
        raise APIError(422, "invalid_body", "invalid deadline_seconds")
    if not isinstance(page_delay, (int, float)) or not 0 <= page_delay <= 5:
        raise APIError(422, "invalid_body", "invalid page_delay")
    if type(max_pages) is not int or not 0 < max_pages <= 100000:
        raise APIError(422, "invalid_body", "invalid max_pages")
    return LibraryRequest(
        kind=kind_value, name=name, deadline_seconds=float(deadline),
        page_delay=float(page_delay), max_pages=max_pages,
    )


# Route name -> service method. The service names Next/Previous
# ``next_track``/``previous_track``; ``StreamSR11Service`` has no ``next``.
_COMMAND_METHODS = {
    "play": "play",
    "pause": "pause",
    "next": "next_track",
    "previous": "previous_track",
}


def _translate_service_error(exc: BaseException) -> APIError:
    if isinstance(exc, DuplicateRequestError):
        return APIError(409, "duplicate_request", str(exc))
    if isinstance(exc, (ServiceBusy, ServiceOwnershipError)):
        return APIError(409, "service_busy", str(exc))
    if isinstance(exc, ServiceUncertaintyBlocked):
        return APIError(409, "uncertainty_blocked", str(exc))
    if isinstance(exc, ServiceJournalBusy):
        return APIError(409, "journal_busy", str(exc))
    if isinstance(exc, ServiceReconciliationRefused):
        return APIError(409, "reconciliation_refused", str(exc))
    if isinstance(exc, ServiceNotRunning):
        return APIError(503, "service_not_running", str(exc))
    if isinstance(exc, ServiceUnavailable):
        return APIError(503, "service_unavailable", str(exc))
    if isinstance(exc, ServiceCancelled):
        return APIError(409, "cancelled", str(exc))
    if isinstance(exc, (ValueError, TypeError)):
        return APIError(422, "invalid_request", str(exc))
    return APIError(500, "service_error", "service operation failed")


class LocalHTTPAPI:
    """Loopback-only HTTP/JSON and SSE adapter over one StreamSR11Service.

    When ``service`` is omitted, the API runs in offline mode and serves only
    the read-only cached-library routes from ``cached_library``.  The live
    service routes then return 503 without opening a device connection.
    """

    def __init__(self, service: Optional[StreamSR11Service] = None,
                 config: HTTPAPIConfig = HTTPAPIConfig(),
                 cached_library=None, enrichment=None,
                 enrichment_jobs=None, queue=None, user_library=None,
                 scanner=None, finder=None, dlna=None, dlna_player=None,
                 playlists=None, album_info=None):
        if service is None and cached_library is None:
            raise ValueError("a service or cached library is required")
        if service is not None:
            required = (
                'start', 'shutdown', 'status', 'now_playing', 'capabilities',
                'uncertainty', 'command_outcome', 'subscribe', 'play', 'pause',
                'next_track', 'previous_track', 'seek', 'select_track', 'library',
            )
            if not all(callable(getattr(service, name, None)) for name in required):
                raise ValueError("A StreamSR11Service-compatible service is required")
        if cached_library is not None:
            required_cached = (
                "health", "stats", "albums", "album", "artists", "artist",
                "genres", "genre", "tracks", "search", "artwork_thumbnail",
            )
            if not all(callable(getattr(cached_library, name, None))
                       for name in required_cached):
                raise ValueError("A CachedLibrary-compatible object is required")
        if not isinstance(config, HTTPAPIConfig):
            raise ValueError("An HTTPAPIConfig is required")
        self.service = service
        self.cached_library = cached_library
        self.enrichment = enrichment
        self.enrichment_jobs = enrichment_jobs
        self.album_info = album_info
        self.queue = queue
        self.user_library = user_library
        self.scanner = scanner
        self.finder = finder
        self.dlna = dlna
        self.dlna_player = dlna_player
        self.playlists = playlists
        self.shutdown_error = None
        self.config = config
        self.token = config.token or secrets.token_urlsafe(32)
        self._server = None
        self._thread = None
        self._sse_lock = threading.Lock()
        self._sse_subscriptions = set()
        self._operations_lock = threading.Lock()
        self._operations = {}
        self.port = None
        self.allowed_hosts = set()
        self.allowed_origins = set(config.allowed_origins)

    def start(self):
        if self._server is not None:
            raise RuntimeError("HTTP API is already running")
        server = _ThreadingServer(
            (self.config.host, self.config.port), _Handler, self,
        )
        self._server = server
        self.port = server.server_address[1]
        host = self.config.host
        if ":" in host:
            host_for_url = f"[{host}]"
        else:
            host_for_url = host
        self.allowed_hosts = {
            f"{host_for_url}:{self.port}",
            f"127.0.0.1:{self.port}",
            f"localhost:{self.port}",
        }
        self.allowed_origins.add(f"http://127.0.0.1:{self.port}")
        self.allowed_origins.add(f"http://localhost:{self.port}")
        self._thread = threading.Thread(
            target=server.serve_forever, name="streamsr11-http", daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 10.0):
        if self._server is None:
            return
        shutdown_error = None
        enrichment = getattr(self, "enrichment", None)
        if enrichment is not None and hasattr(enrichment, "close"):
            try:
                enrichment.close()
            except Exception:
                pass
        if self.album_info is not None:
            self.album_info.close()
        if self.finder is not None:
            self.finder.close()
        if self.dlna_player is not None:
            self.dlna_player.close()
        if self.dlna is not None:
            self.dlna.close()
        queue = getattr(self, "queue", None)
        if queue is not None and hasattr(queue, "close"):
            try:
                queue.close(timeout=timeout)
            except Exception as exc:
                shutdown_error = exc
                self.shutdown_error = f"{type(exc).__name__}: {exc}"
                try:
                    print(
                        f"queue shutdown incomplete: {self.shutdown_error}",
                        file=sys.stderr, flush=True,
                    )
                except Exception:
                    pass
        try:
            with self._sse_lock:
                subscriptions = list(self._sse_subscriptions)
                self._sse_subscriptions.clear()
            for subscription in subscriptions:
                try:
                    subscription.close()
                except Exception:
                    pass
            server = self._server
            self._server = None
            server.shutdown()
            server.close_active_connections()
            server.server_close()
            if self._thread is not None:
                self._thread.join(timeout)
                self._thread = None
            server.join_threads(timeout)
            if self.config.shutdown_service and self.service is not None:
                self.service.shutdown(timeout=timeout)
        finally:
            if shutdown_error is not None:
                raise shutdown_error

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False

    def _register_sse(self, subscription):
        with self._sse_lock:
            self._sse_subscriptions.add(subscription)

    def _unregister_sse(self, subscription):
        with self._sse_lock:
            self._sse_subscriptions.discard(subscription)

    def _register_operation(self, operation_id, cancel):
        with self._operations_lock:
            if (operation_id in self._operations
                    or len(self._operations) >= self.config.max_connections):
                return False
            self._operations[operation_id] = cancel
            return True

    def _unregister_operation(self, operation_id):
        with self._operations_lock:
            self._operations.pop(operation_id, None)

    def _cancel_operation(self, operation_id):
        with self._operations_lock:
            return self._operations.get(operation_id)
