#!/bin/bash
# Downloads the Python, defusedxml, Pillow and Mutagen that go inside the app and checks
# each against its published fingerprint. Everything stays in macos/vendor;
# the Mac's own Python is not used or changed.
#
# To update one: change its line here, run this again, then run the tests.
set -euo pipefail

VENDOR="$(cd "$(dirname "$0")" && pwd)/vendor"
DOWNLOADS="$VENDOR/downloads"
mkdir -p "$DOWNLOADS"

PYTHON_FILE="cpython-3.14.11+20261210-aarch64-apple-darwin-install_only_stripped.tar.gz"
PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261210/${PYTHON_FILE/+/%2B}"
PYTHON_SHA256="4c7cca8b18841a8eff308650f91a5655ec32671a09e8a15551f388aefc93f85e"

PILLOW_FILE="pillow-13.0.0-cp314-cp314-macosx_11_0_arm64.whl"
PILLOW_URL="https://files.pythonhosted.org/packages/b5/f4/0bf6f1ac9ba7ee2ffe9914aeb410a1035a0c1a3c42f122388d7fc950bc4b/$PILLOW_FILE"
PILLOW_SHA256="d9b0a2bee3f3e03e9f29057aedb807dbf1e1d96ee1b9d0f422d9db6c8583271d"

MUTAGEN_FILE="mutagen-1.48.1-py3-none-any.whl"
MUTAGEN_URL="https://files.pythonhosted.org/packages/47/d8/a29e4e3991765e7ce4ed1f7e4074fe1ba9da03e0048639734de60f9cadb9/$MUTAGEN_FILE"
MUTAGEN_SHA256="4f077fe87d3fc7fba259aa63d8c026b18382ca6a42ef37c61e16f1b1b5b82fe7"

XML_FILE="defusedxml-0.7.1-py2.py3-none-any.whl"
XML_URL="https://files.pythonhosted.org/packages/07/6c/aa3f2f849e01cb6a001cd8554a88d4c77c5c1a31c95bdf1cf9301e6d9ef4/$XML_FILE"
XML_SHA256="a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61"

matches() {
    [ "$(shasum -a 256 "$1" | cut -d' ' -f1)" = "$2" ]
}

fetch() {
    local file="$DOWNLOADS/$1" url="$2" sha256="$3"
    if [ -f "$file" ] && matches "$file" "$sha256"; then
        echo "Already here: $1"
        return
    fi
    curl --fail --location --silent --show-error --proto '=https' \
        --proto-redir '=https' --output "$file.part" "$url"
    if ! matches "$file.part" "$sha256"; then
        echo "$1 does not match its fingerprint; not using it." >&2
        exit 1
    fi
    mv "$file.part" "$file"
    echo "Downloaded and checked: $1"
}

fetch "$PYTHON_FILE" "$PYTHON_URL" "$PYTHON_SHA256"
fetch "$PILLOW_FILE" "$PILLOW_URL" "$PILLOW_SHA256"
fetch "$XML_FILE" "$XML_URL" "$XML_SHA256"
fetch "$MUTAGEN_FILE" "$MUTAGEN_URL" "$MUTAGEN_SHA256"

STAGE="$(mktemp -d "$VENDOR/stage.XXXXXX")"
tar -xzf "$DOWNLOADS/$PYTHON_FILE" -C "$STAGE"
(cd "$STAGE" && python/bin/python3 -I -B -m pip install --quiet \
    --disable-pip-version-check --no-index --no-deps --no-compile \
    "$DOWNLOADS/$PILLOW_FILE" "$DOWNLOADS/$MUTAGEN_FILE" "$DOWNLOADS/$XML_FILE")

if [ -e "$VENDOR/python" ]; then
    mv "$VENDOR/python" "$STAGE/previous"
fi
mv "$STAGE/python" "$VENDOR/python"
rmdir "$STAGE" 2>/dev/null || true  # kept when it holds the previous copy
"$VENDOR/python/bin/python3" -I -B -c \
    'from defusedxml import ElementTree; import sys, PIL, mutagen; print("Ready: Python", sys.version.split()[0], "Pillow", PIL.__version__, "Mutagen", mutagen.version_string)'
