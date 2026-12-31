#!/usr/bin/env bash
# Package the 16 KB Linux kernel, the sparse-compressed Ubuntu 24.04 ARM64 and
# Alpine base images, the GPU pack and SHA256SUMS for GitHub Releases (`bx init` and
# `bx gpu install` download these assets).
#
# Usage: engine/release-images.sh [OUTPUT_DIR]
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out="${1:-../dist/images}"
mkdir -p "$out"

[[ -f out/kernel && -f out/ubuntu.img ]] || {
  echo 'Run engine/agents.sh first to build out/kernel and out/ubuntu.img.' >&2
  exit 1
}
# Without it `boxcrane vm` cannot start on any Mac that installed the release.
[[ -f out/alpine.img ]] || {
  echo 'Run engine/setup.sh first to build out/alpine.img.' >&2
  exit 1
}
command -v zstd >/dev/null 2>&1 || {
  echo 'Install zstd first (brew install zstd).' >&2
  exit 1
}

# out/kernel may be older than kernel.defconfig or kernel.patch.
./kernel.sh
cp -f out/kernel "$out/kernel"
zstd -T0 -19 -f -o "$out/ubuntu.img.zst" out/ubuntu.img
zstd -T0 -19 -f -o "$out/alpine.img.zst" out/alpine.img
gpu/build.sh
gpu/pack.sh "$out"
(
  cd "$out"
  shasum -a 256 kernel ubuntu.img.zst alpine.img.zst boxcrane-gpu-darwin-arm64.tar.gz > SHA256SUMS
)
echo "Packaged release images in $out:"
ls -lh "$out/kernel" "$out/ubuntu.img.zst" "$out/alpine.img.zst" "$out/boxcrane-gpu-darwin-arm64.tar.gz" "$out/SHA256SUMS"
