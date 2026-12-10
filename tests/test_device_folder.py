"""Offline tests for the per-SR11 folder and the first journal."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from tonearm.device_folder import (
    DeviceFolder,
    DeviceFolderError,
    JournalLostError,
)
from tonearm.persistence import DurableUncertaintyStore, PersistenceError

ROOT = Path(__file__).resolve().parents[1]


class DeviceFolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.devices = Path(temporary.name) / "Devices"
        self.folder = DeviceFolder.for_device("sr11", self.devices)

    def revision(self):
        with DurableUncertaintyStore(self.folder.journal, scope="sr11") as store:
            return store.revision

    def test_default_location_is_this_apps_own_folder(self):
        root = DeviceFolder.for_device().root
        self.assertEqual(
            root.relative_to(Path.home()).parts,
            ("Library", "Application Support", "Tonearm for SR11",
             "Devices", "sr11"),
        )

    def test_device_id_cannot_leave_the_devices_folder(self):
        for bad in ("", "..", "../other", "a/b", "/tmp", ".hidden", "a\n", 3):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                DeviceFolder.for_device(bad, self.devices)

    def test_new_device_gets_a_private_usable_journal(self):
        path = self.folder.ensure_journal(scope="sr11")
        self.assertEqual(stat.S_IMODE(self.folder.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertGreaterEqual(self.revision(), 1)

    def test_existing_journal_is_never_replaced(self):
        self.folder.ensure_journal(scope="sr11")
        before = self.folder.journal.read_bytes()
        self.folder.ensure_journal(scope="sr11")
        self.assertEqual(self.folder.journal.read_bytes(), before)

    def test_lost_journal_is_reported_not_recreated(self):
        self.folder.ensure_journal(scope="sr11")
        self.folder.journal.unlink()
        with self.assertRaises(JournalLostError):
            self.folder.ensure_journal(scope="sr11")
        self.assertFalse(self.folder.journal.exists())

    def test_unreadable_marker_is_not_taken_for_a_new_device(self):
        self.folder.ensure()
        self.folder.marker.write_text("{")
        with self.assertRaises(DeviceFolderError):
            self.folder.ensure_journal(scope="sr11")
        self.assertFalse(self.folder.journal.exists())

    def test_stop_before_the_marker_is_healed_by_the_next_start(self):
        self.folder.ensure_journal(scope="sr11")
        self.folder.marker.unlink()
        self.folder.ensure_journal(scope="sr11")
        self.folder.journal.unlink()
        with self.assertRaises(JournalLostError):
            self.folder.ensure_journal(scope="sr11")

    def test_damaged_journal_is_left_alone(self):
        self.folder.ensure_journal(scope="sr11")
        self.folder.journal.write_text("damaged")
        self.folder.ensure_journal(scope="sr11")
        self.assertEqual(self.folder.journal.read_text(), "damaged")
        with self.assertRaises(PersistenceError):
            self.revision()

    def test_another_apps_journal_is_refused(self):
        self.folder.ensure_journal(scope="sr11")
        document = json.loads(self.folder.journal.read_text())
        document["kind"] = "another-app-uncertainty-journal"
        self.folder.journal.write_text(json.dumps(document))
        with self.assertRaises(PersistenceError):
            self.revision()


class NewUserBackendTests(unittest.TestCase):
    """The helper must start for someone who has nothing set up."""

    def test_starts_empty_and_writes_only_private_files_in_its_folder(self):
        with tempfile.TemporaryDirectory() as home:
            environment = {
                "PATH": os.environ.get("PATH", ""), "HOME": home,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "tools/macos_backend.py")],
                env=environment, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                handshake = json.loads(process.stdout.readline())
                self.assertFalse(handshake["host_configured"])

                def call(method, path):
                    connection = HTTPConnection(
                        "127.0.0.1", handshake["port"], timeout=5,
                    )
                    try:
                        connection.request(
                            method, path,
                            body=b"{}" if method == "POST" else None,
                            headers={
                                "Authorization": f"Bearer {handshake['token']}",
                                "Content-Type": "application/json",
                            },
                        )
                        response = connection.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        connection.close()

                status, health = call("GET", "/v1/local/health")
                self.assertEqual(status, 200)
                self.assertTrue(health["library_missing"])
                status, body = call("POST", "/v1/service/start")
                self.assertEqual(status, 422)
                self.assertIn("address in Settings", body["message"])
            finally:
                process.stdin.close()
                process.wait(timeout=15)
                process.stdout.close()
                process.stderr.close()
            self.assertEqual(process.returncode, 0)
            folder = (
                Path(home) / "Library" / "Application Support"
                / "Tonearm for SR11" / "Devices" / "sr11"
            )
            files = [p for p in Path(home).rglob("*") if p.is_file()]
            self.assertTrue(files)
            for path in files:
                self.assertEqual(path.parent, folder, path)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
            # No playback was asked for, so no safety record was started.
            self.assertFalse((folder / "journal.json").exists())


if __name__ == "__main__":
    unittest.main()
