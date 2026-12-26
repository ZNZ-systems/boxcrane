#!/usr/bin/env bash
# Install a self-contained skill. The Boxcrane checkout can move afterwards.
set -euo pipefail
usage() {
  echo "Usage: $0 [--claude|--codex|--both] [--project DIR]"
}
source_dir="$(cd "$(dirname "$0")/../skills/boxcrane" && pwd)"
root="${HOME:?}"
client=both
while (( $# )); do
  case "$1" in
    --claude|--codex|--both) client="${1#--}" ;;
    --project)
      if (( $# < 2 )) || [[ ! -d "$2" ]]; then usage >&2; exit 2; fi
      root="$(cd -- "$2" && pwd)"
      shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

targets=()
if [[ "$client" != codex ]]; then targets+=("$root/.claude/skills/boxcrane"); fi
if [[ "$client" != claude ]]; then targets+=("$root/.agents/skills/boxcrane"); fi

# Check both destinations before writing either.
for dest in "${targets[@]}"; do
  if [[ -L "$dest" ]] || { [[ -e "$dest" ]] && ! diff -qr "$source_dir" "$dest" >/dev/null; }; then
    echo "Refusing to replace $dest. Move it aside before installing the new version." >&2
    exit 1
  fi
done
for dest in "${targets[@]}"; do
  if [[ ! -d "$dest" ]]; then
    mkdir -p "$(dirname "$dest")"
    cp -R "$source_dir" "$dest"
  fi
  echo "Ready: $dest"
done
echo "Open a new session in your project to use the Boxcrane skill."
