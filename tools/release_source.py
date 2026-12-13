"""Export reviewed Git index contents only, without Git or machine metadata."""
import gzip
import hashlib
import io
from pathlib import Path
import subprocess
import tarfile
import sys

if __package__:
    from .check_release import ROOT, VERSION, inspect_file, require
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_release import ROOT, VERSION, inspect_file, require

PREFIX = f"Stream-SR11-{VERSION}/"


def inputs():
    files = {}
    rows = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=ROOT)
    for row in rows.split(b"\0"):
        if not row:
            continue
        header, raw = row.split(b"\t", 1)
        mode, oid, stage = header.split()
        name = raw.decode()
        file = ROOT / name
        require(stage == b"0" and mode in (b"100644", b"100755") and
                file.is_file() and not file.is_symlink(), "Invalid release entry")
        require(not any(part in {"vendor", "dist", "target", ".build", "__pycache__",
                                "Validation-reports", "Devices"} for part in file.relative_to(ROOT).parts),
                "Generated data in release tree")
        inspect_file(file, bytes(Path.home()))
        data = file.read_bytes()
        blob = b"blob %d\0" % len(data) + data
        require(hashlib.sha1(blob).hexdigest() == oid.decode(), "Unstaged source changes")
        files[PREFIX + name] = (int(mode, 8) & 0o777, data)
    require(files, "Empty source tree")
    return files


def verify(path, files):
    unseen = set(files)
    with tarfile.open(path, "r:gz") as archive:
        for item in archive:
            require(item.isfile() and item.name in unseen and not item.pax_headers and
                    not (item.uid or item.gid or item.uname or item.gname or item.mtime),
                    "Unexpected archive entry or metadata")
            unseen.remove(item.name)
            mode, data = files[item.name]
            require(item.mode == mode and archive.extractfile(item).read() == data,
                    "Source contents differ")
    require(not unseen, "Missing source entries")


def export(path):
    files = inputs()
    with path.open("xb") as handle, gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, (mode, data) in sorted(files.items()):
                info = tarfile.TarInfo(name)
                info.mode = mode
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    verify(path, files)
    print(f"Verified {len(files)} source files and archive metadata.")


if __name__ == "__main__":
    export(Path(sys.argv[1]))
