"""Minimal read-only identity exchange. No playback or speculative commands."""
import ipaddress
import socket
import time
from .rust_decoder import new_decoder
from .protocol import IDENTIFY, OBSERVED_SR11_IDENTITY

TCP_PORT = 12100
_LOCAL = tuple(ipaddress.IPv4Network(n) for n in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '127.0.0.0/8'))


def local_ipv4(host):
    ip = ipaddress.IPv4Address(host)
    if not any(ip in network for network in _LOCAL):
        raise ValueError('Only an explicit local IPv4 address is allowed')
    return str(ip)


def identify(host, *, timeout=5.0, port=TCP_PORT):
    """Send exactly the observed identity request; close on response/error.

    An exact identity match is reported separately from a different response.
    This does not establish authentication or validate the full handshake.
    """
    host = local_ipv4(host)
    if not 0 < timeout <= 60:
        raise ValueError('Timeout must be between 0 and 60 seconds')
    deadline = time.monotonic() + timeout
    decoder = new_decoder()
    observed = []
    with socket.create_connection((host, port), timeout=timeout) as sock:
        def remaining():
            t = deadline - time.monotonic()
            if t <= 0:
                raise TimeoutError('Identity exchange timed out')
            return t
        sock.settimeout(remaining())
        sock.sendall(IDENTIFY.encode())
        while True:
            sock.settimeout(remaining())
            data = sock.recv(4096)
            if not data:
                decoder.finish()
                raise ConnectionError('Device closed before identity response')
            for frame in decoder.feed(data):
                if frame.command.lower() == 'a599':
                    return {'host': host, 'port': port,
                            'request_ascii': IDENTIFY.encode().decode('ascii'),
                            'response_hex': frame.encode().hex(),
                            'matches_observed_sr11': frame == OBSERVED_SR11_IDENTITY,
                            'other_frames': observed}
                # No private song metadata is included in the diagnostic output.
                if len(observed) < 32:
                    observed.append({'command': frame.command, 'payload_bytes': len(frame.payload)})
