#!/usr/bin/env bash
# Makes out/gpu/ramdisk-gpu: the usual ramdisk, and behind it an archive with the drivers of
# drivers.sh. Linux unpacks both. ../build.sh calls this too, because the program in the ramdisk
# has to be the one that boxcrane-vm knows.
set -euo pipefail
cd "$(dirname "$0")/.."
out="$PWD/out"
[[ -f "$out/gpu/guest/glibc.so" ]] || { echo 'Run engine/gpu/drivers.sh first.' >&2; exit 1; }
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -m 755 "$stage/gpu"
for file in glibc.so musl.so glibc.json musl.json; do install -m 644 "$out/gpu/guest/$file" "$stage/gpu/$file"; done
# An archive begins at a multiple of 4. cpio fills each one up to 512.
(($(stat -f %z "$out/ramdisk") % 4 == 0)) || { echo 'out/ramdisk has a strange length.' >&2; exit 1; }
{
  cat "$out/ramdisk"
  (cd "$stage" && printf '%s\n' gpu gpu/glibc.so gpu/musl.so gpu/glibc.json gpu/musl.json | cpio -o -H newc -R 0:0 2>/dev/null)
} > "$out/gpu/ramdisk-gpu.new"
mv -f "$out/gpu/ramdisk-gpu.new" "$out/gpu/ramdisk-gpu"
