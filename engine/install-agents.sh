#!/usr/bin/env bash
# Install a private copy of the built workspace runtime, independent of the
# checkout and of any Homebrew boxcrane. All guest disks stay in place.
set -euo pipefail
umask 077
cd "$(dirname "$0")/out"
runtime="$HOME/.local/share/boxcrane/agents"
bin="$HOME/.local/bin/bx"
if [[ -L "$bin" || -e "$bin" ]] && [[ "$(readlink "$bin" || true)" != "$runtime/bx" ]]; then
  echo "Refusing to replace $bin. Use engine/out/boxcrane machine instead." >&2
  exit 1
fi
mkdir -p "$runtime" "$(dirname "$bin")"
if [[ "$(stat -f %d ubuntu.img)" != "$(stat -f %d "$runtime")" ]]; then
  echo 'Build on the same APFS volume as your home directory.' >&2
  exit 1
fi
stage="$(mktemp -d "$runtime/.install.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
cp -c kernel ramdisk boxcrane boxcrane-vm libboxcrane.dylib ubuntu-start ubuntu.img alpine.img "$stage/"
codesign --verify "$stage/boxcrane-vm"
codesign --verify "$stage/libboxcrane.dylib"
# Called by this name, boxcrane is bx. Some disks know no hard links.
ln "$stage/boxcrane" "$stage/bx" 2>/dev/null || cp "$stage/boxcrane" "$stage/bx"
mv -f "$stage"/* "$runtime/"
[[ -L "$bin" ]] || ln -s "$runtime/bx" "$bin"
echo "Installed $bin. Run bx start dev or bx --help."
