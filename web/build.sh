#!/usr/bin/env bash
# Builds the browser version of the demo into docs/play, or into the folder given.
# Look at the result with: python3 -m http.server -d docs
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-docs/play}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Bubble Tea needs a few functions added. That happens in a copy, chosen by a
# separate mod file, so that go.mod stays as it is and `go install` keeps working.
library=github.com/charmbracelet/bubbletea
go mod download "$library"
cp -R "$(go list -m -f '{{.Dir}}' "$library")" "$work/bubbletea"
chmod -R u+w "$work/bubbletea"
cp web/patch/tty_js.go "$work/bubbletea/"
cp go.mod go.sum "$work/"
go mod edit -replace "$library=$work/bubbletea" "$work/go.mod"

mkdir -p "$out"
GOOS=js GOARCH=wasm go build -modfile="$work/go.mod" -trimpath -ldflags "-s -w" -o "$work/boxcrane.wasm" ./web
gzip -9 -n -c "$work/boxcrane.wasm" > "$out/boxcrane.wasm.gz"
cp "$(go env GOROOT)/lib/wasm/wasm_exec.js" "$out/"
echo "$out: $(($(wc -c < "$out/boxcrane.wasm.gz") / 1024)) KB"
