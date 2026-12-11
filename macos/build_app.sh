#!/bin/bash
# Tests and builds "Stream SR11.app" into macos/build. Does not open it.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
cd "$DIR"

echo "== Swift tests =="
swift test

echo "== Release build =="
# Keep the builder's folder names out of the finished program.
swift build -c release --product StreamSR11 \
    -Xswiftc -file-prefix-map -Xswiftc "$ROOT=." \
    -Xswiftc -gnone

mkdir -p "$DIR/build"
STAGE="$(mktemp -d "$DIR/build/stage.XXXXXX")"
APP="$STAGE/Stream SR11.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/backend/tools"
cp "$DIR/.build/release/StreamSR11" "$APP/Contents/MacOS/StreamSR11"
strip -S -x "$APP/Contents/MacOS/StreamSR11"
cp "$DIR/Info.plist" "$APP/Contents/Info.plist"
mkdir "$APP/Contents/Resources/backend/streamsr11"
cp "$ROOT"/streamsr11/*.py "$APP/Contents/Resources/backend/streamsr11/"
cp "$ROOT/tools/macos_backend.py" "$APP/Contents/Resources/backend/tools/"
cp "$ROOT/LICENSE" "$APP/Contents/Resources/LICENSE"
cp "$DIR/icon/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
cp "$DIR/icon/Assets.car" "$APP/Contents/Resources/Assets.car"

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
mkdir "$NOTICES"
cp "$ROOT/THIRD_PARTY_NOTICES.md" "$ROOT/licenses/python-components.txt" "$NOTICES/"
cp "$VENDOR/$LIB/LICENSE.txt" "$NOTICES/Python-LICENSE.txt"
cp "$VENDOR/$LIB"/site-packages/pillow-*.dist-info/licenses/LICENSE "$NOTICES/Pillow-LICENSE.txt"
cp "$VENDOR/$LIB"/site-packages/mutagen-*.dist-info/licenses/COPYING "$NOTICES/Mutagen-COPYING.txt"

find "$PY" -type f \( -name '*.so' -o -name '*.dylib' -o -path '*/bin/python3.14' \) \
    -exec codesign --force --sign - {} +
codesign --force --sign - "$APP"
codesign --verify --strict --deep "$APP"

if grep -rqF "$HOME" "$APP"; then
    echo "The app contains your home folder's path; not finishing the build." >&2
    exit 1
fi

FINAL="$DIR/build/Stream SR11.app"
if [ -e "$FINAL" ]; then
    mv "$FINAL" "$STAGE/previous.app"
fi
mv "$APP" "$FINAL"
rmdir "$STAGE" 2>/dev/null || true  # kept when it holds the previous build
echo "Built $FINAL"
