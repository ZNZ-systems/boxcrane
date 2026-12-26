#!/bin/sh
# Installs the latest lazycontainer release to ~/.local/bin, or to
# $LAZYCONTAINER_INSTALL_DIR.
set -eu

repo="pzep1/lazycontainer"
dir="${LAZYCONTAINER_INSTALL_DIR:-$HOME/.local/bin}"

fail() { echo "lazycontainer: $1" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "this needs macOS"
[ "$(uname -m)" = "arm64" ] || fail "this needs an Apple silicon Mac"

base="${LAZYCONTAINER_BASE_URL:-https://github.com/$repo/releases/latest/download}"
archive="lazycontainer-darwin-arm64.tar.gz"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

curl -fsSL "$base/$archive" -o "$tmp/$archive" || fail "the download failed"
curl -fsSL "$base/$archive.sha256" -o "$tmp/$archive.sha256" || fail "the checksum could not be downloaded"
(cd "$tmp" && shasum -a 256 -c "$archive.sha256" >/dev/null 2>&1) || fail "the download is damaged: its checksum does not match"

mkdir "$tmp/out"
tar -xzf "$tmp/$archive" -C "$tmp/out" lazycontainer
mkdir -p "$dir"
mv -f "$tmp/out/lazycontainer" "$dir/lazycontainer"
echo "Installed $("$dir/lazycontainer" --version) to $dir"

case ":$PATH:" in
  *":$dir:"*) ;;
  *) echo "Add $dir to your PATH to run it by name." ;;
esac
command -v container >/dev/null 2>&1 || echo "Apple's container is not installed yet: brew install container. Until then, try: lazycontainer --demo"
