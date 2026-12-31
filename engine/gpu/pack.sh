#!/usr/bin/env bash
# Packs out/gpu, which build.sh has made, into the archive that `bx gpu install` gets.
#
#   gpu/pack.sh OUTPUT_DIR
set -euo pipefail
output="$(cd "$1" && pwd)"
cd "$(dirname "$0")/../out/gpu"
files=(VERSION LICENSES.txt capset kernel-gpu libMoltenVK.dylib ramdisk-gpu worker.sb worker/boxcrane-gpu)
for file in "${files[@]}"; do [[ -s "$file" ]] || { echo "Run engine/gpu/build.sh first: there is no $file." >&2; exit 1; }; done
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/gpu/worker"
for file in "${files[@]}"; do cp -c "$file" "$stage/gpu/$file"; done
chmod 755 "$stage/gpu" "$stage/gpu/worker" "$stage/gpu/worker/boxcrane-gpu"
chmod 644 "$stage"/gpu/{VERSION,LICENSES.txt,capset,kernel-gpu,libMoltenVK.dylib,ramdisk-gpu,worker.sb}
codesign --verify "$stage/gpu/worker/boxcrane-gpu"
codesign --verify "$stage/gpu/libMoltenVK.dylib"
# No names of this Mac, and nothing that only macOS would know.
COPYFILE_DISABLE=1 tar --uid 0 --gid 0 --uname root --gname wheel --no-xattrs -czf "$output/boxcrane-gpu-darwin-arm64.tar.gz" -C "$stage" gpu
