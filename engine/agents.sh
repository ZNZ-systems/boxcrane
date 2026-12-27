#!/usr/bin/env bash
# Build the optional Ubuntu development disk in a temporary VM.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out="$PWD/out"
if [[ -f "$out/kernel" && -x "$out/boxcrane" ]]; then
  ./build.sh
  export PATH="$HOME/.blood/bin:$PATH"
  (cd .. && blood pkg fetch && blood build --release -o "$out/boxcrane")
else
  ./setup.sh
fi
mkfs="$(brew --prefix e2fsprogs)/sbin/mke2fs"
stage="$(mktemp -d "$out/ubuntu.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
source ./fetch.sh
fetch ubuntu.tar.gz https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/ubuntu-base-24.04.5-base-arm64.tar.gz a91d5a93010193712d346d761372b7c9db6dfcf093893161c64ca107f05914f2
fetch busybox-static.apk https://dl-cdn.alpinelinux.org/alpine/v3.25/main/aarch64/busybox-static-1.38.0-r13.apk 7b67f19e3bda637873475a1e7073c6f5e380ec34e12065865c58b9e308afdbcb
mkdir -p "$stage/opt/boxcrane"
cp ubuntu/network ubuntu/lease ubuntu/provision "$stage/opt/boxcrane/"
(
  cd "$stage"
  cpio -id < "$out/ramdisk" 2>/dev/null
  tar xf "$out/cache/busybox-static.apk" bin/busybox.static
  mv bin/busybox.static bin/busybox
  cp bin/busybox opt/boxcrane/busybox
  chmod 755 opt/boxcrane/* bin/busybox
  COPYFILE_DISABLE=1 tar czf tools.tar.gz --uid 0 --gid 0 opt
  cp "$out/cache/ubuntu.tar.gz" rootfs.tar.gz
  printf '%s\n' init bin bin/busybox rootfs.tar.gz tools.tar.gz | cpio -o -H newc > installer 2>/dev/null
  "$mkfs" -q -F -t ext4 -m 1 -E lazy_itable_init=1,lazy_journal_init=1 ubuntu.img 64G
  "$out/boxcrane-vm" --provision "$out/kernel" "$stage/installer" "$stage/ubuntu.img"
  "${mkfs%/*}/e2fsck" -fn ubuntu.img
  mv ubuntu.img "$out/ubuntu.img"
)
./kernel.sh
echo 'Ready. Run engine/out/boxcrane machine start dev'
