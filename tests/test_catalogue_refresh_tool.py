"""Offline tests for the supervised read-only catalogue refresh tool.

Every device interaction here is a loopback socket or an in-memory fake.  No
physical SR11 is contacted, no playback command is sent and no storage or
firmware operation occurs.
"""
import contextlib
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest import mock

try:
    from . import test_library_refresh as fixtures
except ImportError:  # discovered as a top-level module
    import test_library_refresh as fixtures

from tools import catalogue_refresh as tool
from tonearm.library_store import DeviceProfile, StorageGeneration
from tonearm.protocol import Frame, FrameDecoder


class CatalogueLoopbackServer:
    """Serve the expected read-only response sequence for one LocalSession."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.commands = []
        self.errors = []
        self.released = threading.Event()
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.server.settimeout(3)
        self.thread = threading.Thread(target=self._serve)
        self.thread.start()

    @property
    def port(self):
        return self.server.getsockname()[1]

    @staticmethod
    def _next(conn, decoder, pending):
        while not pending:
            data = conn.recv(4096)
            if not data:
                raise AssertionError("early EOF")
            pending.extend(decoder.feed(data))
        return pending.pop(0)

    def _serve(self):
        try:
            with self.server:
                with self.server.accept()[0] as conn:
                    conn.settimeout(3)
                    decoder = FrameDecoder()
                    pending = []
                    identity = self._next(conn, decoder, pending)
                    self.commands.append(identity.command)
                    conn.sendall(Frame("a599", b"0301").encode())
                    for expected, responses in self.steps:
                        frame = self._next(conn, decoder, pending)
                        self.commands.append(frame.command)
                        if frame != expected:
                            raise AssertionError(
                                f"unexpected frame {frame!r}; expected {expected!r}"
                            )
                        wire = b"".join(response.encode() for response in responses)
                        conn.sendall(wire[:3])
                        conn.sendall(wire[3:])
                    while conn.recv(4096):
                        pass
                    self.released.set()
        except BaseException as exc:  # surfaced by join()
            self.errors.append(exc)

    def join(self):
        self.thread.join(4)
        if self.thread.is_alive():
            raise AssertionError("loopback server still running")
        if self.errors:
            raise self.errors[0]


class FakeSession(fixtures.FakeBrowse):
    """In-memory LocalSession stand-in for late cancellation/failure tests."""

    identified = True
    identity = "a599000c0301"

    def __init__(self, data, **kwargs):
        super().__init__(data, **kwargs)
        self.frames_sent = 0
        self.stage = "not connected"
        self.closed = False
        self.graceful_releases = 0

    def __enter__(self):
        self.stage = "identified"
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def close_gracefully(self, timeout=5.0):
        self.graceful_releases += 1
        self.closed = True
        return {
            "graceful": True,
            "remote_eof": True,
            "timed_out": False,
            "waited_seconds": 0.0,
            "bytes_read": 0,
            "frames_observed": 0,
            "error": None,
        }


class CatalogueRefreshToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.output_dir = Path(self._tmp.name) / "private-library"
        self.device = DeviceProfile(
            profile_key="sr11-simulated-owner",
            host="127.0.0.1",
            port=12100,
            profile="sr11-readonly-catalogue-refresh",
        )
        self.storage = StorageGeneration(
            ordinal=3,
            label="simulated-udisk1",
            evidence="loopback simulated device",
            observed_at="2026-01-06T00:00:00+00:00",
        )

    def config(self, *, port=12100, overall_timeout=30.0):
        return tool.RefreshConfig(
            host="127.0.0.1",
            port=port,
            device=DeviceProfile(
                profile_key=self.device.profile_key,
                host="127.0.0.1",
                port=port,
                profile=self.device.profile,
            ),
            storage=self.storage,
            output_dir=self.output_dir,
            database_path=(
                self.output_dir
                / tool._database_name(self.device.profile_key)
            ),
            timeout=2.0,
            listing_deadline=30.0,
            overall_timeout=overall_timeout,
            page_delay=0.0,
        )

    def test_loopback_success_verifies_reopened_generation_and_read_only_commands(self):
        server = CatalogueLoopbackServer(
            fixtures.full_refresh_steps(fixtures.INITIAL_DATA),
        )
        lines = []
        runner = tool.CatalogueRefreshRunner(
            self.config(port=server.port), output=lines.append,
        )
        summary = runner.run()
        server.join()

        self.assertTrue(summary["success"])
        self.assertEqual(summary["state"], "complete")
        self.assertTrue(summary["published"])
        self.assertFalse(summary["unchanged"])
        self.assertTrue(summary["verified"])
        self.assertTrue(summary["incomplete"] is False)
        self.assertEqual(summary["counts"]["tracks"], 6)
        self.assertEqual(summary["counts"]["albums"], 5)
        self.assertEqual(summary["counts"]["artists"], 6)
        self.assertEqual(summary["counts"]["genres"], 3)
        self.assertEqual(summary["contexts_completed"], 18)
        self.assertIsNotNone(summary["generation_id"])
        self.assertEqual(
            summary["verification"]["generation"]["id"],
            summary["generation_id"],
        )
        self.assertTrue(summary["verification"]["checks"]["is_current"])
        self.assertEqual(summary["release"]["remote_eof"], True)
        self.assertEqual(summary["identity"], "a599000c0301")
        self.assertEqual(summary["connection_generation"], 1)
        self.assertTrue(Path(summary["database_path"]).is_file())
        self.assertTrue(any("progress:" in line for line in lines))

        # The loopback server observed every client frame.  Only identity and
        # catalogue listing commands were transmitted; no write was attempted.
        self.assertEqual(
            set(server.commands) - tool.READ_ONLY_CLIENT_COMMANDS, set(),
        )
        self.assertIn("0599", server.commands)
        for forbidden in ("0100", "0103", "0201", "0202", "0408", "0501"):
            self.assertNotIn(forbidden, server.commands)

    def test_late_cancellation_is_reported_without_publication(self):
        cancel = threading.Event()

        def on_call(label):
            if label == "genre_tracks:Rock":
                cancel.set()

        session = FakeSession(fixtures.INITIAL_DATA, on_call=on_call)
        summary = tool.CatalogueRefreshRunner(
            self.config(), session_factory=lambda: session,
            cancel_event=cancel, output=lambda _line: None,
        ).run()

        self.assertFalse(summary["success"])
        self.assertTrue(summary["cancellation_requested"])
        self.assertEqual(summary["state"], "cancelled")
        self.assertEqual(summary["outcome"], "cancelled")
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["failed_context"], "genre_tracks:Jazz")
        self.assertIn("genre_tracks:Rock", session.calls)
        self.assertNotIn("genre_tracks:Soundtrack", session.calls)
        self.assertFalse(summary["published"])
        self.assertIsNone(summary["generation_id"])
        self.assertIsNone(summary["verification"])
        self.assertEqual(session.graceful_releases, 1)
        self.assertTrue(session.closed)

    def test_late_failure_is_reported_without_publication(self):
        session = FakeSession(
            fixtures.INITIAL_DATA,
            failures={
                "genre_tracks:Soundtrack": TimeoutError("simulated timeout"),
            },
        )
        summary = tool.CatalogueRefreshRunner(
            self.config(), session_factory=lambda: session,
            output=lambda _line: None,
        ).run()

        self.assertFalse(summary["success"])
        self.assertFalse(summary["cancellation_requested"])
        self.assertEqual(summary["state"], "failed")
        self.assertEqual(summary["outcome"], "failed")
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["failed_context"], "genre_tracks:Soundtrack")
        self.assertIn("TimeoutError", summary["error"])
        self.assertFalse(summary["published"])
        self.assertIsNone(summary["generation_id"])
        self.assertIsNone(summary["verification"])
        self.assertEqual(session.graceful_releases, 1)

    def test_overall_timeout_cancels_without_publication(self):
        session = FakeSession(fixtures.INITIAL_DATA)
        summary = tool.CatalogueRefreshRunner(
            self.config(overall_timeout=0.0),
            session_factory=lambda: session,
            output=lambda _line: None,
        ).run()

        self.assertFalse(summary["success"])
        self.assertTrue(summary["timed_out"])
        self.assertFalse(summary["cancellation_requested"])
        self.assertEqual(summary["state"], "cancelled")
        self.assertEqual(summary["outcome"], "timed_out")
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["failed_context"], "all_songs")
        self.assertFalse(summary["published"])
        self.assertIsNone(summary["generation_id"])

    def test_failed_reopen_verification_is_never_reported_as_success(self):
        server = CatalogueLoopbackServer(
            fixtures.full_refresh_steps(fixtures.INITIAL_DATA),
        )
        with mock.patch.object(
            tool, "_verify_reopened",
            return_value={"ok": False, "checks": {}, "error": "simulated"},
        ):
            summary = tool.CatalogueRefreshRunner(
                self.config(port=server.port), output=lambda _line: None,
            ).run()
        server.join()

        self.assertFalse(summary["success"])
        self.assertTrue(summary["published"])
        self.assertEqual(summary["state"], "complete")
        self.assertEqual(summary["outcome"], "verification_failed")
        self.assertFalse(summary["verified"])

    def test_duplicate_display_names_preserve_incomplete_outcome(self):
        session = FakeSession(
            fixtures.with_duplicate(fixtures.INITIAL_DATA, "albums"),
        )
        summary = tool.CatalogueRefreshRunner(
            self.config(), session_factory=lambda: session,
            output=lambda _line: None,
        ).run()

        self.assertFalse(summary["success"])
        self.assertEqual(summary["state"], "ambiguous_display_names")
        self.assertEqual(summary["outcome"], "ambiguous_display_names")
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["failed_context"], "albums")
        self.assertEqual(summary["duplicate_names"], [["album", "First"]])
        self.assertIsNone(summary["generation_id"])

    def test_count_mismatch_preserves_incomplete_outcome(self):
        session = FakeSession(
            fixtures.with_empty_tracks(fixtures.CHANGED_DATA, "genre", "Metal"),
        )
        summary = tool.CatalogueRefreshRunner(
            self.config(), session_factory=lambda: session,
            output=lambda _line: None,
        ).run()

        self.assertFalse(summary["success"])
        self.assertEqual(summary["state"], "partial")
        self.assertEqual(summary["outcome"], "partial")
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["failed_context"], "genre_tracks:Metal")
        self.assertIsNone(summary["generation_id"])

    def test_non_ascii_genre_name_is_collected(self):
        # Offline synthetic test: the capture-backed Cyrillic genre is covered
        # by the exact-wire and loopback tests; this exercises broader Unicode.
        name = "\u30b8\u30e3\u30ba"
        data = fixtures.build_dataset(
            fixtures.INITIAL_TRACKS,
            fixtures.INITIAL_ALBUMS,
            fixtures.INITIAL_ARTISTS,
            fixtures.INITIAL_GENRES + (name,),
        )
        session = FakeSession(data)
        summary = tool.CatalogueRefreshRunner(
            self.config(), session_factory=lambda: session,
            output=lambda _line: None,
        ).run()

        self.assertTrue(summary["success"])
        self.assertEqual(summary["state"], "complete")
        self.assertTrue(summary["published"])
        self.assertFalse(summary["incomplete"])
        self.assertIn(f"genre_tracks:{name}", session.calls)
        self.assertIsNotNone(summary["generation_id"])

    def test_dry_run_validates_without_connecting_or_creating_paths(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = tool.main([
                "127.0.0.1",
                "--profile-key", "sr11-simulated-owner",
                "--storage-ordinal", "3",
                "--output-dir", str(self.output_dir),
                "--dry-run",
            ])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["allowed_client_commands"],
                         sorted(tool.READ_ONLY_CLIENT_COMMANDS))
        self.assertEqual(payload["max_connection_attempts"], 1)
        self.assertTrue(payload["no_playback_writes"])
        self.assertTrue(payload["no_storage_initialisation"])
        self.assertTrue(payload["no_settings_request"])
        self.assertTrue(payload["no_coordinator"])
        self.assertTrue(payload["no_durable_journal"])
        self.assertEqual(
            Path(payload["database_path"]),
            (self.output_dir / tool._database_name(
                "sr11-simulated-owner",
            )).resolve(),
        )
        self.assertFalse(self.output_dir.exists())
        self.assertFalse(Path(payload["database_path"]).exists())

    def test_dry_run_rejects_public_address_and_repository_output(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            rc = tool.main([
                "8.8.8.8",
                "--profile-key", "sr11-simulated-owner",
                "--storage-ordinal", "3",
                "--output-dir", str(self.output_dir),
                "--dry-run",
            ])
        self.assertEqual(rc, 2)
        self.assertIn("local IPv4", out.getvalue())

        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            rc = tool.main([
                "127.0.0.1",
                "--profile-key", "sr11-simulated-owner",
                "--storage-ordinal", "3",
                "--output-dir", str(tool.ROOT / "private-library"),
                "--dry-run",
            ])
        self.assertEqual(rc, 2)
        self.assertIn("inside the repository", out.getvalue())

    def test_tool_exposes_only_read_only_browse_methods(self):
        session = FakeSession(fixtures.INITIAL_DATA)
        view = tool.ReadOnlyBrowseView(session)
        for name in ("all_songs", "albums", "artist_list", "genres",
                     "album_tracks", "artist_tracks", "genre_tracks"):
            self.assertTrue(callable(getattr(view, name)))
        for name in ("control", "toggle", "next_track", "previous_track",
                     "seek", "ensure_ready", "settings", "storage", "play"):
            self.assertFalse(hasattr(view, name))


if __name__ == "__main__":
    unittest.main()
