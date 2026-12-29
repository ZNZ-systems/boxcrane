#!/bin/zsh -f
# How long `bx start` takes until the first `bx exec` has returned, for two or more engines in turn.
# Needs only macOS. See README.md next to this file, or run it without arguments.
setopt no_unset pipe_fail typeset_silent
zmodload zsh/datetime zsh/mathfunc

usage() {
  cat <<'EOF'
usage: start.zsh MODE [NAME=]DIR [NAME=]DIR ...     DIR is an engine/out folder
  cpus     existing, stopped workspace with 1, 4, 8 and 12 vCPUs
  new      a brand-new workspace, 4 vCPUs
  docker   existing workspace with --docker, 4 vCPUs, also until Docker has answered
  eight    8 existing workspaces at once, 1 vCPU and 512 MiB each, until all have run a command
  clean    stop and delete the workspaces of this benchmark (give one DIR, for its program)
settings (environment): LIMIT=900 seconds, N=30 rounds (`eight`: 5), CPUS="1 4 8 12", MEMORY=2048 MiB,
  BENCH_HOME=~/.bx-start-bench, NO_NETWORK=1 to test this script on engines without a network device
EOF
  exit 2
}
die() { print -u2 "start.zsh: $1"; exit 1 }

(( $# >= 2 )) || usage
mode=$1; shift
[[ $mode == (cpus|new|docker|eight|clean) ]] || usage
LIMIT=${LIMIT:-900} N=${N:-30} MEMORY=${MEMORY:-2048}
cpu_counts=(${=CPUS:-1 4 8 12})
home=${BENCH_HOME:-$HOME/.bx-start-bench}
began=$EPOCHREALTIME

# --- engines -------------------------------------------------------------------------------------
typeset -a engines; typeset -A folder bx
for arg in "$@"; do
  if [[ $arg == *=* && ! -d $arg ]]; then name=${arg%%=*}; dir=${arg#*=}; else name=engine$(( ${#engines} + 1 )); dir=$arg; fi
  dir=${dir:A}
  [[ -z ${folder[$name]:-} ]] || die "two engines are called $name"
  for file in boxcrane boxcrane-vm ramdisk ubuntu-start kernel ubuntu.img; do [[ -s $dir/$file ]] || die "$dir has no $file"; done
  codesign --verify $dir/boxcrane-vm 2>/dev/null || die "$dir/boxcrane-vm is not signed, macOS will not let it start VMs"
  engines+=($name); folder[$name]=$dir
done
mkdir -p $home/bin && : >$home/.bx-start-bench || die "cannot write $home"
[[ $(stat -f %d $home) == $(stat -f %d ${folder[$engines[1]]}) ]] || die "BENCH_HOME must be on the same volume as the engine folders"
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
machines="$home/Library/Application Support/boxcrane/machines"
rows=$home/rows.$$; : >$rows

stop_all() {
  local line
  $first list 2>/dev/null | while read -r line; do
    [[ $line != *running* ]] || $first stop ${line%% *} >/dev/null 2>&1 </dev/null
  done
}
finish() { stop_all; rm -f $rows }
trap finish EXIT
trap 'exit 130' INT TERM HUP

if [[ $mode == clean ]]; then
  stop_all
  $first list | while read -r line; do $first rm ${line%% *} --yes </dev/null; done
  print "Deleted the workspaces. What is left in $home is a few KB."
  exit 0
fi

# --- one measurement -----------------------------------------------------------------------------
bad=0
# start ENGINE WORKSPACE [OPTIONS]: fails loudly, and also if macOS gave no address
start() {
  local engine=$1 workspace=$2; shift 2
  $bx[$engine] start $workspace "$@" >$log 2>&1 </dev/null || { print -u2 "$engine: start $workspace failed: $(<$log)"; return 1 }
  if [[ -z ${NO_NETWORK:-} && $(<$log) == *'no network address'* ]]; then
    print -u2 "$engine: macOS gave $workspace no network address, so this start does not count"; return 2
  fi
}
note() { print -r -- "$1	$2	$3" >>$rows }   # what, engine, ms
ms() { printf '%.1f' $(( ($2 - $1) * 1000 )) }
# timed LABEL ENGINE WORKSPACE [OPTIONS]
timed() {
  local label=$1 engine=$2 workspace=$3 t0 t1 t2 t3; shift 3
  t0=$EPOCHREALTIME
  start $engine $workspace "$@" || { (( bad++ )); $bx[$engine] stop $workspace >/dev/null 2>&1 </dev/null; return 0 }
  t1=$EPOCHREALTIME
  $bx[$engine] exec $workspace -- true >$log 2>&1 </dev/null || { print -u2 "$engine: exec failed: $(<$log)"; (( bad++ )) }
  t2=$EPOCHREALTIME
  note "$label" $engine $(ms $t0 $t2); note "$label, start alone" $engine $(ms $t0 $t1)
  if [[ $mode == docker ]]; then
    $bx[$engine] exec $workspace -- docker version --format '{{.Server.Version}}' >$log 2>&1 </dev/null || { print -u2 "$engine: Docker failed: $(<$log)"; (( bad++ )) }
    t3=$EPOCHREALTIME
    note "$label, until Docker answered" $engine $(ms $t0 $t3)
  fi
  $bx[$engine] stop $workspace >$log 2>&1 </dev/null || { print -u2 "$engine: stop failed: $(<$log)"; (( bad++ )) }
  sleep .3
}
# Every other round runs the engines in reverse, so that none always comes first.
in_turn() { (( $1 % 2 )) && print -r -- $engines || print -r -- ${(Oa)engines} }
# Is there time for another round as long as the longest one so far?
longest=0
time_left() { (( EPOCHREALTIME - began + longest < LIMIT )) }

# --- preparation, not timed ----------------------------------------------------------------------
print "$(sysctl -n machdep.cpu.brand_string), macOS $(sw_vers -productVersion), $(( $(sysctl -n hw.memsize) >> 30 )) GB, load $(sysctl -n vm.loadavg), $(date '+%F %T')"
for name in $engines; do
  print "  $name = ${folder[$name]}  vm $(shasum ${folder[$name]}/boxcrane-vm | cut -c1-8)  kernel $(shasum ${folder[$name]}/kernel | cut -c1-8)  start $(shasum ${folder[$name]}/ubuntu-start | cut -c1-8)"
done
others=$(pgrep -f 'boxcrane-vm --serve' | wc -l)
(( others == 0 )) || print "  WARNING: $(( others )) other workspaces are running on this Mac"
interfaces() { ifconfig -l | tr ' ' '\n' | grep -c vmenet }
vmenet=$(interfaces)
[[ -n ${NO_NETWORK:-} ]] || (( vmenet < 120 )) || die "$vmenet vmenet interfaces are left over on this Mac. Restart it first, macOS stops giving VMs a network at about 250"

typeset -A cpus_of
case $mode in
  cpus) for c in $cpu_counts; do cpus_of[c$c]=$c; done ;;
  new) ;;
  docker) cpus_of[dock]=4 ;;
  eight) for i in {1..8}; do cpus_of[e$i]=1; done ;;
esac
for workspace in ${(ko)cpus_of}; do
  memory=$MEMORY docker=--no-docker
  [[ $mode != eight ]] || memory=512
  [[ $mode != docker ]] || docker=--docker
  # Later starts need no options, as a user would do it.
  start $engines[1] $workspace --cpus $cpus_of[$workspace] --memory $memory $docker || exit 1
  $first stop $workspace >/dev/null 2>&1 </dev/null
done
# Each engine must get an address, and must show all CPUs.
probe=${${(ko)cpus_of}[1]:-fresh}
for name in $engines; do
  start $name $probe || exit 1
  address=$($bx[$name] exec $probe -- sh -c "ip -4 -o addr show eth0 2>/dev/null | awk '{print \$4}'; ip route show default | wc -l; nproc" </dev/null | tr '\n' ' ')
  $bx[$name] stop $probe >/dev/null 2>&1 </dev/null
  [[ -n ${NO_NETWORK:-} || $address == *.*.*.*/*' 1 '* ]] || die "$name: the workspace has no address and default route ($address)"
  [[ $mode == new || ${${=address}[-1]} == ${cpus_of[$probe]} ]] || die "$name: wrong number of CPUs ($address)"
  print "  $name got: ${address:-nothing}(address, default routes, CPUs)"
done
[[ $mode != new ]] || $first rm fresh --yes >/dev/null 2>&1 </dev/null
[[ -z ${NO_NETWORK:-} ]] || print "  NO_NETWORK is set: only a test of this script, do not quote these times"

# --- rounds --------------------------------------------------------------------------------------
for (( round = 1; round <= N; round++ )); do
  time_left || break
  round_began=$EPOCHREALTIME
  case $mode in
    cpus)
      for c in $cpu_counts; do
        for name in $(in_turn $round); do timed "$c vCPU, existing" $name c$c; done
      done ;;
    new)
      for name in $(in_turn $round); do
        # rm keeps the folder, and with it the MAC and the network address.
        timed "4 vCPU, new" $name fresh --cpus 4 --memory $MEMORY --no-docker
        $bx[$name] rm fresh --yes >$log 2>&1 </dev/null || { print -u2 "$name: rm failed: $(<$log)"; (( bad++ )) }
      done ;;
    docker)
      for name in $(in_turn $round); do timed "4 vCPU, --docker" $name dock; done ;;
    eight)
      # Starting and stopping VMs side by side is what makes macOS lose interfaces: few rounds.
      (( round <= 5 )) || break
      for name in $(in_turn $round); do
        t0=$EPOCHREALTIME
        for i in {1..8}; do
          { $bx[$name] start e$i && $bx[$name] exec e$i -- true && print fine } >$home/eight.$i 2>&1 </dev/null &
        done
        wait
        t1=$EPOCHREALTIME
        good=$(cat $home/eight.{1..8} | grep -c '^fine$'); lost=$(cat $home/eight.{1..8} | grep -c 'no network address')
        if (( good == 8 && ( lost == 0 || ${NO_NETWORK:-0} ) )); then note "8 at once, existing, until all are done" $name $(ms $t0 $t1)
        else print -u2 "$name: only $good of 8 started, $lost without an address, so this round does not count"; (( bad++ )); fi
        for i in {1..8}; do $bx[$name] stop e$i >/dev/null 2>&1 </dev/null; done
        sleep 1
      done ;;
  esac
  took=$(( EPOCHREALTIME - round_began )); (( took <= longest )) || longest=$took
done

# --- result --------------------------------------------------------------------------------------
print
printf '%-46s %-10s %8s %8s %8s %8s %4s\n' "ms from Enter until the first exec returned" engine p50 p95 min max n
few=0
cut -f1 $rows | awk '!seen[$0]++' | while IFS= read -r label; do
  for name in $engines; do
    awk -F'\t' -v l="$label" -v e="$name" '$1 == l && $2 == e {print $3}' $rows | sort -n | awk -v l="$label" -v e="$name" '
      {v[NR] = $1} END {if (NR) {r = int(NR * .95); if (r < NR * .95) r++   # nearest rank
        printf "%-46s %-10s %8.1f %8.1f %8.1f %8.1f %4d\n", l, e, NR % 2 ? v[(NR + 1) / 2] : (v[NR / 2] + v[NR / 2 + 1]) / 2, v[r], v[1], v[NR], NR}}'
    (( $(awk -F'\t' -v l="$label" -v e="$name" '$1 == l && $2 == e' $rows | wc -l) >= 30 )) || few=1
  done
done
print
(( ! few )) || print "Fewer than 30 runs in a row above: fine for comparing engines, not for a public number. Raise LIMIT or N. The mode eight always stops after 5 rounds, to spare the network interfaces"
print "failed or not counted: $bad.  vmenet interfaces: $vmenet before, $(interfaces) after.  load $(sysctl -n vm.loadavg).  took $(( int(EPOCHREALTIME - began) )) s"
(( bad == 0 ))
