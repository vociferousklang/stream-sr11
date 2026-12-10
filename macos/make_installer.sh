#!/bin/bash
# Puts the built app into a disk image that people can download, in dist/.
# Run macos/build_app.sh first. Installs nothing.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
APP="$DIR/build/Tonearm for SR11.app"
[ -d "$APP" ] || { echo "Run macos/build_app.sh first." >&2; exit 1; }
codesign --verify --strict --deep "$APP"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$APP/Contents/Info.plist")"
OUT="$ROOT/dist/Tonearm-for-SR11-$VERSION.dmg"

STAGE="$(mktemp -d)"
ditto --noextattr --noqtn "$APP" "$STAGE/Tonearm for SR11.app"
cp "$DIR/installer/Read Me First.txt" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
codesign --verify --strict --deep "$STAGE/Tonearm for SR11.app"

mkdir -p "$ROOT/dist"
hdiutil create -quiet -ov -fs HFS+ -format ULMO -volname "Tonearm for SR11" \
    -srcfolder "$STAGE" "$OUT"
hdiutil verify -quiet "$OUT"
(cd "$ROOT/dist" && shasum -a 256 "$(basename "$OUT")" | tee "$(basename "$OUT").sha256")
echo "Built $OUT"
