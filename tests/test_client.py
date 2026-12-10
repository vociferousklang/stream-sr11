import socket
import threading
import unittest
from streamsr11.client import identify, local_ipv4


class ClientTests(unittest.TestCase):
    def exchange(self, response):
        received = []
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            server.settimeout(3)
            def serve():
                with server.accept()[0] as conn:
                    conn.settimeout(3)
                    data = b''
                    while len(data) < 12:
                        part = conn.recv(12 - len(data))
                        if not part:
                            break
                        data += part
                    received.append(data)
                    for chunk in response:
                        conn.sendall(chunk)
                    # Client must close without sending further commands.
                    received.append(conn.recv(4096))
            thread = threading.Thread(target=serve)
            thread.start()
            try:
                result = identify('127.0.0.1', port=server.getsockname()[1], timeout=2)
            finally:
                thread.join(4)
            self.assertFalse(thread.is_alive())
            self.assertEqual(received, [b'0599000c0000', b''])
        return result

    def test_fragmented_identity(self):
        result = self.exchange([b'a5', b'99000c', b'0301'])
        self.assertTrue(result['matches_observed_sr11'])

    def test_other_frame_before_identity(self):
        result = self.exchange([b'a1030008a599000c0301'])
        self.assertEqual(result['other_frames'], [{'command': 'a103', 'payload_bytes': 0}])

    def test_identity_mismatch(self):
        result = self.exchange([b'a599000c9999'])
        self.assertFalse(result['matches_observed_sr11'])

    def test_nonlocal_rejected(self):
        with self.assertRaises(ValueError):
            local_ipv4('8.8.8.8')
