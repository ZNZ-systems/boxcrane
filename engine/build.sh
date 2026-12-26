#!/usr/bin/env bash
# Builds the engine into engine/out: the program for the Mac, signed so that it may
# start VMs, and the ramdisk with the program that runs inside them.
#
# Needs Blood (~/.blood/bin), lld (brew install lld) and musl for Linux on arm64.
# The first build takes musl from an Alpine container and keeps it in engine/musl.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.blood/bin:$PATH"
out="$PWD/out"
mkdir -p "$out"

if [[ ! -f musl/usr/lib/aarch64-linux-musl/libc.a ]]; then
  echo "getting musl"
  mkdir -p musl
  container run --rm --volume "$PWD/musl:/out" alpine sh -c '
    apk add -q musl-dev gcc
    lib=/out/usr/lib/aarch64-linux-musl
    gcc="$(dirname "$(gcc -print-libgcc-file-name)")"
    mkdir -p "$lib" /out/usr/include
    cp /usr/lib/*.o /usr/lib/lib*.a "$gcc"/libgcc.a "$gcc"/libgcc_eh.a "$gcc"/crtbegin*.o "$gcc"/crtend*.o "$lib/"
    cp -r /usr/include/* /out/usr/include/' >/dev/null
fi

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
(cd guest && BLOOD_MUSL_SYSROOT="$PWD/../musl" blood build guest.main --target aarch64-unknown-linux-musl -o "$stage/init")
(cd "$stage" && echo init | cpio -o -H newc 2>/dev/null) > "$out/ramdisk"

(cd host && blood pkg fetch >/dev/null && blood build engine.main -o "$out/engine")
codesign --sign - --force --entitlements host/engine.entitlements "$out/engine"
ls -l "$out"
