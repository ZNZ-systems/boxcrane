#!/usr/bin/env bash
# Optional developer setup for a running Boxcrane Ubuntu machine.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# != 1 ]]; then echo 'Usage: engine/blood-tools.sh NAME' >&2; exit 2; fi
out/boxcrane machine exec "$1" -- bash -se <<'GUEST'
set -uo pipefail
sudo -n apt-get -qq update
sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends clang lld
installer="$(mktemp)"
trap 'rm -f "$installer"' EXIT
curl -fsSL --retry 3 https://raw.githubusercontent.com/anomalyco/blood/v0.0.23/tools/install/install.sh -o "$installer"
echo "efcfc001edd1fe2ca77705a0efbed7b780ce7efc7516ed6d64ec13699e1c6fc3  $installer" | sha256sum -c -
sh "$installer" --version 0.0.23
# SSH commands read .bashrc up to its interactive-only guard.
if ! grep -qF '# Boxcrane Blood tools' ~/.bashrc; then
  sed -i '1i export PATH="$HOME/.blood/bin:$PATH" # Boxcrane Blood tools' ~/.bashrc
fi
GUEST
out/boxcrane machine exec "$1" -- blood --version
