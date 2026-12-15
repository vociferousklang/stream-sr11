#!/bin/bash
# Builds and runs the offline Tracks table regression check (Build 18 crash).
# Usage: run_tracks_table_check.sh [tracks|content] [runs]
# Needs no SR11, network or permissions; opens no visible window.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
MODE="${1:-tracks}"
RUNS="${2:-3}"
OUT="$(mktemp -d "${TMPDIR:-/tmp}/sr11-ui-check.XXXXXX")"
trap 'rm -rf "$OUT"' EXIT

cd "$DIR"
swift build --product StreamSR11 >/dev/null
CORE="$DIR/.build/debug"
sources=()
for f in "$DIR"/Sources/StreamSR11/*.swift; do
    [[ "$f" == */StreamSR11App.swift ]] || sources+=("$f")
done
swiftc -target arm64-apple-macosx14.0 -Onone -I "$CORE" "$CORE/StreamSR11Core.o" \
    "${sources[@]}" "$DIR/ui-checks/TracksTableCheck.swift" -o "$OUT/TracksTableCheck"

failed=0
for run in $(seq 1 "$RUNS"); do
    if STREAMSR11_OFFLINE_ONLY=1 "$OUT/TracksTableCheck" "$MODE" >"$OUT/run.log" 2>&1; then
        echo "run $run: $(tail -1 "$OUT/run.log")"
    else
        status=$?
        echo "run $run: FAIL (exit $status): $(grep -m1 -E 'Fatal error|FAIL' "$OUT/run.log" || tail -1 "$OUT/run.log")"
        failed=$((failed + 1))
    fi
done
[ "$failed" -eq 0 ] || { echo "$failed of $RUNS runs failed." >&2; exit 1; }
echo "All $RUNS runs passed ($MODE)."
