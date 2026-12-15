#!/bin/bash
# Tests and builds "Stream SR11.app" into macos/build. Does not open it.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
cd "$DIR"

OUTPUT="$DIR/build"
if [ "$#" -eq 1 ] && [ "$1" = "--release" ]; then
    OUTPUT="$OUTPUT/public-release"
    "$DIR/vendor/python/bin/python3" -I -B "$ROOT/tools/check_release.py" --source
    export STREAMSR11_RUST_SEARCH=1
    unset CARGO_BUILD_TARGET
elif [ "$#" -ne 0 ]; then
    echo "Usage: build_app.sh [--release]" >&2
    exit 2
fi

SEARCH="${STREAMSR11_RUST_SEARCH-1}"
case "$SEARCH" in
    1)
        command -v cargo >/dev/null || {
            echo "Install Rust with Cargo or set STREAMSR11_RUST_SEARCH=0 for Python search." >&2
            exit 1
        }
        ;;
    0) ;;
    *) echo "STREAMSR11_RUST_SEARCH must be 0 or 1." >&2; exit 2 ;;
esac

echo "== Swift tests =="
swift test

echo "== Release build =="
# Keep the builder's folder names out of the finished program.
swift build -c release --product StreamSR11 \
    -Xswiftc -file-prefix-map -Xswiftc "$ROOT=." \
    -Xswiftc -g

mkdir -p "$OUTPUT"
STAGE="$(mktemp -d "$OUTPUT/stage.XXXXXX")"
APP="$STAGE/Stream SR11.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/backend/tools"
BUILD_BINARY="$DIR/.build/release/StreamSR11"
DSYM="$STAGE/StreamSR11.dSYM"
# Collect the DWARF information before stripping the distributable binary.
xcrun dsymutil "$BUILD_BINARY" -o "$DSYM"
xcrun dwarfdump --verify "$DSYM"
cp "$BUILD_BINARY" "$APP/Contents/MacOS/StreamSR11"
strip -S -x "$APP/Contents/MacOS/StreamSR11"
cp "$DIR/Info.plist" "$APP/Contents/Info.plist"
mkdir "$APP/Contents/Resources/backend/streamsr11"
cp "$ROOT"/streamsr11/*.py "$APP/Contents/Resources/backend/streamsr11/"
cp "$ROOT/tools/macos_backend.py" "$APP/Contents/Resources/backend/tools/"
cp "$ROOT/LICENSE" "$APP/Contents/Resources/LICENSE"
cp "$DIR/icon/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
cp "$DIR/icon/Assets.car" "$APP/Contents/Resources/Assets.car"

if [ "$SEARCH" = 1 ]; then
    echo "== Rust search =="
    CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$HOME=~"$'\x1f'"--remap-path-prefix=$ROOT=." \
        cargo build --offline --locked --release --target aarch64-apple-darwin --manifest-path "$ROOT/rust/search/Cargo.toml" \
        --target-dir "$ROOT/rust/search/target"
    cp "$ROOT/rust/search/target/aarch64-apple-darwin/release/sr11-search" "$APP/Contents/MacOS/"
    lipo -verify_arch arm64 "$APP/Contents/MacOS/sr11-search"
    RUSTC_VERSION="$(rustc --version | cut -d' ' -f2)"
    grep -qF "| Rust $RUSTC_VERSION |" "$ROOT/THIRD_PARTY_NOTICES.md" || {
        echo "THIRD_PARTY_NOTICES.md must name Rust $RUSTC_VERSION, the compiler used for this build." >&2
        exit 1
    }
    codesign --force --sign - "$APP/Contents/MacOS/sr11-search"
    # The helper contains Rust's standard library. Ship the notice from the
    # exact toolchain that compiled it (rustup's rust-docs component).
    RUST_NOTICE="$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html"
    [ -f "$RUST_NOTICE" ] || {
        echo "Missing the Rust standard library notice. Run: rustup component add rust-docs" >&2
        exit 1
    }
    mkdir -p "$APP/Contents/Resources/licenses"
    cp "$RUST_NOTICE" "$APP/Contents/Resources/licenses/Rust-std-COPYRIGHT.html"
fi

echo "== Included Python =="
VENDOR="$DIR/vendor/python"
if [ ! -x "$VENDOR/bin/python3" ]; then
    echo "Run macos/fetch_python.sh first." >&2
    exit 1
fi
PY="$APP/Contents/Resources/python"
LIB="lib/python3.14"
# Leave out what the helper never uses: windows, terminal and install tools.
mkdir -p "$PY/bin" "$PY/$LIB"
cp "$VENDOR/bin/python3.14" "$PY/bin/python3.14"
ln -s python3.14 "$PY/bin/python3"
rsync -a \
    --exclude '__pycache__' --exclude '/config-*' \
    --exclude '/ensurepip' --exclude '/idlelib' --exclude '/pydoc_data' \
    --exclude '/tkinter' --exclude '/turtle*' --exclude '/curses' \
    --exclude '/_pyrepl' --exclude '/venv' \
    --exclude '/lib-dynload/_tkinter*' --exclude '/lib-dynload/_curses*' \
    --exclude '/lib-dynload/readline*' --exclude '/lib-dynload/_dbm*' \
    --exclude '/lib-dynload/_zstd*' --exclude '/lib-dynload/_xxtestfuzz*' \
    --exclude '/lib-dynload/_remote_debugging*' \
    --exclude '/site-packages/pip*' --exclude 'direct_url.json' \
    "$VENDOR/$LIB/" "$PY/$LIB/"
# Prepare the code now, because the signed app must never change itself.
"$VENDOR/bin/python3" -I -B -m compileall -q -j 0 \
    --invalidation-mode unchecked-hash -s "$APP/Contents/Resources" \
    "$PY/$LIB" "$APP/Contents/Resources/backend"

NOTICES="$APP/Contents/Resources/licenses"
mkdir -p "$NOTICES"
cp "$ROOT/THIRD_PARTY_NOTICES.md" "$ROOT/licenses/python-components.txt" "$NOTICES/"
cp "$VENDOR/$LIB/LICENSE.txt" "$NOTICES/Python-LICENSE.txt"
cp "$VENDOR/$LIB"/site-packages/pillow-*.dist-info/licenses/LICENSE "$NOTICES/Pillow-LICENSE.txt"
cp "$VENDOR/$LIB"/site-packages/defusedxml-0.7.1.dist-info/LICENSE "$NOTICES/defusedxml-LICENSE.txt"
cp "$VENDOR/$LIB"/site-packages/mutagen-*.dist-info/licenses/COPYING "$NOTICES/Mutagen-COPYING.txt"

find "$PY" -type f \( -name '*.so' -o -name '*.dylib' -o -path '*/bin/python3.14' \) \
    -exec codesign --force --sign - {} +
codesign --force --sign - "$APP"
codesign --verify --strict --deep "$APP"

"$PY/bin/python3" -I -B "$ROOT/tools/check_bundled_search.py" "$APP/Contents" "$SEARCH"

if grep -rqF "$HOME" "$APP"; then
    echo "The app contains your home folder's path; not finishing the build." >&2
    exit 1
fi

# Keep symbols separate from the public release output. Verify the UUIDs
# of the final signed executable against the dSYM, including architecture.
BIN_UUIDS="$(xcrun dwarfdump --uuid "$APP/Contents/MacOS/StreamSR11" | awk '{print $2, $3}' | LC_ALL=C sort)"
SYM_UUIDS="$(xcrun dwarfdump --uuid "$DSYM" | awk '{print $2, $3}' | LC_ALL=C sort)"
if [ -z "$BIN_UUIDS" ] || [ "$BIN_UUIDS" != "$SYM_UUIDS" ]; then
    echo "Missing or mismatched crash symbols; refusing to finish the build." >&2
    exit 1
fi
# UUIDs are hexadecimal identifiers, not user or device identifiers.
SYMBOL_KEY="$(printf '%s\n' "$BIN_UUIDS" | awk '{print $1}' | paste -sd _ -)"
mkdir -p "$DIR/build/private-symbols"
# A fresh private directory also preserves symbols from repeated builds.
SYMBOL_DIR="$(mktemp -d "$DIR/build/private-symbols/$SYMBOL_KEY.XXXXXX")"
chmod 700 "$SYMBOL_DIR"
mv "$DSYM" "$SYMBOL_DIR/StreamSR11.dSYM"
# Prove the symbols resolve a real address in this build: the app's entry point.
MAIN_ADDR="$(nm "$BUILD_BINARY" | awk '$3 == "_main" { print "0x" $1 }')"
RESOLVED="$(xcrun atos -arch arm64 -o "$SYMBOL_DIR/StreamSR11.dSYM/Contents/Resources/DWARF/StreamSR11" "$MAIN_ADDR" 2>/dev/null || true)"
case "$RESOLVED" in
    main*) ;;
    *) echo "The saved symbols do not resolve this build's entry point; refusing to finish." >&2; exit 1 ;;
esac
# Record what the symbols belong to, so a crash report can be matched later.
{
    echo "version=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")"
    echo "build=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$APP/Contents/Info.plist")"
    echo "commit=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
    echo "uncommitted_changes=$(git -C "$ROOT" status --porcelain 2>/dev/null | grep -c . || true)"
    echo "built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "swift=$(swift --version 2>/dev/null | sed -n 1p)"
    echo "uuids=$BIN_UUIDS"
    echo "executable_sha256=$(shasum -a 256 "$APP/Contents/MacOS/StreamSR11" | cut -d' ' -f1)"
    echo "dwarf_sha256=$(shasum -a 256 "$SYMBOL_DIR/StreamSR11.dSYM/Contents/Resources/DWARF/StreamSR11" | cut -d' ' -f1)"
    echo "release_output=$OUTPUT"
} > "$SYMBOL_DIR/build-info.txt"
# The symbols stay on this Mac, but report any builder paths they still hold.
if grep -qF "$HOME" "$SYMBOL_DIR/StreamSR11.dSYM/Contents/Resources/DWARF/StreamSR11"; then
    echo "Note: the private symbols contain this Mac's home folder path (they are never shipped)."
fi
echo "Private crash symbols: $SYMBOL_DIR/StreamSR11.dSYM"

FINAL="$OUTPUT/Stream SR11.app"
if [ -e "$FINAL" ]; then
    mv "$FINAL" "$STAGE/previous.app"
fi
mv "$APP" "$FINAL"
rmdir "$STAGE" 2>/dev/null || true  # kept when it holds the previous build
echo "Built $FINAL"
