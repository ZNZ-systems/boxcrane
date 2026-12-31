#!/usr/bin/env bash
# Build the Apple-silicon-tuned 16 KB-page Linux 6.18.71 kernel inside a
# temporary Boxcrane Ubuntu VM. Uses pinned upstream source + engine/kernel.defconfig
# + engine/kernel.patch. Among others, it lets the host see the memory that Linux reports
# as free, and lets Linux receive from the host in larger pieces.
#
#   kernel.sh [--gpu] [--force]
#
# --gpu builds out/kernel-gpu instead, for VMs with a GPU: the same source and patch, and
# kernel.gpu.config on top of the same configuration. It never touches out/kernel.
#
# BUILDER=HOST builds on that Linux computer instead of in a VM, see builder.sh.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out="$PWD/out"
gpu='' force=''
for arg in "$@"; do
  case "$arg" in
    --gpu) gpu=yes ;;
    --force) force=yes ;;
    *) echo "unknown option $arg" >&2; exit 2 ;;
  esac
done

# kernel.patch holds our changes to this source and says why each one is there.
version=6.18.71
source_url="https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-$version.tar.xz"
source_sha=d11c81147c62c5e79497a5b21c53e157cc76ffca768b677f52d8433664896536
configs=(kernel.defconfig) name=kernel key=kernel-16k
[[ -z "$gpu" ]] || { configs+=(kernel.gpu.config); name=kernel-gpu; key=kernel-gpu-16k; }
config_sha="$(cat "${configs[@]}" kernel.patch | shasum -a 256 | cut -d' ' -f1)"
stamp="$out/cache/$key.meta"
cached="$out/cache/$key-$version-$config_sha"

if [[ -z "$force" && -f "$cached" && -f "$stamp" ]] && [[ "$(cat "$stamp")" == "$version:$config_sha" ]]; then
  cp -c "$cached" "$out/$name"
  shasum -a 256 < "$out/$name" | cut -d' ' -f1 > "$out/cache/$key.sha256"
  echo "Using cached 16 KB Apple-silicon $name ($version)."
  exit 0
fi

mkdir -p "$out/cache"
stage="$(mktemp -d "$out/kbuild.XXXXXXXX")"
source ./builder.sh
trap 'end_builder && rm -rf "$stage"' EXIT

source ./fetch.sh
fetch "linux-$version.tar.xz" "$source_url" "$source_sha"

begin_builder bc bison flex libssl-dev libelf-dev clang lld llvm
there 'cat > linux.tar.xz' < "$out/cache/linux-$version.tar.xz"
# Of two lines about the same symbol the last one counts.
cat "${configs[@]}" | there 'cat > defconfig'
there 'cat > patch' < kernel.patch

there 'bash -s' <<'BUILD'
set -euo pipefail
tar xf linux.tar.xz
cd linux-*
git apply ../patch
mkdir -p ../out
cp ../defconfig ../out/.config
make O=../out ARCH=arm64 LLVM=1 olddefconfig >/dev/null
make -j"$(($(nproc) > 16 ? 16 : $(nproc)))" O=../out ARCH=arm64 LLVM=1 KCFLAGS="-mcpu=apple-m1" Image >../build.log 2>&1 || {
  tail -40 ../build.log >&2
  exit 1
}
BUILD

there 'cat out/arch/arm64/boot/Image' < /dev/null > "$stage/Image"
[[ -s "$stage/Image" ]] || { echo 'Kernel build produced an empty Image.' >&2; exit 1; }
there 'cat out/.config' < /dev/null > "$out/cache/$name.config"
end_builder

mv "$stage/Image" "$cached"
cp -c "$cached" "$out/$name"
printf '%s:%s\n' "$version" "$config_sha" > "$stamp"
shasum -a 256 < "$out/$name" | cut -d' ' -f1 > "$out/cache/$key.sha256"
echo "Built 16 KB Apple-silicon $name ($version) -> $out/$name"
