"""Checks for the release bundle validator. No user library or physical device."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.validate_search_bundle import helper_pid, validate


class CandidateTests(unittest.TestCase):
    def test_child_must_be_unique_and_scoped_to_backend(self):
        with patch("tools.validate_search_bundle.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "123\n")
            self.assertEqual(helper_pid(77), 123)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/pgrep", "-P", "77", "-x", "sr11-search"])
            for output in ("", "123\n145\n"):
                run.return_value = subprocess.CompletedProcess([], 0, output)
                with self.assertRaises(RuntimeError):
                    helper_pid(77)

    def test_reject_other_bridges_before_executing_bundle(self):
        with TemporaryDirectory() as tmp:
            app = Path(tmp) / "Stream SR11.app"
            frameworks = app / "Contents/Frameworks"
            frameworks.mkdir(parents=True)
            (frameworks / "libsr11_decoder_bridge.dylib").touch()
            with patch.object(sys, "flags", isolated=True), patch.object(sys, "dont_write_bytecode", True):
                with self.assertRaisesRegex(RuntimeError, "Unexpected Rust bridges"):
                    validate(app, simulation=True)

    def test_unknown_arguments_never_start_a_build(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("macos/make_installer.sh", "macos/build_app.sh"):
            script = root / name
            subprocess.run(["bash", "-n", str(script)], check=True)
            result = subprocess.run(["bash", str(script), "--invalid"], capture_output=True,
                                    timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b"Swift tests", result.stdout)
