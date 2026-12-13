"""Portable layout test with the host Python and a prebuilt release helper."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def simulate():
    with TemporaryDirectory() as tmp:
        app = Path(tmp) / "Stream SR11.app"
        backend = app / "Contents/Resources/backend"
        (backend / "tools").mkdir(parents=True)
        shutil.copytree(ROOT / "streamsr11", backend / "streamsr11",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "tools/macos_backend.py", backend / "tools")
        mac = app / "Contents/MacOS"
        mac.mkdir()
        shutil.copy2(ROOT / "rust/search/target/release/sr11-search", mac)
        code = ("import json, sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); from validate_search_bundle import validate; "
                "print(json.dumps(validate(Path(sys.argv[2]), simulation=True)))")
        return json.loads(subprocess.check_output(
            [sys.executable, "-I", "-B", "-c", code, str(ROOT / "tools"), str(app)],
            cwd=tmp, timeout=180))


if __name__ == "__main__":
    print(json.dumps(simulate(), indent=2))
