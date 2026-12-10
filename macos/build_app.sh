#!/bin/bash
# Tests and builds "Tonearm for SR11.app" into macos/build. Does not open it.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
cd "$DIR"

echo "== Swift tests =="
swift test

echo "== Release build =="
# Keep the builder's folder names out of the finished program.
swift build -c release --product Tonearm \
    -Xswiftc -file-prefix-map -Xswiftc "$ROOT=." \
    -Xswiftc -gnone

mkdir -p "$DIR/build"
STAGE="$(mktemp -d "$DIR/build/stage.XXXXXX")"
APP="$STAGE/Tonearm for SR11.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/backend/tools"
cp "$DIR/.build/release/Tonearm" "$APP/Contents/MacOS/Tonearm"
strip -S -x "$APP/Contents/MacOS/Tonearm"
cp "$DIR/Info.plist" "$APP/Contents/Info.plist"
mkdir "$APP/Contents/Resources/backend/tonearm"
cp "$ROOT"/tonearm/*.py "$APP/Contents/Resources/backend/tonearm/"
cp "$ROOT/tools/macos_backend.py" "$APP/Contents/Resources/backend/tools/"
cp "$ROOT/LICENSE" "$APP/Contents/Resources/LICENSE"

codesign --force --sign - "$APP"
codesign --verify --strict "$APP"

if grep -rqF "$HOME" "$APP"; then
    echo "The app contains your home folder's path; not finishing the build." >&2
    exit 1
fi

FINAL="$DIR/build/Tonearm for SR11.app"
if [ -e "$FINAL" ]; then
    mv "$FINAL" "$STAGE/previous.app"
fi
mv "$APP" "$FINAL"
rmdir "$STAGE" 2>/dev/null || true  # kept when it holds the previous build
echo "Built $FINAL"
