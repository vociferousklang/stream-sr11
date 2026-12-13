"""Finding an SR11 by listening. Everything stays inside this Mac."""
import socket
import threading
import time
import unittest
from unittest import mock

from tests.fake_sr11 import announce
from streamsr11 import discovery
from streamsr11.discovery import DeviceFinder, FinderBusy, discover


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.stop = threading.Event()

    def announce(self):
        thread = threading.Thread(
            target=announce, args=(self.stop,),
            kwargs={"port": self.port, "every": 0.05},
        )
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.stop.set)

    def test_finds_an_announcement_and_stops_early(self):
        self.announce()
        started = time.monotonic()
        found = DeviceFinder(
            port=self.port, timeout=10, extra_seconds=0.2,
        ).find()
        self.assertEqual(found, {"addresses": ["127.0.0.1"], "problem": None})
        self.assertLess(time.monotonic() - started, 5)

    def test_listens_again_after_hearing_nothing(self):
        """The first attempt is deaf while macOS asks for permission."""
        with mock.patch.object(
            discovery, "discover", side_effect=[[], ["192.168.1.50"]],
        ) as listen:
            found = DeviceFinder(port=self.port).find()
        self.assertEqual(found["addresses"], ["192.168.1.50"])
        self.assertEqual(listen.call_count, 2)

    def test_closing_ends_the_search(self):
        finder = DeviceFinder(port=self.port)
        timer = threading.Timer(0.2, finder.close)
        timer.start()
        self.addCleanup(timer.join)
        started = time.monotonic()
        self.assertEqual(finder.find()["addresses"], [])
        self.assertLess(time.monotonic() - started, 3)

    def test_nothing_heard(self):
        self.assertEqual(
            DeviceFinder(port=self.port, timeout=0.2).find(),
            {"addresses": [], "problem": None},
        )

    def test_other_messages_are_ignored(self):
        with mock.patch("tests.fake_sr11.ANNOUNCEMENT", b"SR11X"):
            self.announce()
            self.assertEqual(discover(0.4, port=self.port), [])

    def test_no_network(self):
        with mock.patch.object(discovery, "_join", return_value=False):
            found = DeviceFinder(port=self.port, timeout=0.2).find()
        self.assertEqual(found["addresses"], [])
        self.assertIn("no network", found["problem"])

    def test_one_search_at_a_time(self):
        finder = DeviceFinder(port=self.port, timeout=1)
        thread = threading.Thread(target=finder.find)
        thread.start()
        time.sleep(0.2)
        with self.assertRaises(FinderBusy):
            finder.find()
        thread.join()
        self.assertEqual(finder.find()["addresses"], [])


if __name__ == "__main__":
    unittest.main()
