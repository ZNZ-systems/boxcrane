#!/usr/bin/env bash
# Builds the Apple silicon Blood release archive: build.sh VERSION OUTPUT_DIR
set -euo pipefail
version="$1" out="$2"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "build: '$version' is not MAJOR.MINOR.PATCH" >&2; exit 1; }
[[ "$(uname -sm)" == "Darwin arm64" ]] || { echo "build: release archives must be built on Apple silicon macOS" >&2; exit 1; }

export PATH="$HOME/.blood/bin:$PATH"
name="boxcrane-darwin-arm64.tar.gz"
stage="$(mktemp -d)"
saved_version="$(mktemp)"
cp src/version.blood "$saved_version"
cleanup() {
  cp "$saved_version" src/version.blood
  rm -rf "$stage" "$saved_version"
}
trap cleanup EXIT

mkdir -p "$out"
cat > src/version.blood <<EOF
/// Release builds replace this constant with the tag version.
namespace boxcrane

pub const VERSION: str = "$version"
EOF

blood pkg fetch
blood build --release --lto thin -o "$stage/boxcrane"

engine/build.sh
cp engine/out/boxcrane-vm engine/out/libboxcrane.dylib engine/out/ramdisk engine/out/ubuntu-start "$stage/"
codesign --verify "$stage/boxcrane-vm"
codesign --verify "$stage/libboxcrane.dylib"

cat >"$stage/bx" <<'SCRIPT'
#!/bin/sh
export BOXCRANE_BX=1
dir="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
exec "$dir/boxcrane" machine "$@"
SCRIPT
chmod 755 "$stage/bx"

mkdir -p "$stage/skills/boxcrane"
cp skills/boxcrane/SKILL.md "$stage/skills/boxcrane/SKILL.md"

cp LICENSE README.md "$stage/"
tar -czf "$out/$name" -C "$stage" boxcrane bx boxcrane-vm libboxcrane.dylib ramdisk ubuntu-start skills LICENSE README.md
(cd "$out" && shasum -a 256 "$name" > "$name.sha256")
