"""Run with the candidate's isolated Python. Only synthetic, temporary data."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import selectors
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from urllib.parse import urlencode


def require(value, message):
    if not value:
        raise RuntimeError(message)


def helper_pid(parent):
    # Only inspect children of the specific offline backend started by this test.
    result = subprocess.run(["/usr/bin/pgrep", "-P", str(parent), "-x", "sr11-search"],
                            capture_output=True, text=True, timeout=5)
    require(result.returncode == 0 and len(result.stdout.split()) == 1,
            "Expected one search helper under the offline backend")
    return int(result.stdout)


def api_check(backend, devices, publish, db, reference):
    command = [sys.executable, "-I", "-B", str(backend / "tools/macos_backend.py"),
               "--offline-only", "--devices-root", str(devices), "--device-id", "mac-profile"]
    proc = subprocess.Popen(command, cwd=backend, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with selectors.DefaultSelector() as poll:
            poll.register(proc.stdout, selectors.EVENT_READ)
            require(poll.select(20), "Backend startup timed out")
            hello = json.loads(proc.stdout.readline(16384))
        require(hello["host"] == "127.0.0.1" and hello["offline_only"]
                and hello["pid"] == proc.pid, "Invalid offline handshake")

        def query(text):
            opts = dict(scope="tracks", limit=5, offset=0)
            path = "/v1/local/search?" + urlencode(dict(q=text, **opts))
            with closing(HTTPConnection("127.0.0.1", hello["port"], timeout=10)) as client:
                client.request("GET", path, headers={"Authorization": "Bearer " + hello["token"]})
                response = client.getresponse()
                require(response.status == 200, "Offline search HTTP error")
                result = json.loads(response.read())
            require(result == reference.search(text, **opts), "Offline API mismatch")
            return result["totals"]["tracks"]

        require(query("joga") > 0, "Initial catalogue missing")
        first = helper_pid(proc.pid)
        require(query("東京") > 0 and helper_pid(proc.pid) == first, "Helper not reused")
        publish(db, [("Replacement", [("Fresh", "Artist", {"genre": "Jazz"})])])
        require(query("fresh") == 1 and query("joga") == 0, "Stale API catalogue")
        require(helper_pid(proc.pid) != first, "Helper retained across refresh")
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            proc.stdout.close()
    require(proc.returncode == 0, "Backend shutdown failed")


def compare(db, library, scopes, publish):
    count = 0
    with closing(library(db, profile_key="mac-profile")) as ref, \
            closing(library(db, profile_key="mac-profile", rust_search=True)) as native:
        for text in ("joga", "FjörD", "東京", "acdc", "Straße", "strasse", "blue",
                     "jazz", "a", "absent", "rem", "don't stop"):
            for scope in scopes:
                for offset in (0, 1, 1000):
                    opts = dict(scope=scope, offset=offset, limit=2)
                    require(ref.search(text, **opts) == native.search(text, **opts),
                            "Search response mismatch")
                    count += 1
        require(native._ranker is not None, "Unexpected fallback during parity checks")
        first = native._ranker.process
        publish(db, [("New release", [("New Title", "Artist", {})])])
        for text in ("new", "joga"):
            require(ref.search(text) == native.search(text), "Refresh mismatch")
        require(first.poll() is not None and native._ranker is not None,
                "Old helper did not retire or replacement missing")
        child = native._ranker.process
        require(child is not first, "Expected a replacement helper")
        # Kill only our private fixture helper. Never signal a PID found by name.
        print("Testing fallback. One Rust search unavailable warning is expected.",
              file=sys.stderr)
        child.kill()
        child.wait(timeout=5)
        for text in ("new", "absent"):
            require(ref.search(text) == native.search(text), "Fallback mismatch")
        require(native._ranker is None and not native._rust_search, "Fallback did not persist")
    return count


def timing(db, library):
    samples = {name: {"first": [], "warm": []} for name in ("python", "rust")}
    queries = ("blue", "acdc", "東京", "joga", "artist 1", "missing", "blue")
    for run in range(6):
        expected = {}
        for engine in (list(samples) if run % 2 == 0 else list(reversed(samples))):
            with closing(library(db, profile_key="mac-profile", rust_search=engine == "rust")) as lib:
                for i, query in enumerate(queries):
                    start = perf_counter_ns()
                    result = lib.search(query)
                    elapsed = (perf_counter_ns() - start) / 1e6
                    samples[engine]["first" if i == 0 else "warm"].append(elapsed)
                    require(expected.setdefault(i, result) == result, "Timing response mismatch")
                    require((lib._ranker is not None) == (engine == "rust"), "Wrong search engine")
    return {name: {kind: round(median(rows), 3) for kind, rows in group.items()}
            for name, group in samples.items()}


def validate(app, *, simulation=False):
    contents = app.resolve() / "Contents"
    backend = contents / "Resources/backend"
    if not simulation:
        require(platform.system() == "Darwin" and platform.machine() == "arm64",
                "Native Apple Silicon Python required")
        require(Path(sys.executable).resolve() == (contents / "Resources/python/bin/python3").resolve(),
                "Use bundled Python")
    require(sys.flags.isolated and sys.dont_write_bytecode, "Use -I -B")
    require(not list((contents / "Frameworks").glob("libsr11_*")), "Unexpected Rust bridges")
    sys.path.insert(0, str(backend))
    from streamsr11 import rust_search
    from streamsr11.cached_library import CachedLibrary, SEARCH_SCOPES
    from streamsr11.device_folder import DeviceFolder
    require(rust_search.ROOT == backend and rust_search.bundled()
            and os.access(rust_search.BUNDLED, os.X_OK), "Bundled search helper missing")
    # Only fixture generators come from the checkout. The application package
    # was imported from the candidate first, including its real helper paths.
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    from tests.test_rust_search import publish
    from tools.benchmark_library_index import fixture
    results = dict(environment="layout simulation" if simulation else "Apple Silicon bundle",
                   system=platform.system(), arch=platform.machine(), python=platform.python_version())
    with TemporaryDirectory(prefix="search-test-") as tmp:
        devices = Path(tmp) / "mock devices"
        db = DeviceFolder.for_device("mac-profile", devices).ensure().catalogue
        albums = [("R.E.M.", [("Jóga", "Fjörd", {"genre": "Jazz"}),
                             ("東京", "AC/DC", {}), ("Straße", "Blue", {}),
                             ("Don’t Stop", "Blue", {})])]
        publish(db, albums)
        results["comparisons"] = compare(db, CachedLibrary, SEARCH_SCOPES, publish)
        publish(db, albums)
        with closing(CachedLibrary(db, profile_key="mac-profile")) as reference:
            api_check(backend, devices, publish, db, reference)
        results.update(api="passed", refresh="passed", helper_loss="passed")
        results["median_ms"] = {}
        for size in (3000, 12000):
            publish(db, list(fixture(size, True)))
            results["median_ms"][size] = timing(db, CachedLibrary)
    results["rust_faster_warm"] = all(row["rust"]["warm"] < row["python"]["warm"]
                                      for row in results["median_ms"].values())
    if not results["rust_faster_warm"]:
        print("Review timings before rollout. Rust did not win both warm searches.", file=sys.stderr)
    return results


if __name__ == "__main__":
    print(json.dumps(validate(Path(sys.argv[1])), indent=2))
