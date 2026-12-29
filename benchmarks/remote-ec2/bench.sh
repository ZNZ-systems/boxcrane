#!/bin/bash
# Measures examples/remote-ec2 with a new server, and deletes that at the end, also after Ctrl-C.
# TYPE chooses the server, as for ec2.sh. Takes 10 to 25 minutes, most of it for git-pnpm.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd) ec2=$(cd "$(dirname "$0")/../../examples/remote-ec2" && pwd)/ec2.sh
record=$HOME/.local/state/bx-remote-ec2
RUN_ID=bench-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
export RUN_ID
# Another run, or a server that is in use, can have the record. Its server is not ours to delete.
trap '! grep -qsx "$RUN_ID" "$record" || "$ec2" down >&2' EXIT
trap 'exit 130' INT TERM
clock() { python3 -c 'import time; print(time.time())'; }
since() { python3 -c 'import sys, time; print(f"{time.time() - float(sys.argv[1]):.1f} s")' "$1"; }

began=$(clock)
"$ec2" up >&2
export BX_HOST=ec2
bx start w >/dev/null
bx exec w -- true
echo "new server to first command: $(since "$began")"
# shellcheck disable=SC2016
bx exec w -- sh -c 'uname -srm; echo "$(nproc) CPUs, $(lscpu | sed -n "s/Model name: *//p"), $(free -m | awk "NR==2 {print \$2}") MB"'
python3 - <<'P'
import statistics, subprocess, time
def spread(what, runs):
    v = []
    for args in runs:
        t = time.monotonic(); subprocess.run(['bx', *args], check=True, stdout=subprocess.DEVNULL); v.append((time.monotonic() - t) * 1e3)
    print(f'{what}: median {statistics.median(v):.1f} ms, {min(v):.1f} to {max(v):.1f}, n={len(v)}')
spread('command', [['exec', 'w', '--', 'echo', 'hi']] * 40)
spread('new workspace', [['start', f'n{i}'] for i in range(10)])
P
bx exec w -- bash -s <"$here/../git-pnpm/run.sh"
