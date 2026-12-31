# Shared by kernel.sh and gpu/drivers.sh: a Linux to build in. Expects $out, and $stage, an empty folder.
#
# Usually that is a temporary VM of our own. BUILDER=HOST[:FOLDER] takes that Linux computer
# instead, over ssh, whatever kind of CPU it has. It needs the packages already. All of ours
# there is in one new folder below FOLDER, or /tmp, and goes away at the end.
builder="${BUILDER:-}" builder_place='' builder_runs=''

# begin_builder PACKAGE...: what Ubuntu calls the programs that the build needs.
begin_builder() {
  if [[ -n "$builder" ]]; then
    local folder=/tmp
    [[ "$builder" != *:* ]] || { folder="${builder#*:}"; builder="${builder%%:*}"; }
    builder_place="$(ssh "$builder" "cd '$folder' && mktemp -d \"\$PWD/boxcrane-build.XXXXXXXX\"")"
    return
  fi
  [[ -x "$out/boxcrane" && -f "$out/ubuntu.img" && -f "$out/kernel" ]] || { echo 'Run engine/agents.sh first to prepare the Ubuntu base disk.' >&2; exit 1; }
  local cpus
  cpus="$(sysctl -n hw.ncpu 2>/dev/null || echo 8)"
  [[ "$cpus" -gt 12 ]] && cpus=12
  [[ "$cpus" -lt 2 ]] && cpus=2
  # A machine store of its own, so the workspaces of the user stay untouched.
  builder_runs=yes
  HOME="$stage" "$out/boxcrane" machine start kbuild --cpus "$cpus" --memory 8192 --no-docker
  there "sudo apt-get -qq update && sudo apt-get install -y -qq --no-install-recommends $* >/dev/null" < /dev/null
}

# Runs a line of shell in the folder of the build.
there() {
  # Ubuntu can have the tools of LLVM only in a folder with its version.
  local line="PATH=\"\$PATH:\$(echo /usr/lib/llvm-*/bin | tr ' ' :)\"; $1"
  if [[ -n "$builder" ]]; then ssh "$builder" "cd '$builder_place' && $line"
  else HOME="$stage" "$out/boxcrane" machine exec kbuild -- bash -c "mkdir -p ~/kbuild && cd ~/kbuild && $line"; fi
}

# Fails if the VM still runs. Then $stage has to stay, because its disk is in there.
end_builder() {
  if [[ "$builder_place" == /*/boxcrane-build.* ]]; then ssh "$builder" "rm -rf '$builder_place'" || true; fi
  builder_place=''
  [[ -n "$builder_runs" ]] || return 0
  local said
  if ! said="$(HOME="$stage" "$out/boxcrane" machine stop kbuild 2>&1)" && [[ "$(HOME="$stage" "$out/boxcrane" machine list 2>/dev/null)" == *running* ]]; then
    echo "The VM of this build does not stop: $said" >&2
    echo "Try again, and then remove $stage: HOME='$stage' '$out/boxcrane' machine stop kbuild" >&2
    return 1
  fi
  builder_runs=''
}
