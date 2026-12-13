"""Check the staged app's search engine before replacing the last build."""
from contextlib import closing
from pathlib import Path
import sys


def main(contents, mode):
    sys.path.insert(0, str(contents / "Resources/backend"))
    from streamsr11.library_search import SearchQuery
    from streamsr11.rust_search import Ranker, bundled

    if mode not in ("0", "1") or bundled() != (mode == "1"):
        raise SystemExit("Unexpected search helper configuration")
    if mode == "1":
        rows = [(7, None, "Test track", "Example O Artist", "", ""),
                (8, None, "Second track", "Example Artist", "", "")]
        with closing(Ranker([], [], [], {}, rows)) as ranker:
            result = ranker.search(SearchQuery("example o artist"), "tracks", 0, 10)
            if result["tracks"] != (1, [7]):
                raise SystemExit("Bundled search returned an unexpected result")
        print("Bundled Rust search passed")
    else:
        print("Python search build confirmed")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2])
