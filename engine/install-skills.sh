#!/usr/bin/env bash
# Install a self-contained skill. The Boxcrane checkout can move afterwards.
set -euo pipefail
usage() {
  echo "Usage: $0 [--claude|--codex|--cursor|--gemini|--both|--all] [--project DIR]"
}
source_dir="$(cd "$(dirname "$0")/../skills/boxcrane" && pwd)"
root="${HOME:?}"
client=both
while (( $# )); do
  case "$1" in
    --claude|--codex|--cursor|--gemini|--both|--all) client="${1#--}" ;;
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
case "$client" in
  claude) targets+=("$root/.claude/skills/boxcrane") ;;
  codex)  targets+=("$root/.agents/skills/boxcrane") ;;
  cursor) targets+=("$root/.cursor/skills/boxcrane") ;;
  gemini) targets+=("$root/.gemini/skills/boxcrane") ;;
  both)
    targets+=("$root/.claude/skills/boxcrane" "$root/.agents/skills/boxcrane") ;;
  all)
    targets+=(
      "$root/.claude/skills/boxcrane"
      "$root/.agents/skills/boxcrane"
      "$root/.cursor/skills/boxcrane"
      "$root/.gemini/skills/boxcrane"
    ) ;;
esac

# Check all destinations before writing any.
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
