#!/bin/bash
# Verify the image before moving it into dist. Never replace an existing image.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
cd "$ROOT"
release=0
appdir="$DIR/build"
if [ "$#" -eq 1 ] && [ "$1" = "--release" ]; then
    release=1
    appdir="$appdir/public-release"
elif [ "$#" -ne 0 ]; then
    echo "Usage: make_installer.sh [--release]" >&2
    exit 2
fi
APP="$appdir/Stream SR11.app"
[ -d "$APP" ] || { echo "Build the app first." >&2; exit 1; }
codesign --verify --strict --deep "$APP"
version="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$APP/Contents/Info.plist")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
mkdir -p "$ROOT/dist"
out="$ROOT/dist"
if [ "$release" = 1 ]; then
    # streamsr11/__init__.py is the one place the release number is typed.
    source_version="$(sed -nE "s/^__version__ = ['\"]([0-9]+\.[0-9]+\.[0-9]+)['\"]$/\1/p" streamsr11/__init__.py)"
    [ "$version" = "$source_version" ] || {
        echo "The app says $version but streamsr11/__init__.py says ${source_version:-nothing}." >&2
        exit 1
    }
    notes="$ROOT/docs/release-notes-$version.md"
    [ -f "$notes" ] || { echo "Write docs/release-notes-$version.md first." >&2; exit 1; }
    out="$(mktemp -d "$out/Public.XXXXXXXX")"
fi
name="Stream-SR11-$version.dmg"
tmp="$(mktemp -d "$out/.pack.XXXXXXXX")"
mount="$tmp/mount"
attached=0
cleanup() {
    if [ "$attached" = 1 ]; then
        hdiutil detach -quiet "$mount" || { echo "Eject the test volume at $mount." >&2; return 1; }
    fi
    rm -rf "$tmp"
}
trap cleanup EXIT
mkdir "$tmp/image" "$mount"
ditto --noextattr --noqtn "$APP" "$tmp/image/Stream SR11.app"
cp -X "$DIR/installer/Read Me First.txt" "$tmp/image/"
ln -s /Applications "$tmp/image/Applications"
if [ "$release" = 1 ]; then
    cp -X "$notes" "$tmp/image/Release Notes.txt"
fi
codesign --verify --strict --deep "$tmp/image/Stream SR11.app"
if [ "$release" = 1 ]; then
    source_name="Stream-SR11-$version-source.tar.gz"
    "$DIR/vendor/python/bin/python3" -I -B tools/release_source.py "$tmp/$source_name"
fi
hdiutil create -quiet -fs HFS+ -format UDZO -volname "Stream SR11" \
    -srcfolder "$tmp/image" "$tmp/$name"
hdiutil verify -quiet "$tmp/$name"
hdiutil attach -quiet -readonly -nobrowse -noautoopen -mountpoint "$mount" "$tmp/$name"
attached=1
mounted="$mount/Stream SR11.app"
[ "$(readlink "$mount/Applications")" = /Applications ]
cmp "$DIR/installer/Read Me First.txt" "$mount/Read Me First.txt"
codesign --verify --strict --deep "$mounted"
if [ "$release" = 1 ]; then
    cmp "$notes" "$mount/Release Notes.txt"
    py="$mounted/Contents/Resources/python/bin/python3"
    for bin in "$mounted/Contents/MacOS/StreamSR11" "$mounted/Contents/MacOS/sr11-search" "$py"; do
        lipo -verify_arch arm64 "$bin"
    done
    "$DIR/vendor/python/bin/python3" -I -B tools/check_release.py "$APP" "$mounted"
    "$py" -I -B - "$mounted" "$version" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / "Contents/Resources/backend"))
from streamsr11 import __version__, metadata
from streamsr11.dlna import DlnaError, parse_dlna_xml
import defusedxml
if defusedxml.__version__ != "0.7.1" or not Path(defusedxml.__file__).resolve().is_relative_to(
        (Path(sys.argv[1]) / "Contents/Resources/python").resolve()):
    raise SystemExit("Unexpected XML dependency")
if parse_dlna_xml(b"<title>A &amp; B</title>").text != "A & B":
    raise SystemExit("DLNA metadata check failed")
try:
    parse_dlna_xml("<!DOCTYPE title><title/>".encode("utf-16"))
except DlnaError:
    pass
else:
    raise SystemExit("The bundled XML parser accepted a document type")
if __version__ != sys.argv[2] or metadata.VERSION != __version__:
    raise SystemExit("Backend version mismatch")
PY
    "$py" -I -B tools/validate_search_bundle.py "$mounted" > "$tmp/validation.json"
    codesign --verify --strict --deep "$mounted"
    cat "$tmp/validation.json"

fi
hdiutil detach -quiet "$mount"
attached=0
(cd "$tmp" && shasum -a 256 "$name" > "$name.sha256" && shasum -a 256 -c "$name.sha256")
# Hard links on the same volume fail if the destination already exists.
ln "$tmp/$name" "$out/$name"
ln "$tmp/$name.sha256" "$out/$name.sha256"

if [ "$release" = 1 ]; then
    (cd "$tmp" && shasum -a 256 "$source_name" > "$source_name.sha256" && shasum -a 256 -c "$source_name.sha256")
    ln "$tmp/$source_name" "$out/$source_name"
    ln "$tmp/$source_name.sha256" "$out/$source_name.sha256"
fi
echo "Verified output in $out"
