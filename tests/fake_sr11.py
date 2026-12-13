"""A pretend SR11 on this Mac, holding an invented library.

It answers only the identity, drive and library listing requests, over the
loopback address, so scans can be tested without a real SR11.  Run it by hand
to try the app's Scan screen:

    python3 -B -m tests.fake_sr11 --songs 3000 --delay 0.02
"""
import argparse
import json
import socket
import socketserver
import threading
import time

from streamsr11.discovery import ANNOUNCEMENT, GROUP, PORT
from streamsr11.protocol import Frame, FrameDecoder


def announce(stop, *, port=PORT, every=2.0):
    """Announce a pretend SR11 from 127.0.0.1, to this Mac only."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                        socket.inet_aton("127.0.0.1"))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 0)
        while True:
            sock.sendto(ANNOUNCEMENT, (GROUP, port))
            if stop.wait(every):
                return


def invented_library(songs=60, *, repeated_album=False):
    """Tracks as (id, title, artist, album, genre)."""
    genres = ("Jazz", "Rock", "Folk", "Electronic", "Classical")
    tracks = []
    for index in range(songs):
        album = index // 12
        tracks.append((
            1000 + index, f"Song {index + 1:04d}", f"Artist {album // 2 + 1:03d}",
            f"Album {album + 1:03d}", genres[album % len(genres)],
        ))
    names = {
        kind: list(dict.fromkeys(track[column] for track in tracks))
        for kind, column in (("artist", 2), ("album", 3), ("genre", 4))
    }
    if repeated_album and names["album"]:
        names["album"].insert(1, names["album"][0])
    return tracks, names


class FakeSR11:
    """Serve one connection at a time, like the real one."""

    def __init__(self, songs=60, *, port=0, delay=0.0, repeated_album=False,
                 identity=b"0301", drive_ready=True, drop_after=None,
                 grow_after=None):
        self.tracks, self.names = invented_library(
            songs, repeated_album=repeated_album,
        )
        self.delay = delay
        self.identity = identity
        self.drive_ready = drive_ready
        # Command numbers are cumulative across reconnects.
        self.drop_points = drop_after if isinstance(drop_after, tuple) else (drop_after,)
        self.grow_after = grow_after
        self.commands = []
        self.open_connections = 0
        self.most_connections = 0
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                outer._serve(self.request)

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server(("127.0.0.1", port), Handler)
        self.port = self._server.server_address[1]

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def _serve(self, connection):
        self.open_connections += 1
        self.most_connections = max(self.most_connections, self.open_connections)
        decoder = FrameDecoder()
        try:
            while True:
                data = connection.recv(4096)
                if not data:
                    return
                for frame in decoder.feed(data):
                    self.commands.append(frame.command)
                    if len(self.commands) in self.drop_points:
                        return
                    if len(self.commands) == self.grow_after:
                        self.tracks.append((9999, "New", "Artist 001",
                                            "Album 001", "Jazz"))
                    if self.delay:
                        time.sleep(self.delay)
                    connection.sendall(self._answer(frame).encode())
        except OSError:
            pass
        finally:
            self.open_connections -= 1

    def _answer(self, frame):
        command, payload = frame.command, frame.payload
        reply = "a" + command[1:]
        if command == "0599":
            return Frame(reply, self.identity)
        if command == "0501":
            self.drive_ready = True
            return Frame(reply, b'{"mode": 1}')
        offset = int(payload[:4], 16)
        name = payload[4:].decode("utf-8")
        visible = self.tracks if self.drive_ready else []
        if command == "0408":
            rows = [{"fileName": "udisk1", "filePath": "/tmp/udisk1",
                     "isDir": True}] if self.drive_ready else []
        elif command == "0401":
            rows = [self._row(track) for track in visible]
        elif command in ("0402", "0403", "0404"):
            kind, column = {
                "0402": ("artist", 2), "0403": ("album", 3), "0404": ("genre", 4),
            }[command]
            rows = [
                {"name": entry,
                 "count": sum(track[column] == entry for track in visible)}
                for entry in self.names[kind]
            ] if visible else []
        elif command in ("0412", "0413", "0414"):
            column = {"0412": 2, "0413": 3, "0414": 4}[command]
            rows = [self._row(track) for track in visible
                    if track[column] == name]
        else:
            raise AssertionError(f"a scan must never send {command}")
        page = rows[offset:offset + 6]
        return Frame(reply, f"{len(rows):04x}".encode() + json.dumps(page).encode())

    @staticmethod
    def _row(track):
        return {"id": track[0], "title": track[1], "artist": track[2]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--songs", type=int, default=600)
    parser.add_argument("--port", type=int, default=12100)
    parser.add_argument("--delay", type=float, default=0.02)
    parser.add_argument("--repeated-album", action="store_true")
    args = parser.parse_args()
    with FakeSR11(args.songs, port=args.port, delay=args.delay,
                  repeated_album=args.repeated_album):
        print(f"Pretend SR11 at 127.0.0.1:{args.port}", flush=True)
        announce(threading.Event())


if __name__ == "__main__":
    main()
