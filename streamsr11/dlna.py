"""Find DLNA music servers on the home network and read their music lists.

Only questions are sent: the standard search message, requests for a server's
own description, and "Browse".  Nothing is played or changed here; playing is
in ``dlna_player``.

A server's answers are not trusted.  Whatever addresses they contain, only the
address that answered the search is ever contacted, and every answer has a size
and a time limit.
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import http.client
import re
import socket
import threading
import time
from typing import Optional
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from .client import local_ipv4

GROUP = "239.255.255.250"
PORT = 1900
SERVER_TYPE = "urn:schemas-upnp-org:device:MediaServer:1"
DIRECTORY_TYPE = re.compile(r"urn:schemas-upnp-org:service:ContentDirectory:\d{1,2}")

# macOS's option for choosing the sending network by its index, which Python
# does not name. As for the SR11, a VPN is often the default network.
IP_MULTICAST_IFINDEX = 66

MAX_SERVERS = 32
MAX_XML = 8 * 1024 * 1024
MAX_ART = 8 * 1024 * 1024
MAX_ART_KNOWN = 20_000
PAGE = 200

# Some servers copy these out of a song's tags, where XML forbids them.
_NOT_XML = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_DURATION = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})(?:\.(\d+))?")


class DlnaError(RuntimeError):
    """A server did not answer, or not in a way that can be used."""


class DlnaNotFound(DlnaError):
    """The server or picture is not known; search again."""


class DlnaBusy(DlnaError):
    """A search is already running."""


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    model: Optional[str]
    address: str
    control_url: str
    service_type: str


# --- asking one server ---------------------------------------------------


class _OpenConnections:
    """Requests in progress, so that quitting can end them at once."""

    def __init__(self):
        self._lock = threading.Lock()
        self._open = set()
        self._closed = False

    def add(self, connection):
        with self._lock:
            if self._closed:
                raise DlnaError("Stream SR11 is closing")
            self._open.add(connection)

    def discard(self, connection):
        with self._lock:
            self._open.discard(connection)

    def close(self):
        with self._lock:
            self._closed = True
            for connection in self._open:
                try:
                    connection.sock.shutdown(socket.SHUT_RDWR)
                except (OSError, AttributeError):
                    pass  # not connected yet, or already finished


def _fetch(address, url, *, body=None, headers=None, limit=MAX_XML,
           timeout=20.0, connections=None):
    """One request to ``address``, whatever host ``url`` names. No redirects."""
    connections = connections or _OpenConnections()
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError as exc:
        raise DlnaError("the server gave an address that cannot be used") from exc
    if parts.scheme != "http" or not 0 < port < 65536:
        raise DlnaError("the server gave an address that cannot be used")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    path = re.sub(r"[^\x21-\x7e]", _percent, path)
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection(
        local_ipv4(address), port, timeout=min(timeout, 5.0),
    )
    try:
        connection.connect()
        # A sleeping disk can take a while; an absent server should not.
        connection.sock.settimeout(timeout)
        connections.add(connection)
        connection.request("GET" if body is None else "POST", path, body=body,
                           headers=headers or {})
        response = connection.getresponse()
        data = bytearray()
        while chunk := response.read1(65536):
            data += chunk
            if len(data) > limit:
                raise DlnaError("the server sent too much at once")
            if time.monotonic() > deadline:
                raise DlnaError("the server is too slow to answer")
        return response.status, response.headers.get_content_type(), bytes(data)
    except (OSError, http.client.HTTPException) as exc:
        raise DlnaError("the server did not answer") from exc
    finally:
        connections.discard(connection)
        connection.close()


def _percent(match):
    return "".join(f"%{byte:02X}" for byte in match[0].encode("utf-8"))


class _NoDoctypeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Reject before parsing the internal subset, regardless of encoding.
        raise DlnaError("the server's answer could not be read")


def _parse_document(data):
    parser = ElementTree.XMLParser(target=_NoDoctypeBuilder())
    parser.feed(data)
    return parser.close()


def parse_dlna_xml(data, *, repair_controls=False):
    """Parse SOAP and embedded metadata without allowing document types."""
    try:
        try:
            return _parse_document(data)
        except ElementTree.ParseError:
            # Some devices include illegal control bytes. The same DTD
            # policy applies to the repaired input.
            if not repair_controls or not _NOT_XML.search(data):
                raise
            return _parse_document(_NOT_XML.sub(b"", data))
    except (ElementTree.ParseError, ValueError, LookupError) as exc:
        raise DlnaError("the server's answer could not be read") from exc


def _xml(data):
    return parse_dlna_xml(data, repair_controls=True)


def _name(element):
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _text(parent, name):
    """Text of the first direct child called ``name``, in any namespace."""
    for child in parent:
        if _name(child) == name:
            text = " ".join((child.text or "").split())
            if text:
                return text
    return None


def call(target, action, arguments, *, connections=None, timeout=20.0):
    """Ask ``target``'s service to do ``action``: ``(status, answer fields)``."""
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action} xmlns:u="{escape(target.service_type)}">'
        + "".join(f"<{name}>{escape(str(value))}</{name}>"
                  for name, value in arguments)
        + f"</u:{action}></s:Body></s:Envelope>"
    ).encode("utf-8")
    status, _type, data = _fetch(
        target.address, target.control_url, body=body, timeout=timeout,
        connections=connections,
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{target.service_type}#{action}"',
        },
    )
    if status != 200:
        return status, {}
    answer = next((element for element in _xml(data).iter()
                   if _name(element) == f"{action}Response"), None)
    if answer is None:
        raise DlnaError("the server's answer could not be read")
    return status, {_name(child): child.text or "" for child in answer}


def describe(address, location, connections=None, service_type=DIRECTORY_TYPE):
    """Read a device's description; None if it lacks the wanted service."""
    status, _type, data = _fetch(
        address, location, timeout=5.0, connections=connections,
    )
    if status != 200:
        raise DlnaError("the server did not describe itself")
    root = _xml(data)
    base = _text(root, "URLBase") or location
    for device in root.iter():
        if _name(device) != "device":
            continue
        services = [
            service
            for holder in device if _name(holder) == "serviceList"
            for service in holder
        ]
        for service in services:
            kind = _text(service, "serviceType") or ""
            control = _text(service, "controlURL")
            if not service_type.fullmatch(kind) or not control:
                continue
            try:
                control_url = urljoin(base, control)
            except ValueError as exc:
                raise DlnaError("the server's answer could not be read") from exc
            model = _text(device, "modelName")
            return Server(
                id=_text(device, "UDN") or location,
                name=(_text(device, "friendlyName") or model or address)[:200],
                model=model[:200] if model else None,
                address=address, control_url=control_url, service_type=kind,
            )
    return None


# --- searching the network ------------------------------------------------


def _ask_every_network(sock, port, device_type=SERVER_TYPE):
    """Send the search on each network of this Mac; True if one worked."""
    message = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {GROUP}:{PORT}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {device_type}\r\n\r\n"
    ).encode("ascii")
    sent = False
    for index, _interface in socket.if_nameindex():
        try:
            sock.setsockopt(socket.IPPROTO_IP, IP_MULTICAST_IFINDEX, index)
            sock.sendto(message, (GROUP, port))
            sent = True
        except OSError:
            continue  # no IPv4 address, no multicast, or not allowed yet
    return sent


def _location(data, device_type=SERVER_TYPE):
    """The description address in an answer from the wanted kind of device."""
    lines = data.decode("latin-1").split("\r\n")
    if not re.match(r"HTTP/1\.\d 200\b", lines[0]):
        return None
    headers = {}
    for line in lines[1:]:
        name, _colon, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    # Any version will do, so the number at the end is left out.
    if device_type.rpartition(":")[0] + ":" not in headers.get("st", ""):
        return None
    return headers.get("location") or None


def search(timeout=12.0, *, port=PORT, extra_seconds=3.0, cancel=None,
           device_type=SERVER_TYPE, wanted=None):
    """Return ``(address, location)`` for every such device that answers.

    The question is repeated every two seconds, because it can get lost and
    because macOS holds it back until the person has allowed the app to use
    the local network.  After the first answer the search goes on for
    ``extra_seconds``, or until ``wanted(answer)`` is true for one.
    """
    answers = []
    worked = False
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        # The first UDP send allocates the ephemeral reply port. Keep this
        # socket for all interfaces so replies arrive throughout the search.
        deadline = time.monotonic() + timeout
        ask_at = 0.0
        while (now := time.monotonic()) < deadline:
            if cancel is not None and cancel.is_set():
                break
            if now >= ask_at:
                worked = _ask_every_network(sock, port, device_type) or worked
                ask_at = now + 2.0
            if not worked:
                # No request has left the socket yet. Avoid receiving on an
                # unbound socket while waiting for local network permission.
                delay = min(0.25, deadline - now)
                if cancel is None:
                    time.sleep(delay)
                else:
                    cancel.wait(delay)
                continue
            sock.settimeout(min(0.25, deadline - now))
            try:
                data, (address, _port) = sock.recvfrom(8192)
            except OSError:
                continue
            location = _location(data, device_type)
            try:
                local_ipv4(address)
            except ValueError:
                continue
            if location is None or (address, location) in answers:
                continue
            if not answers:
                deadline = min(deadline, time.monotonic() + extra_seconds)
            answers.append((address, location))
            if len(answers) >= MAX_SERVERS or (wanted and wanted(answers[-1])):
                break
    if not worked and not answers:
        raise OSError("no network to search")
    return answers


# --- reading a music list -------------------------------------------------


def _kind(upnp_class):
    for prefix, kind in (
        ("object.container.album", "album"),
        ("object.container.person", "artist"),
        ("object.container.genre", "genre"),
        ("object.container.playlistContainer", "playlist"),
    ):
        if upnp_class.startswith(prefix):
            return kind
    return "folder"


def _number(text):
    """A whole number from a server, or None for nonsense."""
    if text and len(text) <= 15 and text.isascii() and text.isdigit():
        return int(text)
    return None


def _duration_ms(text):
    match = _DURATION.fullmatch(text or "")
    if not match or len(match[1]) > 4:
        return None
    hours, minutes, seconds = int(match[1]), int(match[2]), int(match[3])
    total = ((hours * 60 + minutes) * 60 + seconds) * 1000
    return total + int((match[4] or "0")[:3].ljust(3, "0")) or None


def _audio(item):
    """The first version of a song that is offered as an audio file."""
    for res in item:
        if _name(res) != "res":
            continue
        protocol = (res.get("protocolInfo") or "").split(":")
        if (len(protocol) == 4 and protocol[0] == "http-get"
                and (protocol[2].lower().startswith("audio/")
                     or protocol[2].lower() == "application/ogg")):
            return protocol[2].lower(), res
    return None, None


def _song_uri(server, audio):
    """The song's address, always on the server itself; None if unusable.

    The SR11 fetches songs on its own, so a server must not be able to send it
    anywhere else.  This also helps when a server gives its name, which the
    SR11 may not be able to look up.
    """
    link = (audio.text or "").strip()
    if not link:
        return None
    try:
        parts = urlsplit(urljoin(server.control_url, link))
        port = parts.port or 80
    except ValueError:
        return None
    if parts.scheme != "http" or not parts.path.strip("/"):
        return None
    uri = urlunsplit(("http", f"{server.address}:{port}", parts.path, parts.query, ""))
    return re.sub(r"[^\x21-\x7e]", _percent, uri)


def _artist(entry):
    return (_text(entry, "artist") or _text(entry, "creator")
            or _text(entry, "albumArtist"))


class DlnaBrowser:
    """The servers found by the latest search, and their music lists."""

    def __init__(self, *, port=PORT, timeout=12.0, extra_seconds=3.0):
        self._port = port
        self._timeout = timeout
        self._extra_seconds = extra_seconds
        self._searching = threading.Lock()
        self._closed = threading.Event()
        self._connections = _OpenConnections()
        self._lock = threading.Lock()
        self._servers = {}
        self._art = OrderedDict()

    def close(self) -> None:
        """End what is running, so that quitting does not wait for it."""
        self._closed.set()
        self._connections.close()

    def search(self) -> dict:
        if not self._searching.acquire(blocking=False):
            raise DlnaBusy("Stream SR11 is already looking for DLNA servers")
        try:
            try:
                answers = search(
                    self._timeout, port=self._port,
                    extra_seconds=self._extra_seconds, cancel=self._closed,
                )
            except OSError as exc:
                return {"servers": [], "problem": f"{type(exc).__name__}: {exc}"}
            # This Mac's own loopback address comes last, so that a server on
            # this Mac is known by the address others can reach it at.
            answers.sort(key=lambda answer: answer[0].startswith("127."))
            servers = {}
            unreadable = 0
            with ThreadPoolExecutor(max_workers=8) as pool:
                for server in pool.map(self._describe, answers):
                    if server is None:
                        unreadable += 1
                    elif server:
                        servers.setdefault(server.id, server)
            with self._lock:
                self._servers = servers
            problem = None
            if unreadable and not servers:
                problem = "a server answered, but its description could not be read"
            return {
                "servers": [
                    {"id": server.id, "name": server.name, "model": server.model}
                    for server in sorted(
                        servers.values(),
                        key=lambda server: (server.name.casefold(), server.id),
                    )
                ],
                "problem": problem,
            }
        finally:
            self._searching.release()

    def _describe(self, answer):
        """A Server, False without a music list, None if unreadable."""
        try:
            return describe(*answer, self._connections) or False
        except DlnaError:
            return None

    def _server(self, server_id):
        with self._lock:
            server = self._servers.get(server_id)
        if server is None:
            raise DlnaNotFound("this server is no longer known; search again")
        return server

    def browse(self, server_id, object_id="0", offset=0, limit=PAGE) -> dict:
        """One page of what a server lists under ``object_id``."""
        server, rows, total = self._read(server_id, object_id, offset, limit)
        page = self._page(server, rows, offset, total)
        # Where a song is kept stays in here; the app only names its place.
        for song in page["songs"]:
            del song["uri"], song["protocol_info"]
        return page

    def songs(self, server_id, object_id, start=0, limit=1000) -> list:
        """Songs of one list, in order, with what is needed to play them.

        ``start`` is the place of the first in the list.
        """
        songs, offset = [], start
        while offset is not None and offset < start + limit:
            server, rows, total = self._read(
                server_id, object_id, offset, min(PAGE, start + limit - offset),
            )
            page = self._page(server, rows, offset, total)
            songs += page["songs"]
            offset = page["next_offset"]
        return songs

    def _read(self, server_id, object_id, offset, limit):
        server = self._server(server_id)
        status, fields = call(server, "Browse", (
            ("ObjectID", object_id), ("BrowseFlag", "BrowseDirectChildren"),
            ("Filter", "*"), ("StartingIndex", offset),
            ("RequestedCount", limit), ("SortCriteria", ""),
        ), connections=self._connections)
        if status != 200:
            raise DlnaError(f"{server.name} could not open this list")
        if "Result" not in fields:
            raise DlnaError("the server's answer could not be read")
        result = fields["Result"].strip()
        rows = list(_xml(result.encode("utf-8"))) if result else []
        return server, rows, _number(fields.get("TotalMatches"))

    def _page(self, server, rows, offset, total):
        folders, songs, other = [], [], 0
        count = 0
        for row in rows:
            name, object_id = _name(row), row.get("id")
            if name not in ("container", "item"):
                continue
            position = offset + count
            count += 1
            title = _text(row, "title")
            upnp_class = _text(row, "class") or ""
            if not object_id:
                other += 1
            elif name == "container":
                folders.append({
                    "position": position, "id": object_id,
                    "title": title or "Untitled", "kind": _kind(upnp_class),
                    "artist": _artist(row),
                    "child_count": _number(row.get("childCount")),
                    "art": self._remember_art(server, row),
                })
            else:
                mime, audio = _audio(row)
                uri = None if audio is None else _song_uri(server, audio)
                if uri is None:
                    other += 1  # a photo, a video or nothing playable
                    continue
                songs.append({
                    "position": position, "id": object_id,
                    "title": title or "Untitled", "artist": _artist(row),
                    "album": _text(row, "album"),
                    "track_number": _number(_text(row, "originalTrackNumber")),
                    "duration_ms": _duration_ms(audio.get("duration")),
                    "sample_rate_hz": _number(audio.get("sampleFrequency")),
                    "bit_depth": _number(audio.get("bitsPerSample")),
                    "format": mime, "uri": uri,
                    "protocol_info": audio.get("protocolInfo"),
                    "art": self._remember_art(server, row),
                })
        following = offset + count
        # A total of 0 with rows means that the server did not count them.
        more = count > 0 and (not total or following < total)
        return {
            "folders": folders, "songs": songs, "other_count": other,
            "total": total or None, "next_offset": following if more else None,
        }

    # --- covers -----------------------------------------------------------

    def _remember_art(self, server, row):
        """A short key for a picture, so the app never handles its address."""
        link = _text(row, "albumArtURI")
        if not link:
            return None
        try:
            url = urljoin(server.control_url, link)
        except ValueError:
            return None
        key = hashlib.sha256(f"{server.address} {url}".encode()).hexdigest()[:32]
        with self._lock:
            self._art[key] = (server.address, url)
            self._art.move_to_end(key)
            while len(self._art) > MAX_ART_KNOWN:
                self._art.popitem(last=False)
        return key

    def art(self, key) -> tuple:
        """``(type, data)`` of a picture seen while browsing."""
        with self._lock:
            known = self._art.get(key)
        if known is None:
            raise DlnaNotFound("this picture is no longer known")
        status, _type, data = _fetch(
            *known, limit=MAX_ART, connections=self._connections,
        )
        for start, kind in ((b"\xff\xd8\xff", "image/jpeg"),
                            (b"\x89PNG\r\n\x1a\n", "image/png")):
            if status == 200 and data.startswith(start):
                return kind, data
        raise DlnaNotFound("the server has no usable picture")
