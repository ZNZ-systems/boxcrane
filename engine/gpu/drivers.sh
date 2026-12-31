#!/usr/bin/env bash
# Builds the Vulkan driver that programs in a VM with a GPU load: Mesa's Venus, for glibc and for
# musl, into out/gpu/guest. The images that people use bring none, or one that only loads in that
# image. See drivers-build.sh for what is in it and what it may need.
#
#   gpu/drivers.sh [--force]
#
# BUILDER=HOST builds on that Linux computer instead of in a VM, see ../builder.sh.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
out="$PWD/out"
key="$(cat gpu/drivers.sh gpu/drivers-build.sh | shasum -a 256 | cut -d' ' -f1)"
made="$out/gpu/guest"
if [[ "${1:-}" != --force && -f "$made/glibc.so" && "$(cat "$made/.key" 2>/dev/null)" == "$key" ]]; then
  echo 'The guest drivers are up to date.'
  exit 0
fi
mkdir -p "$out/cache"
stage="$(mktemp -d "$out/kbuild.XXXXXXXX")"
source ./builder.sh
trap 'end_builder && rm -rf "$stage"' EXIT
source ./fetch.sh

debian=https://archive.debian.org/debian/pool/main
alpine=https://dl-cdn.alpinelinux.org/alpine/v3.25/main/aarch64
files=()
get() { fetch "$1" "$2" "$3"; files+=("$1"); }
get mesa.tar.xz https://archive.mesa3d.org/mesa-26.3.3.tar.xz 36d5dd6f96244ceb3ab27e93cd20da63c8c57800151d032955d4d7adc81df025
get libdrm.tar.xz https://dri.freedesktop.org/libdrm/libdrm-2.4.134.tar.xz ac5e74d157830eb8bee44c6a6bf3ad49774ef0dd2a72bdad74a8f20308b52a95
# glibc 2.28 of Debian 10, and what a compiler needs with it.
get libc6_2.28.deb "$debian/g/glibc/libc6_2.28-10+deb10u1_arm64.deb" 09f5e92b1527cdc06b757499bb4d97ddf1b064fc3d163f978e5de18b131cd330
get libc6-dev_2.28.deb "$debian/g/glibc/libc6-dev_2.28-10+deb10u1_arm64.deb" 04097716018288cef8b82339faa1a9847838b89f39574b5b169f4657da8bf269
get linux-libc-dev_4.19.deb "$debian/l/linux/linux-libc-dev_4.19.249-2_arm64.deb" e9a92d71d62655f673433c345a03fecaa4292f93c6572b28fd3d16dcfd1cc7f6
get libgcc-8-dev_8.3.0.deb "$debian/g/gcc-8/libgcc-8-dev_8.3.0-6_arm64.deb" d8385c0106d4ac559ada75b162aecb9d507a67da3ac8742eb32258f501d07c7e
get libgcc1_8.3.0.deb "$debian/g/gcc-8/libgcc1_8.3.0-6_arm64.deb" 2851ac25d12958586c035de5ec4f2fc17272dec48f776dd0dd24c62f62674fd9
get libstdc++-8-dev_8.3.0.deb "$debian/g/gcc-8/libstdc++-8-dev_8.3.0-6_arm64.deb" bb30dd9591c956a7cfed8f5449d82756dbafa91cee644c7309cbe4fa0b9ddaa7
get libstdc++6_8.3.0.deb "$debian/g/gcc-8/libstdc++6_8.3.0-6_arm64.deb" 52cf36333a405867a079a695f6a37cb63558859d7d19cef40fc7d112c39fefd6
# musl of Alpine 3.25. Those of build.sh have no C++ and no headers of Linux.
get musl-1.2.6-r9.apk "$alpine/musl-1.2.6-r9.apk" 0e82253a4e3937157883614bd2f1afc4a7100a0e52c057bddb18c5e5b4af0dd5
get musl-dev-1.2.6-r9.apk "$alpine/musl-dev-1.2.6-r9.apk" 27fa499db0309fe7e44be2e60491fcd70b4011b52c4ec3dc92714c7e043c511c
get gcc-15.2.0-r9.apk "$alpine/gcc-15.2.0-r9.apk" 74eaab24cd8cc657bb1294db398c3e4848503e575caf3cd6d4b794823fcc48dc
get libgcc-static-15.2.0-r9.apk "$alpine/libgcc-static-15.2.0-r9.apk" 430d9bf8e23b7361e98b792d99dabff9ea0a380ac548a7b36b178cd5bff1776d
get libgcc-15.2.0-r9.apk "$alpine/libgcc-15.2.0-r9.apk" d6f0e4e381dc6b91d80d5d9b4754737d31b91397e708a02709eb4bec4fc0c30d
get libstdc++-15.2.0-r9.apk "$alpine/libstdc++-15.2.0-r9.apk" c43039a3fcb19da9d81497b1a6143e77815ad84ec473ca3b63e11de5d8704775
get libstdc++-dev-15.2.0-r9.apk "$alpine/libstdc++-dev-15.2.0-r9.apk" 853da1308ce6f74d8b51fd3418917fe43faa70f7de91e9eff5997c376ec1890e
get linux-headers-7.2.1-r0.apk "$alpine/linux-headers-7.2.1-r0.apk" cd00f781bfefe8d3d54c68231392e7c3d73adeb9bfa6c18a78ff6f9cb0f7f04c

begin_builder bison flex clang lld llvm pkg-config python3-venv binutils xz-utils
COPYFILE_DISABLE=1 tar --no-xattrs -cf - -C "$out/cache" "${files[@]}" | there 'tar xf -'
there 'cat > build.sh' < gpu/drivers-build.sh
there 'bash build.sh > build.log 2>&1 || { tail -60 build.log >&2; exit 1; }; tail -1 build.log' < /dev/null
there 'tar cf - glibc.so musl.so' < /dev/null | tar xf - -C "$stage"
end_builder

# The loader of Vulkan reads all files that VK_DRIVER_FILES names, and goes on without those whose
# driver does not load. So a program gets both, and nobody has to know its C library.
for libc in glibc musl; do
  [[ -s "$stage/$libc.so" ]] || { echo "The build made no $libc.so." >&2; exit 1; }
  printf '{"file_format_version": "1.0.1", "ICD": {"library_path": "/dev/boxcrane-gpu/%s.so", "api_version": "1.4.0", "library_arch": "64"}}\n' "$libc" > "$stage/$libc.json"
done
mkdir -p "$stage/guest" "$out/gpu"
for file in glibc.so musl.so glibc.json musl.json; do install -m 644 "$stage/$file" "$stage/guest/$file"; done
echo "$key" > "$stage/guest/.key"
# All of them or none: ../build.sh takes them if they are there.
rm -rf "$made"
mv "$stage/guest" "$made"
echo "Built the guest drivers -> $made"
