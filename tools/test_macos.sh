#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
bash macos/fetch_python.sh
for manifest in rust/*/Cargo.toml; do
  cargo test --locked --manifest-path "$manifest"
done
for crate in search connection-bridge decoder-bridge playback-bridge; do
  cargo build --release --locked --manifest-path "rust/$crate/Cargo.toml"
done
macos/vendor/python/bin/python3 -B -m unittest discover -s tests
swift test --package-path macos
