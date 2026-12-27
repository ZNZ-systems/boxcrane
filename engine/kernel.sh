#!/usr/bin/env bash
# Build the Apple-silicon-tuned 16 KB-page Linux 6.18.71 kernel inside a
# temporary Boxcrane Ubuntu VM. Uses pinned upstream source + engine/kernel.defconfig
# + engine/kernel.patch. Among others, it lets the host see the memory that Linux reports
# as free, and lets Linux receive from the host in larger pieces.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out="$PWD/out"
[[ -x "$out/boxcrane" && -f "$out/ubuntu.img" && -f "$out/kernel" ]] || {
  echo 'Run engine/agents.sh first to prepare the Ubuntu base disk.' >&2
  exit 1
}

# kernel.patch holds our changes to this source and says why each one is there.
version=6.18.71
source_url="https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-$version.tar.xz"
source_sha=d11c81147c62c5e79497a5b21c53e157cc76ffca768b677f52d8433664896536
config_sha="$(cat kernel.defconfig kernel.patch | shasum -a 256 | cut -d' ' -f1)"
stamp="$out/cache/kernel-16k.meta"
cached="$out/cache/kernel-16k-$version-$config_sha"

if [[ "${1:-}" != "--force" && -f "$cached" && -f "$stamp" ]] && [[ "$(cat "$stamp")" == "$version:$config_sha" ]]; then
  cp -c "$cached" "$out/kernel"
  shasum -a 256 < "$out/kernel" | cut -d' ' -f1 > "$out/cache/kernel-16k.sha256"
  echo "Using cached 16 KB Apple-silicon kernel ($version)."
  exit 0
fi

# Use an isolated temporary machine store so user workspaces stay untouched.
stage="$(mktemp -d "$out/kbuild.XXXXXXXX")"
cleanup() {
  HOME="$stage" "$out/boxcrane" machine stop kbuild >/dev/null 2>&1 || true
  rm -rf "$stage"
}
trap cleanup EXIT

source ./fetch.sh
fetch "linux-$version.tar.xz" "$source_url" "$source_sha"

cpus="$(sysctl -n hw.ncpu 2>/dev/null || echo 8)"
[[ "$cpus" -gt 12 ]] && cpus=12
[[ "$cpus" -lt 2 ]] && cpus=2

HOME="$stage" "$out/boxcrane" machine start kbuild --cpus "$cpus" --memory 8192 --no-docker
HOME="$stage" "$out/boxcrane" machine exec kbuild -- bash -c 'mkdir -p ~/kbuild && cat > ~/kbuild/linux.tar.xz' < "$out/cache/linux-$version.tar.xz"
HOME="$stage" "$out/boxcrane" machine exec kbuild -- bash -c 'cat > ~/kbuild/defconfig' < kernel.defconfig
HOME="$stage" "$out/boxcrane" machine exec kbuild -- bash -c 'cat > ~/kbuild/patch' < kernel.patch

HOME="$stage" "$out/boxcrane" machine exec kbuild -- bash <<'BUILD'
set -euo pipefail
sudo apt-get -qq update
sudo apt-get install -y -qq --no-install-recommends bc bison flex libssl-dev libelf-dev clang lld llvm >/dev/null
cd ~/kbuild
tar xf linux.tar.xz
cd linux-*
git apply ../patch
mkdir -p ../out
cp ../defconfig ../out/.config
make O=../out ARCH=arm64 LLVM=1 olddefconfig >/dev/null
make -j"$(nproc)" O=../out ARCH=arm64 LLVM=1 KCFLAGS="-mcpu=apple-m1" Image >/tmp/kernel-build.log 2>&1 || {
  tail -40 /tmp/kernel-build.log >&2
  exit 1
}
BUILD

HOME="$stage" "$out/boxcrane" machine exec kbuild -- cat /home/agent/kbuild/out/arch/arm64/boot/Image > "$stage/Image"
[[ -s "$stage/Image" ]] || { echo 'Kernel build produced an empty Image.' >&2; exit 1; }
HOME="$stage" "$out/boxcrane" machine stop kbuild

mv "$stage/Image" "$cached"
cp -c "$cached" "$out/kernel"
printf '%s:%s\n' "$version" "$config_sha" > "$stamp"
shasum -a 256 < "$out/kernel" | cut -d' ' -f1 > "$out/cache/kernel-16k.sha256"
echo "Built 16 KB Apple-silicon kernel ($version) -> $out/kernel"
