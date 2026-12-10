"""Passive listener for the observed 4-byte SR11 multicast announcement."""
import socket
import time
from .client import local_ipv4
GROUP = '224.0.0.255'
PORT = 12101
ANNOUNCEMENT = b"SR11"


def discover(timeout=15.0, interface='0.0.0.0'):
    if not 0 < timeout <= 60:
        raise ValueError('Timeout must be between 0 and 60 seconds')
    if interface != '0.0.0.0':
        interface = local_ipv4(interface)
    found = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', PORT))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton(interface))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sock.settimeout(max(0.001, deadline - time.monotonic()))
            try:
                data, address = sock.recvfrom(1024)
            except socket.timeout:
                break
            if data == ANNOUNCEMENT:
                try:
                    found.add(local_ipv4(address[0]))
                except ValueError:
                    continue
    return sorted(found)
