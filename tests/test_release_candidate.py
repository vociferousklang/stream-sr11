"""Offline release checks. No macOS tools or personal data needed."""
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

from streamsr11 import __version__, metadata
from tools import check_release as check, release_source


class ReleaseTests(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(__version__, check.VERSION)
        self.assertEqual(metadata.VERSION, __version__)
        self.assertIn("StreamSR11/" + __version__, metadata.USER_AGENT)
        check.check_version(check.ROOT / "macos/Info.plist")

    def test_private_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "binary"
            for data in (b"x" * (1024 * 1024 - 2) + b"/private/home",
                         b"-----BEGIN " + b"PRIVATE KEY-----", b"ghp_" + b"x" * 36):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    check.inspect_file(path, b"/private/home")
            path.rename(path.with_suffix(".sqlite"))
            with self.assertRaises(ValueError):
                check.manifest(Path(tmp), b"/private/home")

    def test_embedded_font_and_unrelated_credentials(self):
        import marshal
        import PIL
        font = Path(PIL.__file__).with_name("ImageFont.py").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "PIL"
            (folder / "__pycache__").mkdir(parents=True)
            compiled = marshal.dumps(compile(font, "ImageFont.py", "exec"))
            for path, data in [(folder / "ImageFont.py", font),
                               (folder / "__pycache__/ImageFont.cpython-314.pyc", compiled)]:
                path.write_bytes(data)
                check.inspect_file(path, b"/private/home")
                for extra in [b"AKIA" + b"A" * 16, b"/private/home"]:
                    path.write_bytes(data + extra)
                    with self.assertRaises(ValueError):
                        check.inspect_file(path, b"/private/home")
            if PIL.__version__ == "13.0.0":
                match = check.PRIVATE.search(font)
                self.assertIsNotNone(match)
                path = folder / "ImageFont.py"
                path.write_bytes(font[:match.start()-1] + b"!" + font[match.start():])
                with self.assertRaises(ValueError):
                    check.inspect_file(path, b"/private/home")

    def test_links_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runtime").write_bytes(b"first")
            os.symlink("runtime", root / "python")
            old = check.manifest(root, b"/private/home")
            (root / "runtime").write_bytes(b"second")
            self.assertNotEqual(old, check.manifest(root, b"/private/home"))
            os.symlink("..", root / "external")
            with self.assertRaises(ValueError):
                check.manifest(root, b"/private/home")

    def test_mounted_copy_matches_source_and_detects_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Stream SR11.app"
            mounted = Path(tmp) / "mounted" / app.name
            contents = app / "Contents"
            backend = contents / "Resources/backend"
            for name in check.source_check() | {"tools/macos_backend.py"}:
                (backend / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(check.ROOT / name, backend / name)
            shutil.copyfile(check.ROOT / "macos/Info.plist", contents / "Info.plist")
            for name in ("MacOS/StreamSR11", "MacOS/sr11-search", "Resources/LICENSE",
                         "Resources/licenses/THIRD_PARTY_NOTICES.md", "Resources/licenses/defusedxml-LICENSE.txt",
                         "Resources/licenses/Rust-std-COPYRIGHT.html", "Resources/python/bin/python3"):
                (contents / name).parent.mkdir(parents=True, exist_ok=True)
                (contents / name).write_bytes(b"fixture")
            shutil.copytree(app, mounted)
            check.verify(app, mounted)
            (mounted / "Contents/Resources/LICENSE").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differs"):
                check.verify(app, mounted)

    def test_source_archive_omits_owner_and_rejects_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "source.tar.gz"
            files = release_source.inputs()
            release_source.export(path)
            release_source.verify(path, files)
            files.pop(next(iter(files)))
            with self.assertRaises(ValueError):
                release_source.verify(path, files)

    def test_release_number_is_typed_once(self):
        # Only streamsr11/__init__.py and macos/Info.plist name the release.
        for file in ("macos/make_installer.sh", "tools/check_release.py"):
            text = (check.ROOT / file).read_text(encoding="utf-8")
            self.assertNotIn(__version__, text, file)

    def test_script_syntax(self):
        for file in (f"Prepare-{__version__}.command", "macos/build_app.sh",
                     "macos/fetch_python.sh", "macos/make_installer.sh"):
            subprocess.run(["bash", "-n", str(check.ROOT / file)], check=True)
