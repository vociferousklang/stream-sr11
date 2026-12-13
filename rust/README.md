# Rust in Stream SR11

Only **search** is written in Rust. The backend starts a local helper for
ranked searches and falls back to Python if the helper fails. Set
`STREAMSR11_RUST_SEARCH=0` for a Python-only development build.

Run `cargo test --locked --manifest-path rust/search/Cargo.toml` to test it.
The [macOS test script](../tools/test_macos.sh) runs this and the other test
suites.

Earlier experiments with Rust connection, decoder, playback and DLNA code were
never switched on in released builds and have been removed. They are kept on
the `archive/rust-shadow-modules` branch.
