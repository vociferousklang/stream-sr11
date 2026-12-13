#!/bin/bash
# Build a local release. Never install, upload or publish.
set -euo pipefail
cd "$(dirname "$0")"
root="$(pwd -P)"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
unset CARGO_BUILD_TARGET CARGO_TARGET_DIR
[ "$(uname -s)/$(uname -m)" = Darwin/arm64 ] || { echo "Use an Apple Silicon Mac." >&2; exit 1; }
py="$root/macos/vendor/python/bin/python3"
[ -x "$py" ] || { echo "Missing Python runtime from macos/fetch_python.sh." >&2; exit 1; }
"$py" -I -B tools/check_release.py --source
"$py" -I -B -c 'import sys, unittest; sys.path.insert(0, "."); unittest.main(module=None)' tests.test_release_candidate tests.test_metadata tests.test_queue tests.test_queue_api
bash macos/build_app.sh --release
bash macos/make_installer.sh --release
