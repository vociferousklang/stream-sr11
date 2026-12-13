"""Passive listener for the observed 4-byte SR11 multicast announcement.

Nothing is sent to the SR11.  An idle SR11 announces itself about every two
seconds; it was silent while an app was connected to it.
"""
import socket
import struct
import threading
import time
from .client import local_ipv4
GROUP = '224.0.0.255'
PORT = 12101
ANNOUNCEMENT = b"SR11"

# macOS's option for joining on one network by its index. Python does not name
# it, and IP_ADD_MEMBERSHIP always picks the default network.
MCAST_JOIN_GROUP = 80

# After the first SR11, listen a little longer in case there is another one.
EXTRA_SECONDS = 3.0


def _join(sock, interface):
    """Listen on every network of this Mac; True if at least one worked.

    With a VPN the default network is often not the home network, so relying
    on it would miss the SR11.
    """
    group = socket.inet_aton(GROUP)
    if interface != '0.0.0.0':
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group + socket.inet_aton(interface))
        return True
    joined = False
    for index, _name in socket.if_nameindex():
        try:
            sock.setsockopt(
                socket.IPPROTO_IP, MCAST_JOIN_GROUP,
                # struct group_req: the network's index, then the group as a
                # sockaddr_in padded to sockaddr_storage.
                struct.pack('=IBBH4s120x', index, 16, socket.AF_INET, 0, group),
            )
            joined = True
        except OSError:
            continue  # no IPv4 address, or no multicast, on this one
    return joined


def discover(timeout=15.0, interface='0.0.0.0', *, port=PORT,
             extra_seconds=None, cancel=None):
    """Return the addresses heard, sorted.

    With ``extra_seconds`` listening ends that long after the first SR11
    instead of always lasting ``timeout``.  Setting the ``cancel`` event ends
    it within about a quarter of a second.
    """
    if not 0 < timeout <= 60:
        raise ValueError('Timeout must be between 0 and 60 seconds')
    if interface != '0.0.0.0':
        interface = local_ipv4(interface)
    found = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Listen for group announcements, not unicast traffic to this port.
        sock.bind((GROUP, port))
        if not _join(sock, interface):
            raise OSError('no network to listen on')
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            if cancel is not None and cancel.is_set():
                break
            sock.settimeout(left if cancel is None else min(left, 0.25))
            try:
                data, address = sock.recvfrom(1024)
            except socket.timeout:
                continue
            if data != ANNOUNCEMENT:
                continue
            try:
                heard = local_ipv4(address[0])
            except ValueError:
                continue
            if not found and extra_seconds is not None:
                deadline = min(deadline, time.monotonic() + extra_seconds)
            found.add(heard)
    return sorted(found)


class FinderBusy(RuntimeError):
    """A search is already running."""


class DeviceFinder:
    """Look for SR11s for the app, one search at a time.

    macOS holds announcements back until the person has allowed Stream SR11 to use
    the local network, which happens during the very first search.  So a search
    listens afresh every ``attempt`` seconds, up to ``timeout`` in all.
    """

    def __init__(self, *, port=PORT, timeout=30.0, attempt=5.0,
                 extra_seconds=EXTRA_SECONDS):
        self._port = port
        self._timeout = timeout
        self._attempt = attempt
        self._extra_seconds = extra_seconds
        self._lock = threading.Lock()
        self._closed = threading.Event()

    def close(self) -> None:
        """End a running search, so that quitting does not wait for it."""
        self._closed.set()

    def find(self) -> dict:
        if not self._lock.acquire(blocking=False):
            raise FinderBusy("Stream SR11 is already looking for your SR11")
        try:
            deadline = time.monotonic() + self._timeout
            addresses = []
            while (not addresses and not self._closed.is_set()
                   and (left := deadline - time.monotonic()) > 0):
                addresses = discover(
                    min(left, self._attempt), port=self._port,
                    extra_seconds=self._extra_seconds, cancel=self._closed,
                )
            return {"addresses": addresses, "problem": None}
        except OSError as exc:
            # No network, or another program holds the port for itself.
            return {"addresses": [], "problem": f"{type(exc).__name__}: {exc}"}
        finally:
            self._lock.release()
