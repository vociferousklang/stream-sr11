"""A pretend DLNA music server on this Mac, holding an invented library, and a
pretend SR11 in DLNA mode that plays from it without a sound.

They answer over the loopback address only, so finding, browsing and playing
can be tested without installing or owning anything.  Run it by hand to try the app's
DLNA page:

    python3 -B -m tests.fake_dlna --albums 40
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
import struct
import threading
import time
import zlib
from urllib.parse import quote
from xml.sax.saxutils import escape, quoteattr

from streamsr11.dlna import GROUP, PORT, SERVER_TYPE, DlnaError, parse_dlna_xml
from streamsr11.dlna_player import PLAYER_TYPE


def picture(colour, size=240):
    """A one-colour PNG."""
    def chunk(name, data):
        return (struct.pack(">I", len(data)) + name + data
                + struct.pack(">I", zlib.crc32(name + data)))
    rows = (b"\0" + bytes(colour) * size) * size
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def invented_lists(albums=6, songs=10):
    """Every list by its ID, as (tag, id, title, class, details) rows."""
    music = "object.container"
    lists = {
        "0": [("container", "music", "Music", f"{music}.storageFolder", {}),
              ("container", "photos", "Photos", f"{music}.storageFolder", {})],
        "music": [
            ("container", "artists", "Artists", f"{music}.storageFolder", {}),
            ("container", "albums", "Albums", f"{music}.storageFolder", {}),
            ("container", "songs", "All Songs", f"{music}.storageFolder", {}),
        ],
        "photos": [("item", "photo1", "Holiday",
                    "object.item.imageItem.photo", {"mime": "image/jpeg"})],
        "artists": [], "albums": [], "songs": [],
    }
    for index in range(albums):
        artist = f"Artist {index // 2 + 1:02d}"
        artist_id, album_id = f"artist/{index // 2}", f"album & {index}"
        album = f"Album {index + 1:02d} <Live>" if index == 1 else f"Album {index + 1:02d}"
        row = ("container", album_id, album, f"{music}.album.musicAlbum",
               {"artist": artist, "art": index})
        lists["albums"].append(row)
        if artist_id not in lists:
            lists[artist_id] = []
            lists["artists"].append(
                ("container", artist_id, artist, f"{music}.person.musicArtist", {}))
        lists[artist_id].append(row)
        lists[album_id] = [
            ("item", f"song {index}-{number}", f"Song {number + 1:02d}",
             "object.item.audioItem.musicTrack",
             {"artist": artist, "album": album, "number": number + 1,
              "mime": "audio/flac", "art": index,
              "seconds": 180 + 5 * number})
            for number in range(songs)
        ]
        lists["songs"] += lists[album_id]
    return lists


class _SoapHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or "Transfer-Encoding" in self.headers:
                raise ValueError
            length = int(lengths[0])
            if not 0 < length <= 1_048_576:
                raise ValueError
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError
            self._post(body)
        except (DlnaError, ValueError, IndexError, KeyError):
            self.send_error(400, "Invalid SOAP request")


class _Device:
    """Something that answers searches and requests inside this Mac."""

    def _open(self, handler, device_type):
        self._stop = threading.Event()
        self._device_type = device_type
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.address = f"http://127.0.0.1:{self._http.server_port}"
        self._threads = [
            threading.Thread(target=self._http.serve_forever, args=(0.05,)),
            threading.Thread(target=self._answer_searches),
        ]
        self._searches = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._searches.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._searches.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self._searches.bind((GROUP, self.search_port))
        # Only searches sent inside this Mac are heard.
        self._searches.setsockopt(
            socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
            socket.inet_aton(GROUP) + socket.inet_aton("127.0.0.1"))
        self._searches.settimeout(0.05)
        for thread in self._threads:
            thread.start()

    def __exit__(self, *_exc):
        self._stop.set()
        self._http.shutdown()
        for thread in self._threads:
            thread.join()
        self._http.server_close()
        self._searches.close()

    def _answer_searches(self):
        while not self._stop.is_set():
            try:
                data, sender = self._searches.recvfrom(4096)
            except OSError:
                continue
            if (sender[0] == "127.0.0.1" and data.startswith(b"M-SEARCH")
                    and self._device_type.encode() in data):
                # macOS cannot use the multicast destination as a unicast source.
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reply:
                    reply.bind(("127.0.0.1", 0))
                    reply.sendto(
                        f"HTTP/1.1 200 OK\r\nST: {self._device_type}\r\nEXT:\r\n"
                        f"LOCATION: {self.address}/description.xml\r\n\r\n".encode(),
                        sender)


class FakeDlnaServer(_Device):
    """``answer`` replaces every browse answer, to try out bad ones."""

    def __init__(self, albums=6, *, songs=10, name="Pretend Music Server",
                 search_port=PORT, count_total=True, answer=None):
        self.lists = invented_lists(albums, songs)
        self.name = name
        self.search_port = search_port
        self.count_total = count_total
        self.answer = answer
        self.requests = []

    def __enter__(self):
        fake = self

        class Handler(_SoapHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                fake.requests.append(("GET", self.path))
                if self.path == "/description.xml":
                    self._send(200, "text/xml", fake.description())
                elif match := re.fullmatch(r"/art/(\d+)\.png", self.path):
                    shade = int(match[1]) * 47
                    self._send(200, "image/png", picture(
                        (60 + shade % 140, 70 + shade * 3 % 120, 90 + shade * 7 % 130)))
                elif self.path == "/moved":
                    self.send_response(302)
                    self.send_header("Location", "/description.xml")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send(404, "text/plain", b"")

            def _post(self, body):
                fake.requests.append(("POST", self.headers["SOAPAction"]))
                self._send(*fake.browse(body))

            def _send(self, status, kind, data):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._open(Handler, SERVER_TYPE)
        return self

    def description(self):
        return (
            '<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0">'
            f"<device><deviceType>{SERVER_TYPE}</deviceType>"
            f"<friendlyName>{escape(self.name)}</friendlyName>"
            "<modelName>Pretend</modelName><UDN>uuid:pretend</UDN><serviceList>"
            "<service><serviceType>urn:schemas-upnp-org:service:ConnectionManager:1"
            "</serviceType><controlURL>/connections</controlURL></service>"
            "<service><serviceType>urn:schemas-upnp-org:service:ContentDirectory:1"
            "</serviceType><controlURL>/control</controlURL></service>"
            "</serviceList></device></root>"
        ).encode()

    def browse(self, body):
        if self.answer is not None:
            return self.answer
        asked = {element.tag: element.text or ""
                 for element in parse_dlna_xml(body).iter()}
        rows = self.lists.get(asked["ObjectID"])
        if rows is None:
            return 500, "text/xml", b"<fault/>"
        start, count = int(asked["StartingIndex"]), int(asked["RequestedCount"])
        page = rows[start:start + count]
        didl = (
            '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            + "".join(self._row(*row) for row in page) + "</DIDL-Lite>"
        )
        total = len(rows) if self.count_total else 0
        return 200, "text/xml", (
            '<?xml version="1.0"?><s:Envelope '
            'xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
            '<u:BrowseResponse xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">'
            f"<Result>{escape(didl)}</Result><NumberReturned>{len(page)}"
            f"</NumberReturned><TotalMatches>{total}</TotalMatches>"
            "</u:BrowseResponse></s:Body></s:Envelope>"
        ).encode()

    def _row(self, tag, object_id, title, kind, details):
        parts = [f"<dc:title>{escape(title)}</dc:title>",
                 f"<upnp:class>{kind}</upnp:class>"]
        if "artist" in details:
            parts.append(f"<upnp:artist>{escape(details['artist'])}</upnp:artist>")
        if "album" in details:
            parts.append(f"<upnp:album>{escape(details['album'])}</upnp:album>")
        if "number" in details:
            parts.append("<upnp:originalTrackNumber>"
                         f"{details['number']}</upnp:originalTrackNumber>")
        if "art" in details:
            parts.append(f"<upnp:albumArtURI>{self.address}/art/"
                         f"{details['art']}.png</upnp:albumArtURI>")
        extra = ""
        if tag == "container":
            extra = f' childCount="{len(self.lists[object_id])}"'
        else:
            seconds = details.get("seconds", 0)
            parts.append(
                f'<res protocolInfo="http-get:*:{details["mime"]}:*" '
                f'duration="0:{seconds // 60:02d}:{seconds % 60:02d}.500" '
                'sampleFrequency="96000" bitsPerSample="24">'
                f"{self.address}/file/{quote(object_id)}?a=1&amp;b=2</res>")
        return (f"<{tag} id={quoteattr(object_id)} parentID=\"0\" restricted=\"1\""
                f"{extra}>{''.join(parts)}</{tag}>")


class FakePlayer(_Device):
    """Behaves as the real SR11 did when its DLNA mode was tried out.

    It says PLAYING before it has opened a song, goes on to the next song by
    itself, and then still reports the old position for a moment.  While it is
    opening a song or paused, it accepts another one and reports its address,
    but goes on with the old one.  Told the next song while it is opening one, it
    reports that next song although it plays the right one.  A Stop while paused leaves it stuck.
    """

    OPENING = 0.3

    def __init__(self, *, model="FiiO SR11", search_port=PORT, takes_next=True):
        self.model = model
        self.search_port = search_port
        self.takes_next = takes_next
        self.unplayable = set()  # words in the addresses of broken songs
        self.silent = False      # does not answer at all
        self.actions = []        # commands, not questions
        self._lock = threading.Lock()
        self._uri = self._next = ""
        self._seconds = 0.0
        self._state = "NO_MEDIA_PRESENT"
        self._position, self._since = 0.0, None
        self._old_until = 0.0
        self._open_at = 0.0
        self._heard = ""
        self.stuck = False
        self._old = self._old_seconds = 0.0

    def __enter__(self):
        fake = self

        class Handler(_SoapHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self._send(200, fake.description())

            def _post(self, body):
                if fake.silent or fake.stuck:
                    self.connection.close()
                    return
                self._send(*fake.answer(body))

            def _send(self, status, data):
                self.send_response(status)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._open(Handler, PLAYER_TYPE)
        return self

    def description(self):
        return (
            '<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0">'
            f"<device><deviceType>{PLAYER_TYPE}</deviceType>"
            f"<friendlyName>{escape(self.model)}</friendlyName>"
            f"<modelName>{escape(self.model)}</modelName><UDN>uuid:player</UDN>"
            "<serviceList><service><serviceType>"
            "urn:schemas-upnp-org:service:AVTransport:1</serviceType>"
            "<controlURL>/transport</controlURL></service></serviceList>"
            "</device></root>"
        ).encode()

    # --- what a person or another app could do ---

    @property
    def uri(self):
        with self._lock:
            self._catch_up()
            return self._uri

    @property
    def heard(self):
        """The song that really plays, whatever is reported."""
        with self._lock:
            self._catch_up()
            return self._heard

    @property
    def next_uri(self):
        with self._lock:
            return self._next

    @property
    def state(self):
        with self._lock:
            self._catch_up()
            return self._state

    def stop(self):
        with self._lock:
            self._halt("STOPPED")

    def play_something_else(self):
        with self._lock:
            self._uri, self._next, self._seconds = "http://127.0.0.1/other", "", 100
            self._heard = self._uri
            self._run()

    def jump_near_end(self, left=0.3):
        with self._lock:
            self._position, self._since = self._seconds - left, time.monotonic()

    # --- how it plays ---

    def _run(self, position=0.0):
        self._state, self._position = "PLAYING", position
        self._since = self._open_at = time.monotonic() + self.OPENING

    def _halt(self, state):
        self._state, self._position, self._since = state, 0.0, None

    def _now(self):
        if self._since is None:
            return self._position
        return self._position + max(0.0, time.monotonic() - self._since)

    def _catch_up(self):
        if self._state != "PLAYING":
            return
        if any(word in self._uri for word in self.unplayable):
            self._halt("STOPPED")
        elif self._now() >= self._seconds:
            if self._next:
                self._uri, self._next = self._next, ""
                self._heard = self._uri
                self._seconds = self._old_seconds = self._next_seconds
                self._run()
                self._old_until = time.monotonic() + 0.3
                self._old = self._seconds + 900
            else:
                self._halt("STOPPED")

    def answer(self, body):
        root = parse_dlna_xml(body)
        request = root[0][0]
        action = request.tag.rpartition("}")[2]
        asked = {child.tag: child.text or "" for child in request}
        with self._lock:
            self._catch_up()
            fields = None if self.stuck else self._do(action, asked)
        if fields is None:
            return 500, b"<fault/>"
        return 200, (
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
            f'<s:Body><u:{action}Response '
            'xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
            + "".join(f"<{name}>{escape(value)}</{name}>"
                      for name, value in fields.items())
            + f"</u:{action}Response></s:Body></s:Envelope>"
        ).encode()

    def _do(self, action, asked):
        if action == "GetTransportInfo":
            return {"CurrentTransportState": self._state}
        if action == "GetPositionInfo":
            old = time.monotonic() < self._old_until
            return {"TrackURI": self._uri,
                    "TrackDuration": clock(self._old_seconds if old else self._seconds),
                    "RelTime": clock(self._old if old else self._now())}
        # Validate embedded XML before mutating playback state.
        if action == "SetAVTransportURI":
            duration = seconds(asked["CurrentURIMetaData"])
        elif action == "SetNextAVTransportURI" and self.takes_next and asked["NextURI"]:
            duration = seconds(asked["NextURIMetaData"])
        self.actions.append(action)
        if action == "SetAVTransportURI":
            self._uri, self._next = asked["CurrentURI"], ""
            if self._state == "PAUSED_PLAYBACK" or (
                    self._state == "PLAYING" and time.monotonic() < self._open_at):
                return {}
            self._old, self._old_seconds = self._now(), self._seconds
            self._old_until = time.monotonic() + (
                self.OPENING if self._state == "PLAYING" else 0.0)
            self._heard = self._uri
            self._seconds = duration
            # As seen on the SR11, a playing one goes on with the new song.
            self._run() if self._state == "PLAYING" else self._halt("STOPPED")
        elif action == "SetNextAVTransportURI":
            if not self.takes_next:
                return None
            self._next = asked["NextURI"]
            if self._next:
                self._next_seconds = duration
                if self._state == "PLAYING" and time.monotonic() < self._open_at:
                    self._uri, self._next = self._next, ""
        elif action == "Play":
            if self._state != "PLAYING":
                self._run(self._position)
        elif action == "Pause":
            if self._state != "PLAYING":
                return None
            self._state, self._position, self._since = (
                "PAUSED_PLAYBACK", self._now(), None)
        elif action == "Stop":
            if self._state == "NO_MEDIA_PRESENT":
                return None
            if self._state == "PAUSED_PLAYBACK" or time.monotonic() < self._open_at:
                self.stuck = True
            self._halt("STOPPED")
        elif action == "Seek":
            hours, minutes, rest = asked["Target"].split(":")
            self._position = int(hours) * 3600 + int(minutes) * 60 + int(rest)
            if self._since is not None:
                self._since = self._open_at = time.monotonic() + self.OPENING
        else:
            return None
        return {}


def clock(value):
    value = int(value)
    return f"{value // 3600}:{value // 60 % 60:02d}:{value % 60:02d}"


def seconds(metadata):
    """The song's length, from the details sent along with its address."""
    for element in parse_dlna_xml(metadata).iter():
        if length := element.get("duration"):
            hours, minutes, rest = length.split(":")
            return int(hours) * 3600 + int(minutes) * 60 + float(rest)
    return 180.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--albums", type=int, default=40)
    args = parser.parse_args()
    with FakeDlnaServer(args.albums) as fake, FakePlayer() as player:
        print(f"Pretend DLNA server at {fake.address}", flush=True)
        print(f"Pretend SR11 in DLNA mode at {player.address}", flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
