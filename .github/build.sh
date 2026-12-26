#!/usr/bin/env bash
# Builds the release archive: build.sh VERSION OUTPUT_DIR
set -euo pipefail
version="$1" out="$2"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "build: '$version' is not MAJOR.MINOR.PATCH" >&2; exit 1; }
name="lazycontainer-darwin-arm64.tar.gz"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$out"
CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build -trimpath -ldflags "-s -w -X main.version=$version" -o "$stage/lazycontainer" ./cmd/lazycontainer
cp LICENSE README.md "$stage/"
tar -czf "$out/$name" -C "$stage" lazycontainer LICENSE README.md
(cd "$out" && shasum -a 256 "$name" > "$name.sha256")
