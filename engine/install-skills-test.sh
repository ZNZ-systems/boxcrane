#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export HOME
HOME=$(mktemp -d)
trap 'rm -rf "$HOME"' EXIT
claude=.claude/skills/boxcrane
codex=.agents/skills/boxcrane
install=engine/install-skills.sh

"$install" --codex
diff -r skills/boxcrane "$HOME/$codex"
test ! -e "$HOME/$claude"
"$install"
"$install"
diff -r skills/boxcrane "$HOME/$claude"

project="$HOME/sample project"
mkdir "$project"
"$install" --claude --project "$project"
test ! -e "$project/$codex"
echo customized > "$project/$claude/SKILL.md"
if "$install" --project "$project"; then exit 1; fi
grep -qx customized "$project/$claude/SKILL.md"
test ! -e "$project/$codex"
mkdir -p "$project/.agents/skills"
ln -s "$HOME/$codex" "$project/$codex"
if "$install" --codex --project "$project"; then exit 1; fi
if "$install" --project "$project/missing"; then exit 1; fi

"$install" --cursor --project "$project"
diff -r skills/boxcrane "$project/.cursor/skills/boxcrane"
"$install" --gemini --project "$project"
diff -r skills/boxcrane "$project/.gemini/skills/boxcrane"
