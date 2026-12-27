#!/usr/bin/env bash
# Run from a normal user account on Apple silicon or Linux. Never clean the
# caller's checkout. Keep the pnpm store on the same volume as the test.
set -euo pipefail
[[ "$EUID" != 0 && "$HOME" = /* ]] || { echo "Use a non-root account with an absolute HOME." >&2; exit 1; }
umask 077
scratch=$(mktemp -d "$HOME/bx-diskbench.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
cd "$scratch"
mkdir home tools tmp
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$scratch/home" TMPDIR="$scratch/tmp" /bin/bash <<'BENCHMARK'
set -euo pipefail
root=$PWD
rev=076ac40da88dbdc37b3a5a8901934b5e7f67b223
export GIT_CONFIG_NOSYSTEM=1 NUXT_TELEMETRY_DISABLED=1 NEXT_TELEMETRY_DISABLED=1 CHECKPOINT_DISABLE=1
export LANG=C.UTF-8 LC_ALL=C.UTF-8
case "$(uname -sm)" in
  "Darwin arm64")
    export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8
    node=darwin-arm64.tar.gz
    sha=2e89afe6f4e3aa6c7e21c560d8a0453d84807e97850bbb819b998531a22bdfde ;;
  "Linux aarch64")
    node=linux-arm64.tar.xz
    sha=6031d04b98f59ff0f7cb98566f65b115ecd893d3b7870821171708cdbaf7ae6e ;;
  "Linux x86_64")
    node=linux-x64.tar.xz
    sha=83bf07dd343002a26211cf1fcd46a9d9534219aad42ee02847816940bf610a72 ;;
  *) echo "Unsupported OS or architecture" >&2; exit 1 ;;
esac

verify() {
  if [[ $(uname -s) == Darwin ]]; then
    echo "$1  $2" | shasum -a 256 -c -
  else
    echo "$1  $2" | sha256sum -c -
  fi
}
download() {
  curl -fsSL --retry 3 --proto '=https' "$1" -o "$2"
  verify "$3" "$2"
}

download "https://nodejs.org/dist/v22.11.0/node-v22.11.0-$node" "$node" "$sha"
tar xf "$node" --strip-components=1 -C tools
curl -fsSL --retry 3 --proto '=https' https://registry.npmjs.org/pnpm/-/pnpm-10.2.1.tgz -o pnpm.tgz
integrity=OYA1x71pbQugsQpojtVYKFMp0n6plIBKUrrZFn2OOnK8uZP5aZWF08old5rGSUnvQidXpsMRAsEquTLly+XMkg==
[[ "$(openssl dgst -sha512 -binary pnpm.tgz | openssl base64 -A)" == "$integrity" ]] || exit 1
mkdir tools/pnpm
tar xzf pnpm.tgz --strip-components=1 -C tools/pnpm
ln -s ../pnpm/bin/pnpm.cjs tools/bin/pnpm

# Fetch with the system Git. The timed Git only needs local operations.
git init -q suite
git -C suite fetch --depth=1 -q https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm.git "$rev"
git -C suite checkout -q --detach FETCH_HEAD
verify e5060165dd6033896fa073907ad9c30ab395fd582d22121f6df71d74e0c4cead suite/bench.sh
download https://zlib.net/fossils/zlib-1.3.1.tar.gz zlib.tar.gz 9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23
download https://www.kernel.org/pub/software/scm/git/git-2.53.0.tar.xz git.tar.xz 5818bd7d80b061bbbdfec8a433d609dc8818a05991f731ffc4a561e2ca18c653
tar xf zlib.tar.gz
tar xf git.tar.xz
(
  trap 'tail -30 "$root/build.log" >&2' ERR
  cd zlib-1.3.1
  ./configure --static --prefix="$root/zlib"
  make -j4 install
  cd ../git-2.53.0
  make -j4 git NO_CURL=YesPlease NO_GETTEXT=YesPlease NO_EXPAT=YesPlease NO_OPENSSL=YesPlease \
    NO_TCLTK=YesPlease NO_PERL=YesPlease ZLIB_PATH="$root/zlib" prefix="$root/tools"
  cp git "$root/tools/bin/git"
) >build.log

export PATH="$root/tools/bin:$PATH"
hash -r
cd suite
[[ "$(git rev-parse --show-toplevel)" == "$root/suite" && "$(git rev-parse HEAD)" == "$rev" ]] || exit 1
uname -sm
node -v
pnpm -v
git --version
git rev-parse HEAD
pnpm install >../warm.log 2>&1 || { tail -20 ../warm.log >&2; exit 1; }
# Bash 5.3.9 can print a colon instead of a digit at one decimal place.
# Keep the copy outside the worktree because the benchmark runs git clean.
sed 's/^TIMEFORMAT=%1R$/TIMEFORMAT=%6R/' bench.sh > ../precise.sh
bash ../precise.sh 7
[[ -z "$(git status --porcelain)" ]] || exit 1
BENCHMARK
