#!/bin/zsh
# Runs the same commands with the Go and the Blood version, on real containers, and
# compares what they print: compare/commands.sh [GO_BINARY] [BLOOD_BINARY]
G=${1:-$(command -v boxcrane)}; B=${2:-${0:a:h:h}/boxcrane}; set --
export BOXCRANE_NO_ACTIVITY=1; same=0; bad=0
norm() { sed -E 's/"(elapsedMs|startedMs|durationMs|cpuPercent|memoryBytes)": *[0-9.]+/"\1": N/; s/after [0-9.]+s/after Ns/; s/ +[0-9.]+%.*$/ LOAD/; s/sbx-[a-z]+-[a-z]+(-[0-9]+)?/SBX/g; s/20[0-9]{2}-[0-9-]+T[0-9:]+Z/TIME/g; s/192\.168\.64\.[0-9]+/ADDR/g'; }
c() { a=$($G "$@" 2>&1 </dev/null; echo "exit $?"); b=$($B "$@" 2>&1 </dev/null; echo "exit $?"); if [[ "$(norm <<<$a)" == "$(norm <<<$b)" ]]; then same=$((same+1)); else bad=$((bad+1)); echo "DIFFERENT: $*"; diff <(norm <<<$a) <(norm <<<$b) | head -${LINES_:-8}; fi; }
for x in status ps logs wait diagnose guide mcp; do c $x --help; done
for x in create run exec shell write read snapshot list rm; do c sandbox $x --help; done
c sandbox; c guide; c guide --skill; c guide --json
container run -d --name cmpweb -p 18090:80 --label a=b nginx:alpine >/dev/null 2>&1; container run -d --name cmperr alpine sh -c 'echo starting; echo "ERROR: cannot reach db"; echo fine; sleep 900' >/dev/null 2>&1; container create --name cmpoff alpine true >/dev/null 2>&1
$G sandbox create --name cmpbox --purpose "compare   the two" --ttl 30m >/dev/null; sleep 1
c ps; c ps --json; c --json ps; c sandbox list; c sandbox list --json
c logs cmperr; c logs cmperr --json; c logs cmperr --tail 1; c logs cmperr --grep '^E'; c logs --grep '(' cmperr; c logs nope; c logs nope --json; c logs; c logs a b
c wait cmpweb; c wait cmpweb --json; c wait cmpweb --port 80; c wait cmpweb --http /; c wait cmpweb --http / --json; c wait cmpweb --http missing --json; c wait cmperr --log 'cannot.*db' --json; c wait cmpoff --for stopped; c wait gone --for stopped --json; c wait cmpweb --port 81 --timeout 1s; c wait cmpweb --port 81 --timeout 700ms --json; c wait cmpweb --port 80 --log x; c wait cmpweb --for up; c wait cmperr --port 0 --http /; c wait cmpweb --timeout abc
c diagnose cmpweb; c diagnose cmpweb --json; c diagnose cmperr; c diagnose cmpoff; c diagnose nope
c sandbox exec cmpbox -- echo hi; c sandbox exec cmpbox --json -- 'echo a; echo b >&2; exit 9'; c sandbox exec cmpbox -- 'exit 3'; c sandbox exec cmpbox --env A=1 --workdir /etc -- 'pwd; echo $A'; c sandbox exec cmpbox --env bad -- true; c sandbox exec cmpweb -- true; c sandbox exec nope --json -- true; c sandbox exec cmpbox; c sandbox exec
c sandbox exec cmpbox --timeout 1s --json -- 'echo first; sleep 30'
c sandbox read cmpbox /etc/hostname; c sandbox read cmpbox /etc/passwd --max-bytes 20 --json; c sandbox read cmpbox /nope; c sandbox read cmpbox; c sandbox write cmpbox; c sandbox write cmpbox relative
c sandbox rm; c sandbox rm --all --mine; c sandbox rm cmpweb; c sandbox rm nope --json; c sandbox nope; c sandbox shell; c nope; c ps extra; c ps --nope; c logs cmperr --tail; c logs cmperr --tail x
c sandbox create --mount '~'; c sandbox create --mount /; c sandbox create --mount /Users; c sandbox create --mount /system/volumes/data/USERS; c sandbox create --mount /nope/x; c sandbox create --mount /tmp:rel; c sandbox create --mount /tmp --mount /var; c sandbox create --ttl 25h; c sandbox create --ttl 10ms; c sandbox create --name 'Bad Name'; c sandbox create --env X --json; c sandbox create --image nosuch:zzz --json
c sandbox run; c sandbox run --timeout 0 -- true; c sandbox run -- 'uname -s; exit 4'; c sandbox run --json --mount /tmp:/data:ro -- 'touch /data/x; pwd'; c sandbox run --offline --json -- 'wget -q -T1 http://1.1.1.1 || echo offline'
[[ -n $STATUS ]] && { LINES_=20; c status; c status --json; }
echo "same $same, different $bad"
container delete -f cmpweb cmperr cmpoff cmpbox >/dev/null 2>&1; container list -a -q | wc -l
