# Rust in Stream SR11

Only **search** ships in the release app. The backend starts a local helper
for ranked searches and falls back to Python if the helper fails. Set
`STREAMSR11_RUST_SEARCH=0` for a Python-only development build.

The other crates stay here so their behaviour can be tested alongside the
Python implementations before any decision to ship them. Each of the following
has a companion `-bridge` dynamic library. To include one in a development build,
set the indicated variable when running `bash macos/build_app.sh` from the
repository root. Release builds force all three off.

| Crate | Purpose | Development build flag |
| --- | --- | --- |
| connection | Loopback identity request and connection policy | `STREAMSR11_RUST_CONNECTION=1` |
| decoder | FiiO Link frame decoding | `STREAMSR11_RUST_DECODER=1` |
| playback | Playback observation and queue policy | `STREAMSR11_RUST_PLAYBACK=1` |

**dlna** is a standalone experiment with no app build switch. Review its
dependencies and licence notices before packaging it.

Run `cargo test --locked --manifest-path rust/connection/Cargo.toml` to
check the socket tests on macOS. The [macOS test script](../tools/test_macos.sh)
lists the commands for all crates and builds the helpers used by the Python tests.
