"""Check both packaging modes without macOS or a device."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "rust/search/target/release/sr11-search"


class BundleTests(unittest.TestCase):
    def test_build_selection(self):
        with TemporaryDirectory() as tmp:
            for tool in ("dirname", "bash"):
                (Path(tmp) / tool).symlink_to(shutil.which(tool))
            for mode, expected in [(None, "Install Rust"), ("1", "Install Rust"),
                                   ("0", "Swift tests"), ("bad", "must be 0 or 1")]:
                env = {"PATH": tmp}
                if mode is not None:
                    env["STREAMSR11_RUST_SEARCH"] = mode
                result = subprocess.run(["bash", str(ROOT / "macos/build_app.sh")],
                                        env=env, capture_output=True, text=True)
                self.assertIn(expected, result.stdout + result.stderr)

    def test_staged_helper(self):
        with TemporaryDirectory() as tmp:
            contents = Path(tmp) / "Contents"
            backend = contents / "Resources/backend"
            shutil.copytree(ROOT / "streamsr11", backend / "streamsr11")
            cmd = [sys.executable, "-I", "-B", str(ROOT / "tools/check_bundled_search.py"),
                   str(contents)]
            subprocess.run(cmd + ["0"], check=True)
            self.assertNotEqual(subprocess.run(cmd + ["1"], capture_output=True).returncode, 0)
            if not HELPER.exists():
                self.skipTest("Build the release search helper first")
            (contents / "MacOS").mkdir()
            shutil.copy2(HELPER, contents / "MacOS")
            subprocess.run(cmd + ["1"], check=True)
            self.assertNotEqual(subprocess.run(cmd + ["0"], capture_output=True).returncode, 0)
