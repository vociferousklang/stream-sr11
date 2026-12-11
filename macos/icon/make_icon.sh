#!/bin/bash
# Draws the app icon and saves it as macos/icon/AppIcon.icns, and compiles
# AppIcon.icon into macos/icon/Assets.car. Needs Xcode, for actool.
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

# macOS 26 and later can show dark icons, and then paints the plate of a plain
# .icns black at some sizes. AppIcon.icon is the same mark with its navy plate
# fixed for both looks. AppIcon.icns stays in the app as the fallback.
mkdir "$WORK/compiled"
xcrun actool "$DIR/AppIcon.icon" --compile "$WORK/compiled" --app-icon AppIcon \
    --platform macosx --minimum-deployment-target 14.0 \
    --output-partial-info-plist "$WORK/compiled/info.plist" >/dev/null
cp "$WORK/compiled/Assets.car" "$DIR/Assets.car"
echo "$WORK/icon.png"
