#!/bin/sh
# Installs the latest boxcrane release (boxcrane, bx, boxcrane-vm, its library,
# ramdisk, ubuntu-start, and bundled agent skills) to ~/.local/bin, or $BOXCRANE_INSTALL_DIR.
set -eu

repo="ZNZ-systems/boxcrane"
dir="${BOXCRANE_INSTALL_DIR:-$HOME/.local/bin}"
runtime="${BOXCRANE_RUNTIME_DIR:-$HOME/.local/share/boxcrane/release}"

fail() { echo "boxcrane: $1" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "this needs macOS"
[ "$(uname -m)" = "arm64" ] || fail "this needs an Apple silicon Mac"

base="${BOXCRANE_BASE_URL:-https://github.com/$repo/releases/latest/download}"
archive="boxcrane-darwin-arm64.tar.gz"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

curl -fsSL "$base/$archive" -o "$tmp/$archive" || fail "the download failed"
curl -fsSL "$base/$archive.sha256" -o "$tmp/$archive.sha256" || fail "the checksum could not be downloaded"
(cd "$tmp" && shasum -a 256 -c "$archive.sha256" >/dev/null 2>&1) || fail "the download is damaged: its checksum does not match"

mkdir -p "$tmp/out" "$runtime" "$dir"
tar -xzf "$tmp/$archive" -C "$tmp/out"
for file in boxcrane bx boxcrane-vm libboxcrane.dylib ramdisk ubuntu-start; do
  if [ -e "$tmp/out/$file" ]; then
    mv -f "$tmp/out/$file" "$runtime/$file"
  fi
done
if [ -d "$tmp/out/skills" ]; then
  rm -rf "$runtime/skills"
  mv "$tmp/out/skills" "$runtime/skills"
fi
ln -sf "$runtime/boxcrane" "$dir/boxcrane"
if [ -x "$runtime/bx" ]; then
  ln -sf "$runtime/bx" "$dir/bx"
fi
echo "Installed $("$dir/boxcrane" --version) to $dir"

case ":$PATH:" in
  *":$dir:"*) ;;
  *) echo "Add $dir to your PATH to run boxcrane and bx by name." ;;
esac
command -v zstd >/dev/null 2>&1 || echo "Note: install zstd (brew install zstd) before running bx init."
echo "Next: bx init && bx start dev  (or preview the dashboard with: boxcrane --demo)"
