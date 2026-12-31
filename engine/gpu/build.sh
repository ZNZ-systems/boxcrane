#!/usr/bin/env bash
# Builds what a VM with a GPU needs besides the rest of Boxcrane, into out/gpu:
#
#   worker/boxcrane-gpu   the process on the Mac that runs the Vulkan of one program in a VM.
#                         It is upstream's virglrenderer with the few patches in patches/.
#   libMoltenVK.dylib     the Vulkan driver that it loads, on Metal
#   worker.sb, capset     its sandbox, and what Linux is told about it
#   kernel-gpu            see ../kernel.sh
#   ramdisk-gpu           the usual ramdisk and the drivers for programs in the VM, see drivers.sh
#
#   gpu/build.sh [--force]
#
# Needs Xcode, not only its command line tools, and a Python from 3.10 on, which PYTHON can name.
# ../agents.sh has to have run, for the ramdisk and for a Linux to build in (or name one in BUILDER, see
# ../builder.sh, and run only ../build.sh). Nothing of this goes into the main archive: pack.sh makes a download
# of its own of it.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$PATH"
out="$PWD/out"
made="$out/gpu"
[[ -f "$out/ramdisk" ]] || { echo 'Run engine/agents.sh first.' >&2; exit 1; }
mkdir -p "$made/worker" "$out/cache"

# Both have no release with what we need: that a guest and the GPU can use the same memory.
virgl=605ec0aa315efe8d703a391f81de7b627c7bf986 # 28 December 2026
moltenvk=5189f8de86ec365860f63bf1da736815cfaea5cd # 13 October 2026

# A commit names all that is in it, so there is no other checksum to compare.
source_of() { # folder, address, commit
  git init -q "$1"
  git -C "$1" fetch -q --depth 1 "$2" "$3"
  git -C "$1" checkout -q FETCH_HEAD
  [[ "$(git -C "$1" rev-parse HEAD)" == "$3" ]] || { echo "$2 has no commit $3" >&2; exit 1; }
}

# What was built from the same sources, patches and script is taken from the cache.
key="$({ echo "$virgl $moltenvk"; cat gpu/build.sh gpu/patches/*.patch; } | shasum -a 256 | cut -d' ' -f1)"
cached="$out/cache/gpu-$key"
if [[ "${1:-}" == --force || ! -d "$cached" ]]; then
  stage="$(mktemp -d "$out/gbuild.XXXXXXXX")"
  trap 'rm -rf "$stage"' EXIT
  python=''
  for name in "${PYTHON:-python3}" python3.14 python3.13 python3.12 /opt/homebrew/bin/python3; do
    if "$name" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then python="$name"; break; fi
  done
  [[ -n "$python" ]] || { echo 'Install a newer Python (brew install python), or name one in PYTHON.' >&2; exit 1; }
  "$python" -m venv "$stage/tools"
  "$stage/tools/bin/pip" -q install meson==1.13.1 ninja==1.13.2 mako==1.3.12 pyyaml==6.0.3 cmake==4.5.2
  export PATH="$stage/tools/bin:$PATH"

  source_of "$stage/virgl" https://gitlab.freedesktop.org/virgl/virglrenderer.git "$virgl"
  for patch in gpu/patches/*.patch; do git -C "$stage/virgl" apply "$PWD/$patch"; done
  # Only Vulkan. Without OpenGL it needs no library but macOS's own. Its assertions stay on: in
  # there, to end is always better than to go on.
  meson setup "$stage/virgl-build" "$stage/virgl" -Dvenus=true -Dvrend=false --buildtype=release -Db_ndebug=false --default-library=static \
    "-Dc_args=-mmacosx-version-min=26.0" "-Dc_link_args=-mmacosx-version-min=26.0" > "$stage/virgl.log" || { tail -30 "$stage/virgl.log" >&2; exit 1; }
  ninja -C "$stage/virgl-build" server/virgl_render_server >> "$stage/virgl.log" || { tail -30 "$stage/virgl.log" >&2; exit 1; }

  source_of "$stage/MoltenVK" https://github.com/KhronosGroup/MoltenVK.git "$moltenvk"
  (
    cd "$stage/MoltenVK"
    # Joined, because bash does not stop at an error in here.
    ./fetchDependencies --macos > ../moltenvk.log 2>&1 &&
      xcodebuild build -quiet -project MoltenVKPackaging.xcodeproj -scheme 'MoltenVK Package (macOS only)' -destination 'generic/platform=macOS' \
        -derivedDataPath ../moltenvk-build ARCHS=arm64 ONLY_ACTIVE_ARCH=NO >> ../moltenvk.log 2>&1
  ) || { tail -30 "$stage/moltenvk.log" >&2; exit 1; }

  new="$stage/new"
  mkdir -p "$new"
  strip -x -o "$new/boxcrane-gpu" "$stage/virgl-build/server/virgl_render_server"
  library="$(find "$stage/MoltenVK/Package/Release/MoltenVK" -name libMoltenVK.dylib | head -1)"
  strip -x -o "$new/libMoltenVK.dylib" "$library"
  # No permissions, above all not the ones of boxcrane-vm.
  codesign --sign - --force --identifier boxcrane-gpu "$new/boxcrane-gpu"
  codesign --sign - --force "$new/libMoltenVK.dylib"
  "$new/boxcrane-gpu" --capset > "$new/capset"
  {
    echo 'boxcrane-gpu is virglrenderer (https://gitlab.freedesktop.org/virgl/virglrenderer), changed as in engine/gpu/patches of Boxcrane.'
    echo
    cat "$stage/virgl/COPYING"
    printf '\n\nlibMoltenVK.dylib is MoltenVK (https://github.com/KhronosGroup/MoltenVK), with parts of the projects below.\n\n'
    cat "$stage/MoltenVK/LICENSE"
    for license in "$stage"/MoltenVK/External/*/LICENSE*; do [[ -f "$license" ]] || continue; printf '\n\n%s\n\n' "$(basename "$(dirname "$license")")"; cat "$license"; done
    printf '\n\nThe Vulkan drivers in ramdisk-gpu are Mesa (https://mesa3d.org) with libdrm, both under the MIT license:\n\n'
    cat gpu/LICENSE.mesa
  } > "$new/LICENSES.txt"
  rm -rf "$cached"
  mv "$new" "$cached"
fi

# It may load nothing but macOS's own libraries.
for file in boxcrane-gpu libMoltenVK.dylib; do
  strange="$(otool -L "$cached/$file" | tail -n +2 | awk '{print $1}' | grep -vE '^(/usr/lib/|/System/Library/|@rpath/libMoltenVK.dylib)' || true)"
  [[ -z "$strange" ]] || { echo "build: $file needs $strange" >&2; exit 1; }
done
[[ "$(stat -f %z "$cached/capset")" == 160 ]] || { echo 'build: the capability set has another size than hv/render.blood expects' >&2; exit 1; }

./kernel.sh --gpu
gpu/drivers.sh

# Everything is there, so nothing of an older pack stays beside it. Without VERSION it is no pack, see pack.sh.
rm -f "$made/VERSION"
# In place by rename: VMs that run keep the old files.
place() { cp -c "$1" "$2.new" && mv -f "$2.new" "$2"; }
place "$cached/boxcrane-gpu" "$made/worker/boxcrane-gpu"
for file in libMoltenVK.dylib capset LICENSES.txt; do place "$cached/$file" "$made/$file"; done
place gpu/worker.sb "$made/worker.sb"
place "$out/kernel-gpu" "$made/kernel-gpu"
gpu/ramdisk.sh
# boxcrane takes only the pack of its own version, see src/gpu.blood.
sed -n 's/.*VERSION: str = "\(.*\)".*/\1/p' ../src/version.blood > "$made/VERSION"
echo "Built the GPU pack -> $made"
