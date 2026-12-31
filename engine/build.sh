#!/usr/bin/env bash
# Builds the engine into engine/out: the program for the Mac, signed so that it may
# start VMs, its library, and the ramdisk with the program that runs inside them.
#
# Needs Blood (~/.blood/bin) and lld (brew install lld).
# The first build downloads the link libraries from Alpine.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.blood/bin:$PATH"
out="$PWD/out"
mkdir -p "$out"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
source ./fetch.sh

# The mark has the version in its name, so that a new one also replaces what an older checkout has.
if [[ ! -f musl/.musl-dev-1.2.6-r9 ]]; then
  repo=https://dl-cdn.alpinelinux.org/alpine/v3.25/main/aarch64
  fetch musl-dev-1.2.6-r9.apk "$repo/musl-dev-1.2.6-r9.apk" 27fa499db0309fe7e44be2e60491fcd70b4011b52c4ec3dc92714c7e043c511c
  fetch gcc-15.2.0-r9.apk "$repo/gcc-15.2.0-r9.apk" 74eaab24cd8cc657bb1294db398c3e4848503e575caf3cd6d4b794823fcc48dc
  fetch libgcc-static-15.2.0-r9.apk "$repo/libgcc-static-15.2.0-r9.apk" 430d9bf8e23b7361e98b792d99dabff9ea0a380ac548a7b36b178cd5bff1776d
  lib=musl/usr/lib/aarch64-linux-musl
  gcc="$stage/usr/lib/gcc/aarch64-alpine-linux-musl/15.2.0"
  mkdir -p "$lib" musl/usr/include
  tar xf "$out/cache/musl-dev-1.2.6-r9.apk" -C "$stage" usr/include usr/lib
  for package in gcc libgcc-static; do
    tar xf "$out/cache/$package-15.2.0-r9.apk" -C "$stage" usr/lib/gcc
  done
  cp "$stage"/usr/lib/*.o "$stage"/usr/lib/*.a "$gcc"/libgcc*.a "$gcc"/crt*.o "$lib/"
  cp -R "$stage/usr/include/." musl/usr/include/
  touch musl/.musl-dev-1.2.6-r9
fi

blood pkg fetch >/dev/null
# Not --opt z: that moves each piece of code which comes twice into a function of its own, out of the paths that have to be
# fast as well. The more there is in this program, the slower they get. With s, `docker run` takes a fifth less, `docker exec`
# a third less, and an idle workspace 3 MB more.
(cd guest && BLOOD_MUSL_SYSROOT="$PWD/../musl" blood build guest.main --target aarch64-unknown-linux-musl --opt s --lto full -o "$stage/init")
# Callers such as setup.sh set umask 077; init runs as --init inside non-root containers too.
chmod 755 "$stage/init"
(cd "$stage" && echo init | cpio -o -H newc -R 0:0 2>/dev/null) > "$out/ramdisk"
[[ ! -f "$out/gpu/guest/glibc.so" ]] || gpu/ramdisk.sh

# Homebrew writes a longer install name into the library, so its header needs room.
# The library goes in place by rename: running VMs keep the old file.
mkdir -p host/lib
(cd pair && blood build pair --release --emit staticlib -o "$stage/pair.a")
clang -dynamiclib -mmacosx-version-min=15.0 -install_name @rpath/libboxcrane.dylib \
  -Wl,-headerpad_max_install_names,-dead_strip,-x,-exported_symbol,_boxcrane_socketpair \
  -o "$stage/libboxcrane.dylib" pair/table.c "$stage/pair.a"
codesign --sign - --force "$stage/libboxcrane.dylib"
cp "$stage/libboxcrane.dylib" host/lib/
mv -f "$stage/libboxcrane.dylib" "$out/"

(cd host && blood build engine.main --release --lto thin -o "$out/boxcrane-vm")
codesign --sign - --force --entitlements host/engine.entitlements "$out/boxcrane-vm"
codesign --verify "$out/boxcrane-vm"
# Without the first of these every VM still works, but Apple's framework runs it, and slower.
rights="$(codesign -d --entitlements - --xml "$out/boxcrane-vm" 2>/dev/null)"
for right in hypervisor virtualization; do
  [[ "$rights" == *"com.apple.security.$right"* ]] || { echo "build: boxcrane-vm has no permission com.apple.security.$right" >&2; exit 1; }
done
[[ "$(DYLD_PRINT_INTERPOSING=1 "$out/boxcrane-vm" 2>&1)" == *"libboxcrane.dylib has interposed '_socketpair'"* ]] || { echo "build: libboxcrane.dylib does not replace socketpair in boxcrane-vm" >&2; exit 1; }
cp ubuntu/start "$out/ubuntu-start"
