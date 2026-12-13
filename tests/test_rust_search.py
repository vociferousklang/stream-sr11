"""Offline comparison of complete search responses, including the generation lifecycle."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamsr11 import rust_search
from streamsr11.cached_library import CachedLibrary, SEARCH_SCOPES
from streamsr11.library_engine import MusicLibrary
from tests.test_cached_library import _snapshot


def publish(path, albums):
    writer = MusicLibrary(path)
    try:
        writer.import_catalogue(_snapshot(albums))
    finally:
        writer.close()


class NativeSearchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "catalogue.sqlite"
        publish(self.path, [
            ("The Blue", [("Jóga", "Fjörd", {"genre": "Jazz"}),
                          ("The Blue", "Fjörd", {"genre": "Jazz"})]),
            ("Bright Lights", [("Blue", "AC/DC", {}), ("Blue", "John Thornley", {}),
                               ("Don’t Stop", "Giles Marsh", {})]),
            ("R.E.M.", [("The Beatles", "MØ", {}), ("Blue", "Straße", {})]),
            ("艺术", [("!!!", "未知艺术家", {}), ("Simon & Garfunkel", "MØ", {})]),
        ])
        self.control = CachedLibrary(self.path, profile_key="mac-profile")
        self.addCleanup(self.control.close)
        self.native = CachedLibrary(self.path, profile_key="mac-profile", rust_search=True)
        self.addCleanup(self.native.close)

    def test_missing_helper_falls_back_once(self):
        with patch.object(rust_search, "DEVELOPMENT", self.path.parent / "absent"), \
                self.assertLogs("streamsr11.cached_library", level="WARNING") as log:
            for q in ["joga", "blue"]:
                self.assertEqual(self.control.search(q), self.native.search(q))
        self.assertEqual(len(log.output), 1)
        self.assertFalse(self.native._rust_search)

    def require_binary(self):
        if not rust_search.DEVELOPMENT.is_file():
            self.skipTest("Build rust/search in release mode first")

    def test_full_responses(self):
        self.require_binary()
        queries = ["blue", "Blue", "!!!", "joga", "fjord", "acdc", "ac/dc", "AC DC",
                   "art", "艺术", "mo", "strasse", "ar", "the", "jazz", "bright blue",
                   "beatles", "rem", "don't stop", "thornley giles", "unknown",
                   "simon and garfunkel", "fjörd blue", "lights dc", "es", "ont", "!!! !!!"]
        for q in queries:
            for scope in SEARCH_SCOPES:
                for offset in (0, 1, 2**48):
                    opts = dict(scope=scope, limit=2, offset=offset)
                    self.assertEqual(self.control.search(q, **opts), self.native.search(q, **opts),
                                     (q, scope, offset))
        self.assertIsNotNone(self.native._ranker)

    def check_reopen(self, library):
        self.assertEqual(library.search("bright lights")["totals"]["albums"], 1)
        child = library._ranker.process if library._ranker else None
        library.close()
        if child:
            self.assertIsNotNone(child.poll())
        publish(self.path, [("Replacement", [("New track", "New artist", {})])])
        library.reload()
        self.assertEqual(library.search("bright lights")["totals"]["albums"], 0)
        self.assertEqual(library.search("replacement")["totals"]["albums"], 1)
        self.assertEqual(library.search("new artist")["totals"]["artists"], 1)

    def test_reopen_after_refresh_python(self):
        self.check_reopen(self.control)

    def test_reopen_after_refresh_native(self):
        self.require_binary()
        self.check_reopen(self.native)
        self.assertIsNotNone(self.native._ranker)

    def test_helper_loss(self):
        self.require_binary()
        self.native.search("blue")
        process = self.native._ranker.process
        process.kill()
        process.wait(timeout=2)
        with self.assertLogs("streamsr11.cached_library", level="WARNING"):
            self.assertEqual(self.control.search("fjord"), self.native.search("fjord"))
        self.assertIsNone(self.native._ranker)

    def test_new_generation_and_close(self):
        self.require_binary()
        self.native.search("blue")
        old = self.native._ranker.process
        publish(self.path, [("Replacement", [("Fresh", "Another", {})])])
        for q in ("fresh", "blue"):
            self.assertEqual(self.control.search(q), self.native.search(q))
        self.assertIsNotNone(old.poll())
        new = self.native._ranker.process
        self.native.close()
        self.assertIsNotNone(new.poll())

    def test_offline_backend_search(self):
        from http.client import HTTPConnection
        import json
        import subprocess
        import sys
        self.require_binary()
        root = self.path.parent
        profile = root / "mac-profile"
        profile.mkdir()
        publish(profile / "library.sqlite", [("Jóga", [("Blue", "Fjörd", {})])])
        command = [sys.executable, "-B", str(rust_search.ROOT / "tools/macos_backend.py"),
                   "--offline-only", "--rust-search", "--devices-root", str(root),
                   "--device-id", "mac-profile"]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            try:
                startup = json.loads(process.stdout.readline())
                self.assertTrue(startup["offline_only"])
                connection = HTTPConnection("127.0.0.1", startup["port"], timeout=5)
                try:
                    connection.request("GET", "/v1/local/search?q=fjord&scope=tracks",
                                       headers={"Authorization": "Bearer " + startup["token"]})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.load(response)["tracks"][0]["title"], "Blue")
                finally:
                    connection.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
            self.assertEqual(process.returncode, 0)
            self.assertNotIn("Rust search unavailable", process.stderr.read())

    def test_invalid_response_is_discarded(self):
        self.require_binary()
        self.native.search("blue")
        with patch.object(self.native._ranker, "_read", return_value=b"\xff" * 4), \
                self.assertLogs("streamsr11.cached_library", level="WARNING"):
            self.assertEqual(self.native.search("blue"), self.control.search("blue"))
        self.assertIsNone(self.native._ranker)

    def test_rust_does_not_build_python_index(self):
        self.require_binary()
        with patch.object(self.native, "_build_search_index", side_effect=AssertionError):
            for q in ("joga", "!!!", "acdc", "blue"):
                self.assertEqual(self.native.search(q), self.control.search(q))
        self.assertIsNone(self.native._search_index)
        self.assertIsNotNone(self.native._ranker)

    def test_incompatible_helper_builds_reference_index_lazily(self):
        self.require_binary()
        with patch.object(rust_search, "_VERSION", 1), \
                self.assertLogs("streamsr11.cached_library", level="WARNING"):
            self.assertEqual(self.native.search("blue"), self.control.search("blue"))
        self.assertIsNotNone(self.native._search_index)
        self.assertIsNone(self.native._ranker)

    def test_helper_error_is_logged_without_the_query(self):
        self.require_binary()
        with patch.object(rust_search, "_VERSION", 1), \
                self.assertLogs("streamsr11.cached_library", level="WARNING") as log:
            self.native.search("secret words")
        [line] = log.output
        # The helper rejects the old format and says why on stderr.
        self.assertIn("search helper said:", line)
        self.assertIn("InvalidData", line)
        self.assertNotIn("secret", line)

    def test_fallback_filters_echoed_query_from_exception_and_stderr(self):
        with patch.object(rust_search, "Ranker") as ranker, \
                self.assertLogs("streamsr11.cached_library", level="WARNING") as log:
            ranker.return_value.search.side_effect = ValueError("secret words")
            ranker.return_value.close.return_value = 'Error: Custom { kind: InvalidData, error: "secret words" }'
            self.assertEqual(self.native.search("secret words"), self.control.search("secret words"))
        [line] = log.output
        self.assertIn("InvalidData", line)
        self.assertNotIn("secret", line)
        self.assertNotIn("words", line)

    def test_close_reads_stderr_once_and_caps_it(self):
        self.require_binary()
        self.native.search("blue")
        ranker = self.native._ranker
        process = ranker.process
        self.assertEqual(ranker.close(), "")  # A clean stop writes nothing.
        self.assertTrue(process.stderr.closed)
        self.assertIsNone(ranker.process)
        self.assertEqual(ranker.close(), "")
        self.native._ranker = None

    def test_reject_oversized_index_without_starting_helper(self):
        with patch.object(rust_search, "_MAX_INDEX", 16), \
                patch.object(rust_search.subprocess, "Popen", side_effect=AssertionError), \
                self.assertLogs("streamsr11.cached_library", level="WARNING"):
            self.assertEqual(self.native.search("joga"), self.control.search("joga"))
        self.assertFalse(self.native._rust_search)

    def test_punctuation_boundaries_and_unicode_folding(self):
        self.require_binary()
        import string
        # Each ASCII punctuation mark between two words exercises the native
        # field tokenizer. Space separators must not create a joined token.
        delimiters = string.punctuation + " \t\v\f\x1c\x1d\x1e\x1f"
        titles = ["A" + sep + "B" for sep in delimiters]
        titles += ["Á/B", "A‐B", "O’Connor", "O'Connor", "Ｆｊｏｒｄ", "Ångström",
                   "Björk", "Bjork", "The Art", "Art", "A && B", "AC/DC Live"]
        publish(self.path, [("Collected", [(title, "Artist", {}) for title in titles])])
        for query in ["ab", "a b", "a/b", "aandb", "a and b", "o'connor", "fjord",
                      "ångström", "bjork", "art", "acdc", "and", "live", *string.punctuation]:
            self.assertEqual(self.native.search(query, limit=100),
                             self.control.search(query, limit=100), query)
        self.assertIsNotNone(self.native._ranker)
