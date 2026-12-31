#!/usr/bin/env bash
# The part of drivers.sh that runs on Linux: builds Mesa's Venus driver for the programs in our
# VMs, once for glibc and once for musl. The current folder has the sources and packages that
# drivers.sh has checked. Any CPU will do, because clang builds for arm64 anywhere.
set -euo pipefail

python3 -m venv tools
tools/bin/pip -q install meson==1.13.1 ninja==1.13.2 mako==1.3.12 pyyaml==6.0.3 packaging==26.3
export PATH="$PWD/tools/bin:$PATH"
mkdir mesa libdrm
tar xf mesa.tar.xz -C mesa --strip-components 1
tar xf libdrm.tar.xz -C libdrm --strip-components 1

# What a program needs to be built for the C library of Debian 10, whose glibc is 2.28. The
# driver then loads in that and in all that came later.
mkdir glibc musl
for package in *.deb; do dpkg-deb -x "$package" glibc; done
# Debian's links begin at the root, which would be that of this computer.
find glibc -type l -lname '/*' | while read -r link; do ln -sfr "glibc$(readlink "$link")" "$link"; done
for package in *.apk; do tar xf "$package" -C musl --warning=no-unknown-keyword --exclude='.*'; done

# musl takes the names of glibc's libraries for its own, so it would load the driver for glibc as well,
# and every program would see two GPUs. So that one needs something that only glibc has, and at once.
echo 'extern const char *gnu_get_libc_version(void); __attribute__((used, retain)) static const char *(*const only_glibc)(void) = gnu_get_libc_version;' > only-glibc.c
echo '__attribute__((used)) static const int nothing;' > only-musl.c

build() { # libc, target
  local root="$PWD/$1" made="$PWD/made-$1"
  # No helper functions for atomics: libgcc of Debian 10 has none, and Apple silicon needs none.
  local flags="'--target=$2', '--sysroot=$root', '-mcpu=apple-m1', '-mno-outline-atomics'"
  cat > "$1.ini" <<INI
[binaries]
c = ['clang', $flags]
cpp = ['clang++', $flags]
c_ld = 'lld'
cpp_ld = 'lld'
ar = 'llvm-ar'
strip = 'llvm-strip'
pkg-config = 'pkg-config'
[properties]
pkg_config_libdir = ['$made/lib/pkgconfig', '$made/share/pkgconfig']
[host_machine]
system = 'linux'
cpu_family = 'aarch64'
cpu = 'aarch64'
endian = 'little'
INI
  meson setup "drm-$1" libdrm --cross-file "$1.ini" --prefix "$made" --libdir lib --buildtype release --default-library static \
    -Dintel=disabled -Dradeon=disabled -Damdgpu=disabled -Dnouveau=disabled -Dvmwgfx=disabled -Dtests=false -Dman-pages=disabled -Dcairo-tests=disabled -Dvalgrind=disabled
  ninja -C "drm-$1" install
  # Only Vulkan over virtio-gpu, and nothing that would need another library of the image.
  clang $(tr -d "',"  <<< "$flags") -fPIC -c -o "only-$1.o" "only-$1.c"
  meson setup "mesa-$1" mesa "-Dc_link_args=$PWD/only-$1.o -Wl,-z,now" "-Dcpp_link_args=$PWD/only-$1.o -Wl,-z,now" --cross-file "$1.ini" --prefix "$made" --libdir lib --buildtype release -Db_ndebug=true \
    -Dvulkan-drivers=virtio -Dgallium-drivers= -Dplatforms= -Dglx=disabled -Degl=disabled -Dgbm=disabled -Dopengl=false -Dgles1=disabled -Dgles2=disabled \
    -Dllvm=disabled -Dxmlconfig=disabled -Dexpat=disabled -Dzstd=disabled -Dzlib=disabled -Dshader-cache=disabled -Ddisplay-info=disabled \
    -Dlibunwind=disabled -Dvalgrind=disabled -Dspirv-tools=disabled -Dvideo-codecs= -Dtools=
  ninja -C "mesa-$1" src/virtio/vulkan/libvulkan_virtio.so
  llvm-strip -o "$1.so" "mesa-$1/src/virtio/vulkan/libvulkan_virtio.so"
}
build glibc aarch64-linux-gnu
build musl aarch64-alpine-linux-musl

# In the images of others there is nothing but their C library to count on.
needed() { llvm-readelf -d "$1" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | sort | tr '\n' ' '; }
bad="$(needed glibc.so | tr ' ' '\n' | grep -vxE 'libc\.so\.6|libm\.so\.6|libdl\.so\.2|libpthread\.so\.0|librt\.so\.1|ld-linux-aarch64\.so\.1|' || true)$(needed musl.so | tr ' ' '\n' | grep -vxE 'libc\.musl-aarch64\.so\.1|' || true)"
[[ -z "$bad" ]] || { echo "The drivers need more than the C library: $bad" >&2; exit 1; }
newest="$(llvm-readelf --dyn-syms glibc.so | grep -o 'GLIBC_2\.[0-9]*' | sort -uV | tail -1)"
[[ "$(printf '%s\n' "$newest" GLIBC_2.28 | sort -V | tail -1)" == GLIBC_2.28 ]] || { echo "glibc.so needs $newest" >&2; exit 1; }
llvm-readelf -r glibc.so | grep gnu_get_libc_version >/dev/null && llvm-readelf -d glibc.so | grep NOW >/dev/null || { echo "glibc.so would load with musl" >&2; exit 1; }
for file in glibc.so musl.so; do
  llvm-readelf --dyn-syms "$file" | grep vk_icdGetInstanceProcAddr >/dev/null || { echo "$file is not a Vulkan driver" >&2; exit 1; }
done
echo "glibc.so: $(stat -c %s glibc.so) bytes, needs $(needed glibc.so)up to $newest. musl.so: $(stat -c %s musl.so) bytes, needs $(needed musl.so)"
