#!/bin/bash
# Draws the app icon and saves it as macos/icon/AppIcon.icns.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
WORK="$(mktemp -d)"
SET="$WORK/AppIcon.iconset"
mkdir "$SET"
swift "$DIR/draw_icon.swift" "$WORK/icon.png"
for size in 16 32 128 256 512; do
    sips -z $size $size "$WORK/icon.png" --out "$SET/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z $double $double "$WORK/icon.png" --out "$SET/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$DIR/AppIcon.icns"
echo "$WORK/icon.png"
