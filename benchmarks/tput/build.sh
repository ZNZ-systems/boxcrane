#!/bin/bash
# Builds stream.c into bin/: for this machine, and on a Mac with lld (brew install lld) also as
# static Linux programs for arm64 and x86_64. On Linux it links statically, for use in a container.
set -euo pipefail
cd "$(dirname "$0")"; mkdir -p bin
if [[ "$(uname -s)" == Linux ]]; then
  name=arm64; [[ "$(uname -m)" == x86_64 ]] && name=amd64
  cc -O3 -Wall -static -o "bin/stream-linux-$name" stream.c; file bin/* || ls -l bin; exit
fi
cc -O3 -Wall -o bin/stream-darwin stream.c
command -v ld.lld >/dev/null || { echo "Without lld: the Linux programs were not built."; exit 0; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
# musl and libgcc from Alpine 3.25, the versions that engine/build.sh uses.
fetch() { # ARCHITECTURE PACKAGE SHA256
  mkdir -p "$tmp/$1"; curl -fsSL -o "$tmp/$1/$2.apk" "https://dl-cdn.alpinelinux.org/alpine/v3.25/main/$1/$2.apk"
  echo "$3  $tmp/$1/$2.apk" | shasum -a 256 -c - >/dev/null; tar xzf "$tmp/$1/$2.apk" -C "$tmp/$1" usr 2>/dev/null
}
fetch aarch64 musl-dev-1.2.6-r7 65ae46cabebe8c72e99a81ffcdff53529b4850877dc362e4571f4879e9693cd7
fetch aarch64 libgcc-static-15.2.0-r9 430d9bf8e23b7361e98b792d99dabff9ea0a380ac548a7b36b178cd5bff1776d
fetch x86_64 musl-dev-1.2.6-r7 4919412b97031273abfb67a863b51a93b3cdbd7e76e8740d73a9409660c4843d
for arch in aarch64 x86_64; do
  usr="$tmp/$arch/usr" name=arm64 extra=-mno-outline-atomics; [[ $arch == x86_64 ]] && name=amd64 extra=
  clang --target=$arch-linux-musl -O3 -Wall -nostdinc -isystem "$(clang -print-resource-dir)/include" -isystem "$usr/include" \
    -fno-stack-protector $extra -c -o "$tmp/$arch.o" stream.c
  ld.lld -static -s -o "bin/stream-linux-$name" "$usr/lib/crt1.o" "$usr/lib/crti.o" "$tmp/$arch.o" \
    "$usr/lib/libc.a" $(find "$usr" -name libgcc.a) "$usr/lib/libc.a" "$usr/lib/crtn.o"
done
file bin/*
