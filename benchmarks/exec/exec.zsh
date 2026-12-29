#!/bin/zsh -f
# What one command in a running workspace costs, for two or more engines in turn.
# Needs only macOS. See README.md next to this file, or run it without arguments.
setopt no_unset pipe_fail typeset_silent
zmodload zsh/datetime zsh/mathfunc

usage() {
  cat <<'EOF'
usage: exec.zsh MODE [NAME=]DIR [NAME=]DIR ...     DIR is an engine/out folder
  one      `bx exec NAME -- true`, one after the other
  many     10 and 50 of them at once, until the last has returned
  kill     SIGKILL to a `bx exec`, until its command has ended in Linux
  status   `boxcrane status --json` with 1 workspace, and with 3 if WORKSPACES=3
  clean    stop and delete the workspaces of this benchmark (give one DIR, for its program)
settings (environment): LIMIT=80 seconds, N=30 rounds, CPUS=3, MEMORY=1024 MiB, WORKSPACES=1,
  BENCH_HOME=~/.bx-exec-bench
EOF
  exit 2
}
die() { print -u2 "exec.zsh: $1"; exit 1 }

(( $# >= 2 )) || usage
mode=$1; shift
[[ $mode == (one|many|kill|status|clean) ]] || usage
LIMIT=${LIMIT:-80} N=${N:-30} CPUS=${CPUS:-3} MEMORY=${MEMORY:-1024} WORKSPACES=${WORKSPACES:-1}
home=${BENCH_HOME:-$HOME/.bx-exec-bench}
began=$EPOCHREALTIME

# --- engines -------------------------------------------------------------------------------------
# Every engine gets its own home and its own VM, but only one VM runs at a time.
typeset -a engines; typeset -A folder bx
for arg in "$@"; do
  if [[ $arg == *=* && ! -d $arg ]]; then name=${arg%%=*}; dir=${arg#*=}; else name=engine$(( ${#engines} + 1 )); dir=$arg; fi
  dir=${dir:A}
  [[ -z ${folder[$name]:-} ]] || die "two engines are called $name"
  for file in boxcrane boxcrane-vm ramdisk ubuntu-start kernel ubuntu.img; do [[ -s $dir/$file ]] || die "$dir has no $file"; done
  codesign --verify $dir/boxcrane-vm 2>/dev/null || die "$dir/boxcrane-vm is not signed, macOS will not let it start VMs"
  engines+=($name); folder[$name]=$dir
done
mkdir -p $home/bin || die "cannot write $home"
for name in $engines; do
  # The same launcher that the installer writes, so that its cost is included.
  bx[$name]=$home/bin/bx-$name
  print -r -- "#!/bin/sh
export BOXCRANE_BX=1
exec \"${folder[$name]}/boxcrane\" machine \"\$@\"" >$bx[$name]
  chmod 700 $bx[$name]
done
export HOME=$home BOXCRANE_NO_AUTO_INIT=1 PATH=/usr/bin:/bin:/usr/sbin:/sbin
unset BX_HOST 2>/dev/null
first=$bx[$engines[1]]
log=$home/last.log
rows=$home/rows.$$; : >$rows

stop_all() {
  local line
  $first list 2>/dev/null | while read -r line; do
    [[ $line != *running* ]] || $first stop ${line%% *} >/dev/null 2>&1 </dev/null
  done
}
trap stop_all EXIT
trap 'exit 130' INT TERM HUP

if [[ $mode == clean ]]; then
  stop_all
  $first list | while read -r line; do $first rm ${line%% *} --yes </dev/null; done
  print "Deleted the workspaces. What is left in $home is a few KB."
  exit 0
fi

bad=0
note() { print -r -- "$1	$2	$3" >>$rows }   # what, engine, ms
ms() { printf '%.2f' $(( ($2 - $1) * 1000 )) }
fail() { print -u2 "$1"; (( bad++ )) }
# An engine can only be asked about VMs that it has started itself. So the engines take turns in
# blocks, each with its own start, and the first call of a block is not counted.
up() {
  local engine=$1 i
  for (( i = 1; i <= WORKSPACES; i++ )); do
    $bx[$engine] start w$i --cpus $CPUS --memory $MEMORY --no-docker >$log 2>&1 </dev/null || { print -u2 "$engine: start failed: $(<$log)"; return 1 }
    $bx[$engine] exec w$i -- true </dev/null >$log 2>&1 || { print -u2 "$engine: exec failed: $(<$log)"; return 1 }
  done
  sleep 1.5   # A start may still log in by SSH behind the scenes.
}
down() { local i; for (( i = 1; i <= WORKSPACES; i++ )); do $bx[$1] stop w$i >$log 2>&1 </dev/null || fail "$1: stop failed: $(<$log)"; done }

print "$(sysctl -n machdep.cpu.brand_string), macOS $(sw_vers -productVersion), $(( $(sysctl -n hw.memsize) >> 30 )) GB, load $(sysctl -n vm.loadavg), $(date '+%F %T')"
for name in $engines; do
  print "  $name = ${folder[$name]}  cli $(shasum ${folder[$name]}/boxcrane | cut -c1-8)  vm $(shasum ${folder[$name]}/boxcrane-vm | cut -c1-8)  kernel $(shasum ${folder[$name]}/kernel | cut -c1-8)"
done
print "  $WORKSPACES workspace(s), $CPUS CPUs and $MEMORY MiB each"

# --- one round of each mode ------------------------------------------------------------------------
one() {
  local t0=$EPOCHREALTIME
  $bx[$1] exec w1 -- true >$log 2>&1 </dev/null || fail "$1: exec failed: $(<$log)"
  note "exec true" $1 $(ms $t0 $EPOCHREALTIME)
}
many() {
  local count t0 i good
  for count in 10 50; do
    t0=$EPOCHREALTIME
    for (( i = 1; i <= count; i++ )); do { $bx[$1] exec w1 -- true || print failed } >$home/many.$i 2>&1 </dev/null &; done
    wait
    note "$count at once" $1 $(ms $t0 $EPOCHREALTIME)
    good=$(cat $home/many.{1..$count} | wc -c)
    (( good == 0 )) || fail "$1: some of $count failed: $(cat $home/many.{1..$count} | head -3)"
  done
}
killed() {
  # A second call watches the command in Linux and says when it has ended. So the time includes
  # the way of that word back to the Mac, for all engines alike.
  local pid watch t0
  $bx[$1] exec w1 -- sh -c 'echo $$ >/tmp/victim; exec sleep 300' >/dev/null 2>&1 </dev/null &
  pid=$!
  $bx[$1] exec w1 -- sh -c 'until read p </tmp/victim && [ -n "$p" ] && [ -d /proc/$p ]; do sleep .01; done' </dev/null >/dev/null 2>&1
  coproc $bx[$1] exec w1 -- python3 -c 'import os, select
p = os.pidfd_open(int(open("/tmp/victim").read())); print("watching", flush=True)
print("ended" if select.select([p], [], [], 1)[0] else "runs on", flush=True)' 2>/dev/null </dev/null
  read -r -p watch
  t0=$EPOCHREALTIME
  kill -KILL $pid
  read -r -p watch
  if [[ $watch == ended ]]; then note "killed client, until its command has ended" $1 $(ms $t0 $EPOCHREALTIME)
  else print -r -- "never" >>$home/never.$1; $bx[$1] exec w1 -- pkill -x sleep -u agent >/dev/null 2>&1 </dev/null; fi
  wait 2>/dev/null
}
load_of() {
  local t0=$EPOCHREALTIME seen
  ${folder[$1]}/boxcrane status --json >$log 2>&1 </dev/null || fail "$1: status failed: $(<$log)"
  note "status, $WORKSPACES running" $1 $(ms $t0 $EPOCHREALTIME)
  seen=$(grep -o '"memoryBytes": *[0-9]*[1-9]' $log | wc -l)
  (( seen >= WORKSPACES )) || fail "$1: status shows the load of only $(( seen )) of $WORKSPACES workspaces"
}

for name in $engines; do : >$home/never.$name; done
blocks=${BLOCKS:-3} per=$(( (N + blocks - 1) / blocks ))
for (( block = 1; block <= blocks; block++ )); do
  # Every other block runs the engines in reverse, so that none always comes first.
  (( block % 2 )) && order=($engines) || order=(${(Oa)engines})
  for name in $order; do
    (( EPOCHREALTIME - began < LIMIT )) || { fail "stopped after $LIMIT s"; break 2 }
    up $name || exit 1
    for (( round = 1; round <= per; round++ )); do
      case $mode in one) one $name ;; many) many $name ;; kill) killed $name ;; status) load_of $name ;; esac
    done
    down $name
  done
done

# --- result ----------------------------------------------------------------------------------------
print
printf '%-46s %-10s %8s %8s %8s %8s %4s\n' "ms" engine p50 p95 min max n
few=0
cut -f1 $rows | awk '!seen[$0]++' | while IFS= read -r label; do
  for name in $engines; do
    awk -F'\t' -v l="$label" -v e="$name" '$1 == l && $2 == e {print $3}' $rows | sort -n | awk -v l="$label" -v e="$name" '
      {v[NR] = $1} END {if (NR) {r = int(NR * .95); if (r < NR * .95) r++   # nearest rank
        printf "%-46s %-10s %8.2f %8.2f %8.2f %8.2f %4d\n", l, e, NR % 2 ? v[(NR + 1) / 2] : (v[NR / 2] + v[NR / 2 + 1]) / 2, v[r], v[1], v[NR], NR}}'
    (( $(awk -F'\t' -v l="$label" -v e="$name" '$1 == l && $2 == e' $rows | wc -l) >= 30 )) || few=1
  done
done
if [[ $mode == kill ]]; then for name in $engines; do print "$name: $(( $(wc -l <$home/never.$name) )) commands ran on after their client was killed"; done; fi
print
(( ! few )) || print "Fewer than 30 runs in a row above: fine for comparing engines, not for a public number."
print "failed: $bad.  load $(sysctl -n vm.loadavg).  took $(( int(EPOCHREALTIME - began) )) s"
(( bad == 0 ))
