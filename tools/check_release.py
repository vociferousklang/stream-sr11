"""Local release checks. Never include matched file contents in diagnostics."""
import hashlib
import os
import socket
from pathlib import Path
import plistlib
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def _source_version():
    """The backend's __version__ is the one place the release number is typed."""
    text = (ROOT / "streamsr11/__init__.py").read_text(encoding="utf-8")
    match = re.search(r"^__version__ = ['\"]([0-9]+\.[0-9]+\.[0-9]+)['\"]$", text, re.M)
    if match is None:
        raise SystemExit("streamsr11/__init__.py has no release version")
    return match.group(1)


VERSION = _source_version()
# The build number lives only in macos/Info.plist. check_version still compares
# that file's short version with VERSION, and the built app's plist with both.
BUILD = plistlib.loads((ROOT / "macos/Info.plist").read_bytes())["CFBundleVersion"]
PRIVATE = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}")
FORBIDDEN = {".sqlite", ".sqlite3", ".db", ".pcap", ".pcapng", ".p12", ".mobileprovision",
             ".key", ".apk", ".pem", ".log", ".env"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def known_font_data(path, data, match):
    # Pillow 13.0.0 embeds Aileron in load_default. One base64 fragment
    # resembles an access key ID in both source and compiled bytecode.
    if not (path.parts[-2:] == ("PIL", "ImageFont.py") or
            (path.parts[-3:-1] == ("PIL", "__pycache__") and
             path.match("ImageFont.cpython-*.pyc"))):
        return False
    if match.start() < 32:
        return False
    context = data[match.start() - 32:match.end() + 32]
    return hashlib.sha256(context).hexdigest() == (
        "45204ea793a7e2c361bda197fcaefc412de9887ac055fdb85e6cb421f10fb3fe"
    )


def private_markers():
    user = Path.home().name
    host = socket.gethostname().split(".")[0]
    values = [str(Path.home()), str(ROOT)]
    if len(user) >= 5 and user.lower() not in {"admin", "runner", "build", "agent", "developer", "guest"}:
        values.append(user)
    if len(host) >= 8 and host.lower() not in {"localhost", "macbookpro", "macbookair"}:
        values.append(host)
    return tuple(value.lower().encode(codec) for value in values
                 for codec in ("utf-8", "utf-16le", "utf-16be"))


MARKERS = private_markers()


def inspect_file(path, home):
    require(path.suffix.lower() not in FORBIDDEN and path.name not in {".env", ".DS_Store"},
            "Unexpected private or temporary file")
    previous = b""
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            data = previous + block
            lower = data.lower()
            require(home not in data and not any(marker in lower for marker in MARKERS),
                    "Local build identifier in " + path.name)
            for match in PRIVATE.finditer(data):
                require(known_font_data(path, data, match),
                        "Possible credential in " + path.name)
            previous = data[-max(len(home), 128, *map(len, MARKERS)):]


def manifest(folder, home):
    files = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            target = os.readlink(path)
            require(not os.path.isabs(target) and path.resolve(strict=True).is_relative_to(folder.resolve()),
                    "Unexpected external link")
            files[name] = ("link", target)
        elif path.is_file():
            inspect_file(path, home)
            files[name] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            require(path.is_dir(), "Unexpected special file")
    return files


def check_version(plist):
    info = plistlib.loads(plist.read_bytes())
    require((info["CFBundleShortVersionString"], info["CFBundleVersion"],
             info["CFBundleIdentifier"]) == (VERSION, BUILD, "io.github.vociferousklang.stream-sr11"),
            "Unexpected app version, build or identifier")


def source_check():
    tracked = set(subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0"))
    expected = {name for name in tracked if name.startswith("streamsr11/") and name.endswith(".py")}
    actual = {p.relative_to(ROOT).as_posix() for p in (ROOT / "streamsr11").glob("*.py")}
    require(expected and actual == expected, "Unexpected or missing backend source file")
    for name in expected | {"tools/macos_backend.py", "macos/Info.plist", "macos/installer/Read Me First.txt",
                            "LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/python-components.txt",
                            "macos/icon/AppIcon.icns", "macos/icon/Assets.car"}:
        path = ROOT / name
        require(name in tracked and not path.is_symlink(), "Unexpected source input")
        inspect_file(path, os.fsencode(Path.home()))
    check_version(ROOT / "macos/Info.plist")
    return expected


def verify(app, mounted):
    expected = source_check()
    home = os.fsencode(Path.home())
    before = manifest(app, home)
    after = manifest(mounted, home)
    require(before == after, "Disk image differs from the candidate")
    contents = mounted / "Contents"
    check_version(contents / "Info.plist")
    backend = contents / "Resources/backend"
    packaged = {p.relative_to(backend).as_posix() for p in backend.rglob("*.py")}
    require(packaged == expected | {"tools/macos_backend.py"}, "Unexpected packaged Python sources")
    for name in packaged:
        require((backend / name).read_bytes() == (ROOT / name).read_bytes(), "Backend source mismatch")
    for name in ("MacOS/StreamSR11", "MacOS/sr11-search", "Resources/LICENSE",
                 "Resources/licenses/THIRD_PARTY_NOTICES.md", "Resources/licenses/defusedxml-LICENSE.txt",
                 "Resources/licenses/Rust-std-COPYRIGHT.html", "Resources/python/bin/python3"):
        require((contents / name).is_file(), "Required file missing")
    require(not list((contents / "Frameworks").glob("libsr11_*")), "Experimental bridge present")
    print(f"Verified {len(before)} files and links including {len(packaged)} backend sources.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--source"]:
        source_check()
    elif len(sys.argv) == 3:
        verify(Path(sys.argv[1]), Path(sys.argv[2]))
    else:
        sys.exit("Expected --source or a built app and its mounted copy")
