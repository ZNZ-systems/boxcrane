#!/usr/bin/env bash
# Assemble a runnable Boxcrane directory without Docker, root or Apple container.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="$HOME/.blood/bin:$PATH"
if [[ "$(uname -sm)" != "Darwin arm64" ]]; then
  echo 'Run setup on an Apple silicon Mac from a native shell.' >&2
  exit 1
fi
out="$PWD/out"
mkfs="$(brew --prefix e2fsprogs)/sbin/mke2fs"
[[ -x "$mkfs" ]] || { echo 'Install e2fsprogs with brew install e2fsprogs' >&2; exit 1; }
./build.sh
stage="$(mktemp -d "$out/setup.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
source ./fetch.sh

kernel_hash=dece388830720fe8bddb41552fff5f486240aeece5acc0aebc1812761e3e3f66
custom_hash=""
[[ -f "$out/cache/kernel-16k.sha256" ]] && custom_hash="$(cat "$out/cache/kernel-16k.sha256")"
current_hash=""
[[ -f "$out/kernel" ]] && current_hash="$(shasum -a 256 < "$out/kernel" | cut -d' ' -f1)"
if [[ -z "$current_hash" ]] || [[ "$current_hash" != "$kernel_hash" && ( -z "$custom_hash" || "$current_hash" != "$custom_hash" ) ]]; then
  fetch kata.tar.zst https://github.com/kata-containers/kata-containers/releases/download/4.3.1/kata-static-4.3.1-arm64.tar.zst 2c5bf7cde334ad5307d482f45cceda496f91c9b6b96f5278c47f4f4eac1bbae6
  tar -xOf "$out/cache/kata.tar.zst" ./opt/kata/share/kata-containers/vmlinux-6.18.56-208 > "$stage/kernel"
  [[ "$(shasum -a 256 < "$stage/kernel" | cut -d' ' -f1)" == "$kernel_hash" ]] || { echo 'The kernel has a wrong checksum.' >&2; exit 1; }
  mv "$stage/kernel" "$out/kernel"
fi
fetch alpine.tar.gz https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/aarch64/alpine-minirootfs-3.25.1-aarch64.tar.gz ec3045bc27d4fdb0a6f4405f7f8a71058477832225c03f853f062e949d442964

# Extract the filesystem as Linux root inside an offline VM. No host mounts.
(
  cd "$stage"
  cpio -id < "$out/ramdisk" 2>/dev/null
  tar xf "$out/cache/alpine.tar.gz" ./bin/busybox ./lib/ld-musl-aarch64.so.1
  cp "$out/cache/alpine.tar.gz" rootfs.tar.gz
  printf '%s\n' init bin bin/busybox lib lib/ld-musl-aarch64.so.1 rootfs.tar.gz | cpio -o -H newc > installer 2>/dev/null
  # Linux reads the orphan file block by block whenever it mounts the disk, and mke2fs makes it large
  # enough for a server. 32 blocks are the least. With more CPUs than that, some share a block.
  "$mkfs" -q -F -t ext4 -E lazy_itable_init=0,lazy_journal_init=0,orphan_file_size=128K alpine.img 4G
  "$out/boxcrane-vm" --install "$out/kernel" "$stage/installer" "$stage/alpine.img"
  "${mkfs%/*}/e2fsck" -fn alpine.img
  mv alpine.img "$out/alpine.img"
)
(cd .. && blood pkg fetch && blood build --release -o "$out/boxcrane")
echo 'Ready. Run engine/out/boxcrane vm'
