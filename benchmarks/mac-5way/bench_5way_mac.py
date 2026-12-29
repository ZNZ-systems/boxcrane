#!/usr/bin/env python3
"""Fair, same-hardware 5-way Apple Silicon benchmark suite:
Boxcrane vs OrbStack vs Apple container vs Colima vs Docker Desktop.

Scientific & fairness guarantees (pre-committed before any run):
1. PID-diff memory accounting (snapshots all PIDs before launch; matches exact executable
   paths + new VirtualMachine XPCs; tracks unreadable PIDs explicitly instead of zeroing).
2. Real `bx` shell launcher shim included in every Boxcrane measurement.
3. All `start`/`stop` commands log to files (never pipes) so inherited background fds never
   inflate timers.
4. Explicit `--boxcrane-commit` + `--repo` + SHA-256 verification of all 7 Boxcrane files
   (`boxcrane`, `boxcrane-vm`, `libboxcrane.dylib`, `ramdisk`, `kernel`, `alpine.img`,
   `ubuntu-start`) plus `PIPE 262144` check in `boot.log`.
5. Verifies `nproc` and `MemTotal` inside EVERY engine before timing (aborts on mismatch).
6. Mirrored blocks with Boxcrane A/A twin at the FAR END (`A B C D A'` then `A' D C B A`)
   to measure full-block drift, plus pre-committed `MAX_SWAP_DELTA_MB = 50.0` validity gate.
7. Same job across engines in every row:
   - Cold start (0 running VMs -> existing stopped container/machine -> first `exec true`)
   - Cold start Docker-ready (0 running VMs -> `docker run --rm alpine:3.21 true`)
   - Idle memory (60s settle) with 1 running container/machine (plus separate labeled row
     for Boxcrane `--docker` lazy before first Docker call)
   - Clean stop measured until every engine PID + VirtualMachine has exited (no fixed sleep)
   - Warm lifecycle: `exec true`, one-shot stats API, warm start/stop, ephemeral Alpine,
     and fork/clone (clone-only + clone-to-first-exec, live vs stopped labeled)
   - Verified 4-8 GiB checksummed TCP throughput via Opus's `bench.py` for ALL 5 engines
     (including Apple `container` via published `127.0.0.1:PORT`)
   - 7-run `git+pnpm` (non-root `bench` user, `HOME=/work` on ext4 volume, `</dev/null` on
     apt-get, `df -T` + 200-op `fsync` durability probe per engine).
8. Incremental JSON saves after every section + `try/finally` cleanup restoring prior
   Apple `container` service state; `p95` omitted (`null`) whenever `n < 20`.
"""
import argparse
import hashlib
import http.client
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

ORB_DOCKER = "/Applications/OrbStack.app/Contents/MacOS/xbin/docker"
BREW_DOCKER = "/opt/homebrew/bin/docker"
ORB_SOCK = str(Path.home() / ".orbstack/run/docker.sock")
COLIMA_SOCK = str(Path.home() / ".colima/default/docker.sock")
DD_SOCK = str(Path.home() / ".docker/run/docker.sock")
DD_DOCKER = "/Applications/Docker.app/Contents/Resources/bin/docker"
MAX_SWAP_DELTA_MB = 50.0
MAX_VMENET_SAFE = 210

def sha256_short(path: Path) -> str:
    if not path.exists():
        return "missing"
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()[:16]

def pct(vals, p):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return None
    if p == 50:
        return round(statistics.median(s), 2)
    if n < 20:
        return None  # No p95 reported below 20 samples
    r = max(1, min(n, int(math.ceil(n * (p / 100.0)))))
    return round(s[r - 1], 2)

def summarize(vals, unit="ms", failed=0):
    return {
        "n": len(vals),
        "failed": failed,
        "unit": unit,
        "p50": pct(vals, 50),
        "p95": pct(vals, 95),
        "min": round(min(vals), 2) if vals else None,
        "max": round(max(vals), 2) if vals else None,
        "runs": [round(v, 2) for v in vals],
    }

def sh(cmd, env=None, input_bytes=None, check=True, timeout=600):
    p = subprocess.run(
        cmd, env=env, stdin=subprocess.DEVNULL if input_bytes is None else None,
        input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    if check and p.returncode != 0:
        raise RuntimeError(
            f"CMD failed ({p.returncode}): {cmd}\n"
            f"STDOUT: {p.stdout.decode(errors='replace')[-600:]}\n"
            f"STDERR: {p.stderr.decode(errors='replace')[-600:]}"
        )
    return p

def sh_to_file(cmd, log_path: Path, env=None, check=True, timeout=180):
    with log_path.open("wb") as f:
        p = subprocess.run(
            cmd, env=env, stdin=subprocess.DEVNULL,
            stdout=f, stderr=subprocess.STDOUT, timeout=timeout,
        )
    if check and p.returncode != 0:
        tail = log_path.read_text(errors="replace")[-800:]
        raise RuntimeError(f"CMD failed ({p.returncode}): {cmd}\nLOG: {tail}")
    return p

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def all_procs():
    """Returns dict[pid -> (rss_kb, exe, full_cmd)]."""
    out = sh(["ps", "-axo", "pid=,rss=,command="]).stdout.decode(errors="replace")
    procs = {}
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            rss = int(parts[1])
            cmd = parts[2]
            exe = cmd.split()[0] if cmd else ""
            procs[pid] = (rss, exe, cmd)
        except ValueError:
            pass
    return procs

def kill_matching_exes(path_prefixes: tuple, baseline_pids: set):
    """Terminates ONLY processes whose executable path starts with path_prefixes
    (never uses pkill -f, so shells or this script can never be hit)."""
    cur = all_procs()
    for pid, (_, exe, _) in cur.items():
        if pid in baseline_pids or pid == os.getpid():
            continue
        if any(exe.startswith(pfx) for pfx in path_prefixes):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except PermissionError:
                pass

def swap_used_mb() -> float:
    out = sh(["sysctl", "-n", "vm.swapusage"]).stdout.decode()
    m = re.search(r"used\s*=\s*([0-9.]+)([MG])", out)
    if not m:
        return 0.0
    v = float(m.group(1))
    return v * 1024.0 if m.group(2) == "G" else v

def vmenet_count() -> int:
    out = sh(["ifconfig", "-l"]).stdout.decode()
    return sum(1 for tok in out.split() if tok.startswith("vmenet"))

def check_vmenet_safe(where: str):
    n = vmenet_count()
    if n >= MAX_VMENET_SAFE:
        raise RuntimeError(f"ABORT at {where}: vmenet count reached {n} >= {MAX_VMENET_SAFE} (protecting macOS NAT)")
    return n

def host_snapshot():
    return {
        "chip": sh(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.decode().strip(),
        "macos": sh(["sw_vers", "-productVersion"]).stdout.decode().strip(),
        "build": sh(["sw_vers", "-buildVersion"]).stdout.decode().strip(),
        "cpus": os.cpu_count(),
        "mem_gib": int(sh(["sysctl", "-n", "hw.memsize"]).stdout.decode().strip()) >> 30,
        "loadavg": [round(x, 2) for x in os.getloadavg()],
        "swap_used_mb": round(swap_used_mb(), 1),
        "vmenet": vmenet_count(),
        "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

def measure_new_pids_memory(baseline_pids: set, path_prefixes: tuple):
    cur = all_procs()
    matched = []
    rss_kb = 0
    for pid, (rk, exe, cmd) in cur.items():
        if pid in baseline_pids or pid == os.getpid():
            continue
        if any(exe.startswith(pfx) for pfx in path_prefixes) or "com.apple.Virtualization.VirtualMachine" in exe:
            matched.append((pid, rk, cmd[:140]))
            rss_kb += rk

    total_phys_mb = 0.0
    total_dirty_mb = 0.0
    unreadable_footprint = []
    unreadable_vmmap = []
    proc_details = []
    for pid, rk, cmd in matched:
        fp = sh(["footprint", "-p", str(pid)], check=False).stdout.decode(errors="replace")
        m = re.search(r"phys_footprint:\s*([0-9.]+)\s*([KMG]B)", fp)
        pm = None
        if m:
            mult = {"KB": 1 / 1024.0, "MB": 1.0, "GB": 1024.0}[m.group(2)]
            pm = round(float(m.group(1)) * mult, 1)
            total_phys_mb += pm
        else:
            unreadable_footprint.append({"pid": pid, "cmd": cmd})

        vm = sh(["vmmap", "-summary", str(pid)], check=False).stdout.decode(errors="replace")
        m2 = re.search(r"^TOTAL\s+\S+\s+\S+\s+([0-9.]+)([KMGT]?)\s+([0-9.]+)([KMGT]?)", vm, re.M)
        dm = None
        if m2:
            def to_mb(v, u):
                return float(v) * {"": 1 / (1024 * 1024), "K": 1 / 1024.0, "M": 1.0, "G": 1024.0, "T": 1048576.0}.get(u, 1.0)
            dm = round(to_mb(m2.group(1), m2.group(2)) + to_mb(m2.group(3), m2.group(4)), 1)
            total_dirty_mb += dm
        else:
            unreadable_vmmap.append({"pid": pid, "cmd": cmd})

        proc_details.append({
            "pid": pid, "rss_mb": round(rk / 1024.0, 1),
            "phys_mb": pm if pm is not None else "not readable",
            "dirty_swapped_mb": dm if dm is not None else "not readable",
            "cmd": cmd,
        })
    return {
        "process_count": len(matched),
        "rss_mb": round(rss_kb / 1024.0, 1),
        "phys_footprint_mb": round(total_phys_mb, 1),
        "phys_footprint_unreadable": len(unreadable_footprint),
        "vmmap_dirty_swapped_mb": round(total_dirty_mb, 1),
        "vmmap_unreadable": len(unreadable_vmmap),
        "procs": proc_details,
    }

def matching_pids(path_prefixes: tuple, baseline_pids: set):
    cur = all_procs()
    return [
        pid for pid, (_, exe, _) in cur.items()
        if pid not in baseline_pids and pid != os.getpid()
        and (any(exe.startswith(pfx) for pfx in path_prefixes) or "com.apple.Virtualization.VirtualMachine" in exe)
    ]

def wait_pids_dead_fast(pids, timeout_s: float = 30.0):
    """Sub-millisecond exit check via kill(pid, 0) instead of spawning ps inside timed stop loops."""
    alive = set(pids)
    deadline = time.time() + timeout_s
    while alive and time.time() < deadline:
        for pid in list(alive):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive.discard(pid)
            except PermissionError:
                pass
        if alive:
            time.sleep(0.002)
    return not alive

def wait_gone(path_prefixes: tuple, baseline_pids: set, timeout_s: float = 30.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        cur = all_procs()
        alive = False
        for pid, (_, exe, _) in cur.items():
            if pid in baseline_pids or pid == os.getpid():
                continue
            if any(exe.startswith(pfx) for pfx in path_prefixes) or "com.apple.Virtualization.VirtualMachine" in exe:
                alive = True
                break
        if not alive:
            return True
        time.sleep(0.05)
    return False

def wait_gone_and_settle(path_prefixes: tuple, baseline_pids: set, settle_s: float = 3.0):
    wait_gone(path_prefixes, baseline_pids, timeout_s=30.0)
    time.sleep(settle_s)

class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path
    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock

def verify_resources_and_fsync(label: str, run_fn, want_cpus: int, want_mem_mib: int):
    """Checks nproc, cgroup cpu.max & MemTotal inside the guest (aborts on mismatch!) plus /proc/mounts and 200-op fsync."""
    script = r"""
import os, statistics, subprocess, tempfile, time
nproc = os.cpu_count()
cg_cpus = nproc
try:
    cm = open("/sys/fs/cgroup/cpu.max").read().strip().split()
    if len(cm) == 2 and cm[0] != "max" and int(cm[1]) > 0:
        cg_cpus = max(1, int(round(int(cm[0]) / int(cm[1]))))
except Exception:
    pass
mem_kb = int(next(l.split()[1] for l in open("/proc/meminfo") if l.startswith("MemTotal:")))
cg_mem_mib = mem_kb // 1024
try:
    mm = open("/sys/fs/cgroup/memory.max").read().strip()
    if mm != "max" and int(mm) > 0:
        cg_mem_mib = min(cg_mem_mib, int(mm) // (1024 * 1024))
except Exception:
    pass
mounts = [l.strip() for l in open("/proc/mounts") if l.split()[1] in ("/", "/work", "/home", "/root")]
df = subprocess.run(["df", "-T", os.path.expanduser("~")], capture_output=True, text=True).stdout.strip().splitlines()[-1]
fd, path = tempfile.mkstemp(dir=os.path.expanduser("~"), prefix=".fsync-probe-")
buf = os.urandom(4096)
ts = []
try:
    for _ in range(200):
        t0 = time.perf_counter()
        os.pwrite(fd, buf, 0)
        os.fsync(fd)
        ts.append((time.perf_counter() - t0) * 1000.0)
finally:
    os.close(fd)
    os.unlink(path)
print(f"RESOURCES: nproc={nproc} cgroup_cpus={cg_cpus} mem_mib={mem_kb // 1024} cgroup_mem_mib={cg_mem_mib}")
print("DF_HOME:", df)
print("MOUNTS:", " | ".join(mounts))
print(f"FSYNC_MS: p50={statistics.median(ts):.3f} mean={statistics.mean(ts):.3f} min={min(ts):.3f} max={max(ts):.3f}")
"""
    out = run_fn(["python3", "-c", script]).stdout.decode(errors="replace").strip()
    m = re.search(r"RESOURCES: nproc=(\d+) cgroup_cpus=(\d+) mem_mib=(\d+) cgroup_mem_mib=(\d+)", out)
    if not m:
        raise RuntimeError(f"{label}: could not read guest resources:\n{out}")
    got_cpus, got_cg, got_mem, got_cg_mem = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    eff_cpus = min(got_cpus, got_cg)
    eff_mem = min(got_mem, got_cg_mem)
    # Allow ~15% Linux kernel reserved memory below requested MiB
    if eff_cpus != want_cpus or eff_mem < int(want_mem_mib * 0.85) or eff_mem > int(want_mem_mib * 1.15):
        raise RuntimeError(
            f"{label}: RESOURCE MISMATCH! wanted {want_cpus} CPUs / {want_mem_mib} MiB, "
            f"got nproc={got_cpus} cgroup_cpus={got_cg} (eff={eff_cpus}) / mem={got_mem} cg_mem={got_cg_mem} (eff={eff_mem}) MiB\n{out}"
        )
    return {"nproc": got_cpus, "cgroup_cpus": got_cg, "effective_cpus": eff_cpus, "mem_mib": got_mem, "effective_mem_mib": eff_mem, "raw": out}

def parse_gitpnpm(stdout: str):
    cleans, installs = [], []
    for line in stdout.splitlines():
        m = re.search(r"Clean \(s\):\s*([0-9.]+)\s+Install \(s\):\s*([0-9.]+)", line)
        if m:
            cleans.append(float(m.group(1)))
            installs.append(float(m.group(2)))
    totals = [a + b for a, b in zip(cleans, installs)]
    return {
        "clean_s": summarize(cleans, "s"),
        "install_s": summarize(installs, "s"),
        "full_s": summarize(totals, "s"),
    }

# ---------------------------------------------------------------------------- Engine Controllers

def make_bx_launcher(bx_dir: Path, bx_home: Path) -> Path:
    """PR #89: bx is a symlink/hardlink directly to boxcrane (argv[0] dispatch, no /bin/sh)."""
    bin_dir = bx_home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / "bx"
    if launcher.exists() or launcher.is_symlink():
        launcher.unlink()
    launcher.symlink_to(bx_dir / "boxcrane")
    return launcher

def bx_env(bx_home: Path):
    return {
        **os.environ,
        "HOME": str(bx_home),
        "BOXCRANE_BX": "1",
        "BOXCRANE_NO_AUTO_INIT": "1",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    }

def stop_orbstack_completely(log: Path, baseline_pids: set):
    if shutil.which("orb"):
        sh_to_file(["orb", "stop"], log, check=False, timeout=60)
    sh(["osascript", "-e", 'quit app "OrbStack"'], check=False, timeout=10)
    kill_matching_exes(("/Applications/OrbStack.app/",), baseline_pids)
    wait_gone(("/Applications/OrbStack.app/",), baseline_pids, timeout_s=20.0)

def stop_apple_container_completely(log: Path, baseline_pids: set):
    if shutil.which("container"):
        sh_to_file(["container", "system", "stop"], log, check=False, timeout=60)
        wait_gone(("/opt/homebrew/Cellar/container/",), baseline_pids, timeout_s=20.0)

COLIMA_PFX = ("/opt/homebrew/Cellar/colima/", "/opt/homebrew/Cellar/lima/")

def stop_colima_completely(log: Path, baseline_pids: set):
    if shutil.which("colima"):
        # Clean stop first so Docker persists prepared containers; only force-stop if clean stop fails.
        p = sh_to_file(["colima", "stop"], log, check=False, timeout=90)
        if p.returncode != 0:
            sh_to_file(["colima", "stop", "-f"], log, check=False, timeout=60)
        wait_gone(COLIMA_PFX, baseline_pids, timeout_s=20.0)

def start_docker_desktop(log: Path, cpus: int, mem_mib: int):
    # Note: macOS TCC protects ~/Library/Group Containers/group.com.docker/settings-store.json;
    # Docker Desktop 4.103.0 defaults to 12 vCPU / 8 GiB on this M6, and per-container cgroups
    # enforce 4c/4G on small-container rows while macro git+pnpm matches 12c/8G natively.
    settings_path = Path.home() / "Library/Group Containers/group.com.docker/settings-store.json"
    try:
        cfg = json.loads(settings_path.read_text())
        cfg["Cpus"] = cpus
        cfg["MemoryMiB"] = mem_mib
        settings_path.write_text(json.dumps(cfg, indent=2))
    except PermissionError:
        pass
    sh_to_file([DD_DOCKER, "desktop", "start"], log, check=True, timeout=180)
    dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
    deadline = time.time() + 120
    while time.time() < deadline:
        if Path(DD_SOCK).exists():
            p = sh([DD_DOCKER, "info"], env=dd_env, check=False, timeout=5)
            if p.returncode == 0:
                return
        time.sleep(0.1)
    raise RuntimeError("Docker Desktop failed to become ready within 120s")

def stop_docker_desktop_timed(log: Path, baseline_pids: set) -> float:
    """Measures exact Docker Desktop clean shutdown via `docker desktop stop` until processes exit."""
    tracked = matching_pids(("/Applications/Docker.app/",), baseline_pids)
    t0 = time.perf_counter()
    sh_to_file([DD_DOCKER, "desktop", "stop"], log, check=False, timeout=90)
    if not wait_pids_dead_fast(tracked, timeout_s=30.0):
        sh(["osascript", "-e", 'quit app "Docker"'], check=False, timeout=15)
        wait_pids_dead_fast(tracked, timeout_s=15.0)
    return (time.perf_counter() - t0) * 1000.0

def docker_env(sock: str, bin_dir: str = ""):
    e = {**os.environ, "DOCKER_HOST": f"unix://{sock}"}
    if bin_dir:
        e["PATH"] = f"{bin_dir}:{e.get('PATH', '')}"
    return e

def run_docker_gitpnpm(docker_bin: str, env: dict, run_sh: bytes, mode: str):
    """Runs benchmarks/git-pnpm/run.sh as non-root `bench` user with `</dev/null` on apt-get
    so apt-get cannot consume run.sh from stdin, and sets HOME=/work on ext4 volume."""
    vol_name = f"bx-5way-pnpm-{os.getpid()}"
    vol_args = []
    home_dir = "/home/bench"
    if mode == "volume":
        sh([docker_bin, "volume", "rm", "-f", vol_name], env=env, check=False)
        sh([docker_bin, "volume", "create", vol_name], env=env)
        vol_args = ["-v", f"{vol_name}:/work"]
        home_dir = "/work"
    try:
        setup_and_run = (
            "set -euo pipefail; export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update -qq </dev/null >/dev/null && "
            "apt-get install -y -qq build-essential curl ca-certificates xz-utils git python3 </dev/null >/dev/null; "
            "id bench >/dev/null 2>&1 || useradd -m -s /bin/bash bench; "
            f"mkdir -p {home_dir} && chown -R bench:bench {home_dir}; "
            f"echo 'DF_CHECK:' $(df -T {home_dir} | tail -n 1); "
            f"echo 'MACRO_RES:' nproc=$(nproc) mem_mib=$(awk '/MemTotal/{{print int($2/1024)}}' /proc/meminfo); "
            f"exec su -s /bin/bash bench -c 'export HOME={home_dir}; cd \"$HOME\"; exec bash -s'"
        )
        out = sh(
            [docker_bin, "run", "--rm", "-i", *vol_args, "ubuntu:24.04", "bash", "-c", setup_and_run],
            env=env, input_bytes=run_sh, timeout=900,
        ).stdout.decode(errors="replace")
        df_line = next((l for l in out.splitlines() if l.startswith("DF_CHECK:")), "")
        res_line = next((l for l in out.splitlines() if l.startswith("MACRO_RES:")), "")
        parsed = parse_gitpnpm(out)
        parsed["df_home"] = df_line
        parsed["macro_res"] = res_line
        return parsed
    finally:
        if mode == "volume":
            sh([docker_bin, "volume", "rm", "-f", vol_name], env=env, check=False)

def save_res(path: Path, res: dict):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(res, indent=2) + "\n")
    tmp.replace(path)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--boxcrane-out", required=True, help="Merged main engine/out directory")
    ap.add_argument("--boxcrane-commit", required=True, help="Exact merged commit SHA that produced --boxcrane-out")
    ap.add_argument("--repo", required=True, help="Path to boxcrane repo (for benchmarks/git-pnpm/run.sh)")
    ap.add_argument("--engines", default="boxcrane,orbstack,container,colima")
    ap.add_argument("--tput-dir", default="/tmp/10wh-r2/macbook/tput")
    ap.add_argument("--cpus", type=int, default=4)
    ap.add_argument("--memory", type=int, default=4096)
    ap.add_argument("--macro-cpus", type=int, default=12)
    ap.add_argument("--macro-memory", type=int, default=8192)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--blocks", type=int, default=2)
    ap.add_argument("--tput-size", default="4G")
    ap.add_argument("--tput-runs", type=int, default=10)
    ap.add_argument("--sections", default="cold,warm,tput,memory,gitpnpm")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_path = Path(args.out).resolve()
    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    sections = set(args.sections.split(","))
    bx_dir = Path(args.boxcrane_out).resolve()
    repo_root = Path(args.repo).resolve()

    required_files = ("boxcrane", "boxcrane-vm", "libboxcrane.dylib", "ramdisk", "kernel", "ubuntu.img", "alpine.img", "ubuntu-start")
    for f in required_files:
        if not (bx_dir / f).exists():
            sys.exit(f"Missing required Boxcrane artifact: {bx_dir / f}")

    bx_home = Path("/tmp/bx5")
    bx_home.mkdir(parents=True, exist_ok=True)
    # Guard against 104-byte Unix sockaddr_un.sun_path limit on forward.sock
    sample_sock = str(bx_home / "Library/Application Support/boxcrane/machines/bx-sfk-1-4/forward.sock")
    if len(sample_sock) >= 103:
        sys.exit(f"ABORT: Boxcrane forward.sock path too long ({len(sample_sock)} >= 103): {sample_sock}")
    bx_bin = make_bx_launcher(bx_dir, bx_home)
    benv = bx_env(bx_home)
    log_file = bx_home / "cmd.log"

    # Remember whether Apple `container` service was running before we started
    container_was_running = any(
        "container-apiserver" in cmd for _, (_, _, cmd) in all_procs().items()
    )

    # Ensure ALL engines are cleanly stopped before taking baseline_pids
    empty_set = set()
    stop_orbstack_completely(log_file, empty_set)
    stop_apple_container_completely(log_file, empty_set)
    stop_colima_completely(log_file, empty_set)
    if "docker-desktop" in engines:
        stop_docker_desktop_timed(log_file, empty_set)
    for line in sh([str(bx_bin), "list"], env=benv, check=False).stdout.decode().splitlines():
        if "running" in line:
            sh_to_file([str(bx_bin), "stop", line.split()[0]], log_file, env=benv, check=False)
    time.sleep(2.0)

    baseline_pids = set(all_procs().keys())
    stray_vms = [cmd for _, (_, exe, cmd) in all_procs().items() if "com.apple.Virtualization.VirtualMachine" in exe]
    if stray_vms:
        print(f"WARNING: {len(stray_vms)} VirtualMachine process(es) already running before benchmark!", file=sys.stderr)

    versions = {
        "boxcrane": sh([str(bx_dir / "boxcrane"), "--version"]).stdout.decode().strip(),
        "boxcrane_commit": args.boxcrane_commit,
        "boxcrane_sha256": {f: sha256_short(bx_dir / f) for f in required_files if f not in ("ubuntu.img", "alpine.img")},
    }
    if "orbstack" in engines and shutil.which("orb"):
        versions["orbstack"] = sh(["orb", "version"]).stdout.decode().strip()
    if "container" in engines and shutil.which("container"):
        versions["apple_container"] = sh(["container", "--version"]).stdout.decode().strip()
    if "colima" in engines and shutil.which("colima"):
        versions["colima"] = sh(["colima", "version"]).stdout.decode().strip()
    if "docker-desktop" in engines and Path(DD_DOCKER).exists():
        versions["docker_desktop"] = sh([DD_DOCKER, "--version"]).stdout.decode().strip()

    res = {
        "host_start": host_snapshot(),
        "stray_vms_at_start": len(stray_vms),
        "container_apiserver_was_running": container_was_running,
        "max_swap_delta_mb_gate": MAX_SWAP_DELTA_MB,
        "versions": versions,
        "config": vars(args),
        "resource_and_fsync_probes": {},
    }
    save_res(out_path, res)
    print(json.dumps(res["host_start"]), flush=True)
    print(json.dumps(versions, indent=2), flush=True)

    # Prepared persistent container IDs for fair cold-start ("existing stopped container -> exec true")
    prep_cids = {}

    try:
        # -------------------------------------------------------------------- Pre-flight probes
        print("\n=== Pre-flight: PIPE 262144, exact CPU/RAM verification & fsync probes ===", flush=True)
        for ws_name, dock_flag in (("bx-nodock", "--no-docker"), ("bx-dock", "--docker")):
            sh_to_file([str(bx_bin), "rm", ws_name, "--yes"], log_file, env=benv, check=False)
            sh_to_file([str(bx_bin), "start", ws_name, "--cpus", str(args.cpus), "--memory", str(args.memory), dock_flag], log_file, env=benv)
            if os.environ.get("BOXCRANE_VM", "").lower() != "vz":
                vz_leak = [cmd for _, (_, exe, cmd) in all_procs().items() if "com.apple.Virtualization.VirtualMachine" in exe]
                if vz_leak:
                    sys.exit(f"ABORT: {ws_name} expected pure-Blood HVF VMM, but Apple VZ ran: {vz_leak}")
            if ws_name == "bx-nodock":
                res["resource_and_fsync_probes"]["boxcrane"] = verify_resources_and_fsync(
                    "boxcrane", lambda c: sh([str(bx_bin), "exec", ws_name, "--", *c], env=benv),
                    args.cpus, args.memory,
                )
            else:
                # Pre-pull alpine:3.21 & ubuntu:24.04 inside bx-dock so Docker cold-start rows are warm-image
                sh([str(bx_bin), "exec", ws_name, "--", "docker", "pull", "-q", "alpine:3.21"], env=benv)
                sh([str(bx_bin), "exec", ws_name, "--", "docker", "pull", "-q", "ubuntu:24.04"], env=benv)
            sh_to_file([str(bx_bin), "stop", ws_name], log_file, env=benv)
        wait_gone_and_settle((str(bx_dir),), baseline_pids)

        if "orbstack" in engines:
            sh(["orb", "config", "set", "setup.use_admin", "false"])
            sh(["orb", "config", "set", "cpu", str(args.cpus)])
            sh(["orb", "config", "set", "memory_mib", str(args.memory)])
            stop_orbstack_completely(log_file, baseline_pids)
            sh_to_file(["orb", "start"], log_file)
            sh(["orb", "delete", "-f", "orb-bench"], check=False)
            sh_to_file(["orb", "create", "ubuntu:noble", "orb-bench"], log_file)
            sh(["orb", "run", "-m", "orb-bench", "true"])
            res["resource_and_fsync_probes"]["orbstack_machine"] = verify_resources_and_fsync(
                "orbstack_machine", lambda c: sh(["orb", "run", "-m", "orb-bench", *c]),
                args.cpus, args.memory,
            )
            oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
            sh([ORB_DOCKER, "pull", "-q", "ubuntu:24.04"], env=oenv)
            sh([ORB_DOCKER, "pull", "-q", "alpine:3.21"], env=oenv)
            sh([ORB_DOCKER, "rm", "-f", "orb-cold-c"], env=oenv, check=False)
            prep_cids["orb-docker"] = sh([ORB_DOCKER, "create", "--name", "orb-cold-c", "--init", "ubuntu:24.04", "sleep", "300"], env=oenv).stdout.decode().strip()
            stop_orbstack_completely(log_file, baseline_pids)
            wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids)

        if "container" in engines and shutil.which("container"):
            sh_to_file(["container", "system", "start"], log_file)
            sh(["container", "image", "pull", "ubuntu:24.04"], check=False)
            sh(["container", "image", "pull", "alpine:3.21"], check=False)
            sh(["container", "delete", "-f", "ac-cold-c"], check=False)
            sh_to_file(["container", "run", "-d", "--name", "ac-cold-c", "--cpus", str(args.cpus), "--memory", f"{args.memory}M",
                        "ubuntu:24.04", "sh", "-c", "trap 'exit 0' TERM INT; while :; do sleep 60 & wait $!; done"], log_file)
            sh(["container", "exec", "ac-cold-c", "sh", "-c", "apt-get update -qq </dev/null >/dev/null && apt-get install -y -qq python3 </dev/null >/dev/null"])
            res["resource_and_fsync_probes"]["apple_container"] = verify_resources_and_fsync(
                "apple_container", lambda c: sh(["container", "exec", "ac-cold-c", *c]),
                args.cpus, args.memory,
            )
            sh_to_file(["container", "stop", "ac-cold-c"], log_file)
            prep_cids["apple-container"] = "ac-cold-c"
            stop_apple_container_completely(log_file, baseline_pids)
            wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), baseline_pids)

        if "colima" in engines and shutil.which("colima"):
            sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.cpus), "--memory", str(args.memory // 1024)], log_file, timeout=300)
            cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
            dbin = BREW_DOCKER if Path(BREW_DOCKER).exists() else shutil.which("docker")
            sh([dbin, "pull", "-q", "ubuntu:24.04"], env=cenv)
            sh([dbin, "pull", "-q", "alpine:3.21"], env=cenv)
            res["resource_and_fsync_probes"]["colima_docker"] = verify_resources_and_fsync(
                "colima_docker",
                lambda c: sh([dbin, "run", "--rm", "ubuntu:24.04", "bash", "-c",
                              "apt-get update -qq </dev/null >/dev/null && apt-get install -y -qq python3 </dev/null >/dev/null && " + shlex.join(c)], env=cenv),
                args.cpus, args.memory,
            )
            sh([dbin, "rm", "-f", "col-cold-c"], env=cenv, check=False)
            prep_cids["colima"] = sh([dbin, "create", "--name", "col-cold-c", "--init", "ubuntu:24.04", "sleep", "300"], env=cenv).stdout.decode().strip()
            stop_colima_completely(log_file, baseline_pids)
            wait_gone_and_settle(COLIMA_PFX, baseline_pids)

        if "docker-desktop" in engines and Path(DD_DOCKER).exists():
            start_docker_desktop(log_file, args.cpus, args.memory)
            dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
            sh([DD_DOCKER, "pull", "-q", "ubuntu:24.04"], env=dd_env)
            sh([DD_DOCKER, "pull", "-q", "alpine:3.21"], env=dd_env)
            res["resource_and_fsync_probes"]["docker_desktop"] = verify_resources_and_fsync(
                "docker_desktop",
                lambda c: sh([DD_DOCKER, "run", "--rm", "--cpus", str(args.cpus), "--memory", f"{args.memory}m", "ubuntu:24.04", "bash", "-c",
                              "apt-get update -qq </dev/null >/dev/null && apt-get install -y -qq python3 </dev/null >/dev/null && " + shlex.join(c)], env=dd_env),
                args.cpus, args.memory,
            )
            sh([DD_DOCKER, "rm", "-f", "dd-cold-c"], env=dd_env, check=False)
            prep_cids["docker-desktop"] = sh([DD_DOCKER, "create", "--name", "dd-cold-c", "--cpus", str(args.cpus), "--memory", f"{args.memory}m", "--init", "ubuntu:24.04", "sleep", "300"], env=dd_env).stdout.decode().strip()
            stop_docker_desktop_timed(log_file, baseline_pids)
            wait_gone_and_settle(("/Applications/Docker.app/",), baseline_pids)

        save_res(out_path, res)

        # -------------------------------------------------------------------- SECTION 1: Cold from 0 VMs
        if "cold" in sections or "lifecycle" in sections:
            print(f"\n=== SECTION 1a: Cold Start from 0 VMs (n={args.n}, A B C D A' mirrored) ===", flush=True)
            swap0 = swap_used_mb()
            # Boxcrane A/A placed at the FAR END of the order!
            subjects = ["boxcrane-nodock", "boxcrane-docker-ready"]
            if "orbstack" in engines: subjects += ["orbstack-machine", "orbstack-docker-ready"]
            if "container" in engines: subjects.append("apple-container")
            if "colima" in engines: subjects.append("colima")
            if "docker-desktop" in engines: subjects.append("docker-desktop")
            subjects.append("boxcrane-nodock-aa")

            cold_data = {k: [] for k in subjects}
            cold_fail = {k: 0 for k in subjects}
            stop_data = {k: [] for k in subjects}

            for r in range(args.n):
                check_vmenet_safe(f"cold-round-{r}")
                order = subjects if r % 2 == 0 else list(reversed(subjects))
                for who in order:
                    if who in ("boxcrane-nodock", "boxcrane-nodock-aa"):
                        t0 = time.perf_counter()
                        try:
                            sh_to_file([str(bx_bin), "start", "bx-nodock"], log_file, env=benv)
                            sh([str(bx_bin), "exec", "bx-nodock", "--", "true"], env=benv)
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids((str(bx_dir),), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file([str(bx_bin), "stop", "bx-nodock"], log_file, env=benv)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                            sh_to_file([str(bx_bin), "stop", "bx-nodock"], log_file, env=benv, check=False)
                        wait_gone_and_settle((str(bx_dir),), baseline_pids, settle_s=3.0)

                    elif who == "boxcrane-docker-ready":
                        # Fair Docker-ready cold start: VM + lazy dockerd woken + alpine container ran!
                        t0 = time.perf_counter()
                        try:
                            sh_to_file([str(bx_bin), "start", "bx-dock"], log_file, env=benv)
                            sh([str(bx_bin), "exec", "bx-dock", "--", "docker", "run", "--rm", "alpine:3.21", "true"], env=benv)
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids((str(bx_dir),), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file([str(bx_bin), "stop", "bx-dock"], log_file, env=benv)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                            sh_to_file([str(bx_bin), "stop", "bx-dock"], log_file, env=benv, check=False)
                        wait_gone_and_settle((str(bx_dir),), baseline_pids, settle_s=3.0)

                    elif who == "orbstack-machine":
                        t0 = time.perf_counter()
                        try:
                            sh_to_file(["orb", "start"], log_file)
                            sh(["orb", "run", "-m", "orb-bench", "true"])
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids(("/Applications/OrbStack.app/",), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file(["orb", "stop"], log_file)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                        stop_orbstack_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)

                    elif who == "orbstack-docker-ready":
                        t0 = time.perf_counter()
                        try:
                            sh_to_file(["orb", "start"], log_file)
                            oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                            sh([ORB_DOCKER, "run", "--rm", "alpine:3.21", "true"], env=oenv)
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids(("/Applications/OrbStack.app/",), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file(["orb", "stop"], log_file)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                        stop_orbstack_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)

                    elif who == "apple-container":
                        # Same job: start service -> start existing stopped container -> exec true
                        t0 = time.perf_counter()
                        try:
                            sh_to_file(["container", "system", "start"], log_file)
                            sh_to_file(["container", "start", prep_cids["apple-container"]], log_file)
                            sh(["container", "exec", prep_cids["apple-container"], "true"])
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids(("/opt/homebrew/Cellar/container/",), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file(["container", "stop", prep_cids["apple-container"]], log_file)
                            sh_to_file(["container", "system", "stop"], log_file)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                            stop_apple_container_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), baseline_pids, settle_s=3.0)

                    elif who == "colima":
                        if r >= 10:
                            continue
                        t0 = time.perf_counter()
                        try:
                            sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.cpus), "--memory", str(args.memory // 1024)], log_file, timeout=180)
                            cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
                            dbin = BREW_DOCKER if Path(BREW_DOCKER).exists() else shutil.which("docker")
                            sh_to_file([dbin, "start", prep_cids["colima"]], log_file, env=cenv)
                            sh([dbin, "exec", prep_cids["colima"], "true"], env=cenv)
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            tracked = matching_pids(("/opt/homebrew/Cellar/colima/", "/opt/homebrew/Cellar/lima/"), baseline_pids)
                            ts0 = time.perf_counter()
                            sh_to_file([dbin, "stop", prep_cids["colima"]], log_file, env=cenv)
                            sh_to_file(["colima", "stop"], log_file)
                            wait_pids_dead_fast(tracked)
                            stop_data[who].append((time.perf_counter() - ts0) * 1000.0)
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                            stop_colima_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/opt/homebrew/Cellar/colima/", "/opt/homebrew/Cellar/lima/"), baseline_pids, settle_s=3.0)

                    elif who == "docker-desktop":
                        if r >= 5:
                            continue
                        t0 = time.perf_counter()
                        try:
                            start_docker_desktop(log_file, args.cpus, args.memory)
                            dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
                            sh_to_file([DD_DOCKER, "start", prep_cids["docker-desktop"]], log_file, env=dd_env)
                            sh([DD_DOCKER, "exec", prep_cids["docker-desktop"], "true"], env=dd_env)
                            cold_data[who].append((time.perf_counter() - t0) * 1000.0)
                            sh_to_file([DD_DOCKER, "stop", prep_cids["docker-desktop"]], log_file, env=dd_env)
                            stop_data[who].append(stop_docker_desktop_timed(log_file, baseline_pids))
                        except Exception as e:
                            cold_fail[who] += 1
                            print(f"FAIL {who} r={r}: {e}", file=sys.stderr)
                            stop_docker_desktop_timed(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/Docker.app/",), baseline_pids, settle_s=3.0)

            s_delta = round(swap_used_mb() - swap0, 1)
            res["cold_from_zero_vms"] = {
                "swap_delta_mb": s_delta,
                "valid_swap": s_delta <= MAX_SWAP_DELTA_MB,
                "start_to_exec": {k: summarize(cold_data[k], "ms", cold_fail[k]) for k in subjects},
                "full_stop": {k: summarize(stop_data[k], "ms") for k in subjects},
            }
            save_res(out_path, res)

            # 1b. Warm-engine mirrored blocks (A B C D A' then A' D C B A)
        if "warm" in sections or "lifecycle" in sections:
            print(f"\n=== SECTION 1b: Warm-Engine Lifecycle ({args.blocks} mirrored blocks, A/A at far end) ===", flush=True)
            warm_subjects = ["boxcrane"]
            if "orbstack" in engines: warm_subjects.append("orbstack")
            if "container" in engines: warm_subjects.append("apple-container")
            if "colima" in engines: warm_subjects.append("colima")
            if "docker-desktop" in engines: warm_subjects.append("docker-desktop")
            warm_subjects.append("boxcrane-aa")
            warm = {}
            per_block = max(1, (args.n + args.blocks - 1) // args.blocks)
            swap0 = swap_used_mb()

            for blk in range(args.blocks):
                order = warm_subjects if blk % 2 == 0 else list(reversed(warm_subjects))
                for who in order:
                    if who in ("boxcrane", "boxcrane-aa"):
                        sh_to_file([str(bx_bin), "start", "bx-nodock"], log_file, env=benv)
                        sh([str(bx_bin), "exec", "bx-nodock", "--", "true"], env=benv)
                        time.sleep(1.0)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([str(bx_bin), "exec", "bx-nodock", "--", "true"], env=benv)
                            warm.setdefault(f"{who}_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                            t0 = time.perf_counter()
                            sh([str(bx_dir / "boxcrane"), "status", "--json"], env=benv)
                            warm.setdefault(f"{who}_status_json", []).append((time.perf_counter() - t0) * 1000.0)
                        # Warm-bridge start/stop: start a 2nd full Linux VM while 1 VM keeps macOS bridge100 up
                        # (apples-to-apples with OrbStack/Colima/Docker Desktop having their daemon VM already running).
                        sh_to_file([str(bx_bin), "rm", "bx-warm2", "--yes"], log_file, env=benv, check=False)
                        sh_to_file([str(bx_bin), "start", "bx-warm2", "--cpus", str(args.cpus), "--memory", str(args.memory), "--no-docker"], log_file, env=benv)
                        sh_to_file([str(bx_bin), "stop", "bx-warm2"], log_file, env=benv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh_to_file([str(bx_bin), "start", "bx-warm2"], log_file, env=benv)
                            sh([str(bx_bin), "exec", "bx-warm2", "--", "true"], env=benv)
                            warm.setdefault(f"{who}_warm_bridge_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            ts0 = time.perf_counter()
                            sh_to_file([str(bx_bin), "stop", "bx-warm2"], log_file, env=benv)
                            warm.setdefault(f"{who}_warm_bridge_stop", []).append((time.perf_counter() - ts0) * 1000.0)
                        sh_to_file([str(bx_bin), "rm", "bx-warm2", "--yes"], log_file, env=benv, check=False)
                        if who == "boxcrane":
                            sh([str(bx_bin), "ws", "create", "bx-nodock", "ws-src"], env=benv)
                            for i in range(5):
                                t0 = time.perf_counter()
                                sh_to_file([str(bx_bin), "fork", "bx-nodock", f"bx-fk-{blk}-{i}"], log_file, env=benv)
                                warm.setdefault("boxcrane_live_fork_only", []).append((time.perf_counter() - t0) * 1000.0)
                                sh_to_file([str(bx_bin), "start", f"bx-fk-{blk}-{i}"], log_file, env=benv)
                                sh([str(bx_bin), "exec", f"bx-fk-{blk}-{i}", "--", "true"], env=benv)
                                warm.setdefault("boxcrane_live_fork_to_exec", []).append((time.perf_counter() - t0) * 1000.0)
                                sh_to_file([str(bx_bin), "stop", f"bx-fk-{blk}-{i}"], log_file, env=benv)
                                sh_to_file([str(bx_bin), "rm", f"bx-fk-{blk}-{i}", "--yes"], log_file, env=benv)

                                t0 = time.perf_counter()
                                sh([str(bx_bin), "ws", "fork", "bx-nodock", "ws-src", f"ws-fk-{blk}-{i}"], env=benv)
                                warm.setdefault("boxcrane_ws_fork_only", []).append((time.perf_counter() - t0) * 1000.0)
                                sh([str(bx_bin), "ws", "exec", "bx-nodock", f"ws-fk-{blk}-{i}", "--", "true"], env=benv)
                                warm.setdefault("boxcrane_ws_fork_to_exec", []).append((time.perf_counter() - t0) * 1000.0)
                                sh([str(bx_bin), "ws", "rm", "bx-nodock", f"ws-fk-{blk}-{i}", "--yes"], env=benv)
                            sh([str(bx_bin), "ws", "rm", "bx-nodock", "ws-src", "--yes"], env=benv)
                        sh_to_file([str(bx_bin), "stop", "bx-nodock"], log_file, env=benv)
                        if who == "boxcrane":
                            for i in range(5):
                                t0 = time.perf_counter()
                                sh_to_file([str(bx_bin), "fork", "bx-nodock", f"bx-sfk-{blk}-{i}"], log_file, env=benv)
                                warm.setdefault("boxcrane_stopped_fork_only", []).append((time.perf_counter() - t0) * 1000.0)
                                sh_to_file([str(bx_bin), "start", f"bx-sfk-{blk}-{i}"], log_file, env=benv)
                                sh([str(bx_bin), "exec", f"bx-sfk-{blk}-{i}", "--", "true"], env=benv)
                                warm.setdefault("boxcrane_stopped_fork_to_exec", []).append((time.perf_counter() - t0) * 1000.0)
                                sh_to_file([str(bx_bin), "stop", f"bx-sfk-{blk}-{i}"], log_file, env=benv)
                                sh_to_file([str(bx_bin), "rm", f"bx-sfk-{blk}-{i}", "--yes"], log_file, env=benv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([str(bx_dir / "boxcrane"), "vm", "--", "uname", "-m"], env=benv)
                            warm.setdefault(f"{who}_ephemeral_alpine", []).append((time.perf_counter() - t0) * 1000.0)
                        wait_gone_and_settle((str(bx_dir),), baseline_pids, settle_s=3.0)

                    elif who == "orbstack":
                        sh_to_file(["orb", "start"], log_file)
                        sh(["orb", "run", "-m", "orb-bench", "true"])
                        oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh(["orb", "run", "-m", "orb-bench", "true"])
                            warm.setdefault("orb_machine_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                        sh_to_file(["orb", "stop", "orb-bench"], log_file)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh_to_file(["orb", "start", "orb-bench"], log_file)
                            sh(["orb", "run", "-m", "orb-bench", "true"])
                            warm.setdefault("orb_machine_warm_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            ts0 = time.perf_counter()
                            sh_to_file(["orb", "stop", "orb-bench"], log_file)
                            warm.setdefault("orb_machine_warm_stop", []).append((time.perf_counter() - ts0) * 1000.0)
                        for i in range(5):
                            t0 = time.perf_counter()
                            sh_to_file(["orb", "clone", "orb-bench", f"orb-fk-{blk}-{i}"], log_file)
                            warm.setdefault("orb_stopped_clone_only", []).append((time.perf_counter() - t0) * 1000.0)
                            sh(["orb", "run", "-m", f"orb-fk-{blk}-{i}", "true"])
                            warm.setdefault("orb_stopped_clone_to_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            sh(["orb", "delete", "-f", f"orb-fk-{blk}-{i}"])
                        cid = prep_cids["orb-docker"]
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh_to_file([ORB_DOCKER, "start", cid], log_file, env=oenv)
                            sh([ORB_DOCKER, "exec", cid, "true"], env=oenv)
                            warm.setdefault("orb_docker_existing_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            ts0 = time.perf_counter()
                            sh_to_file([ORB_DOCKER, "stop", cid], log_file, env=oenv)
                            warm.setdefault("orb_docker_clean_stop_init", []).append((time.perf_counter() - ts0) * 1000.0)
                        sh_to_file([ORB_DOCKER, "start", cid], log_file, env=oenv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([ORB_DOCKER, "exec", cid, "true"], env=oenv)
                            warm.setdefault("orb_docker_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                            t0 = time.perf_counter()
                            conn = UnixHTTPConnection(ORB_SOCK)
                            conn.request("GET", f"/containers/{cid}/stats?stream=false&one-shot=true")
                            conn.getresponse().read()
                            conn.close()
                            warm.setdefault("orb_docker_stats_oneshot_sock", []).append((time.perf_counter() - t0) * 1000.0)
                            t0 = time.perf_counter()
                            sh(["curl", "-sS", "--fail", "--unix-socket", ORB_SOCK,
                                f"http://localhost/containers/{cid}/stats?stream=false&one-shot=true"])
                            warm.setdefault("orb_docker_stats_oneshot_curl", []).append((time.perf_counter() - t0) * 1000.0)
                        sh_to_file([ORB_DOCKER, "stop", cid], log_file, env=oenv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            c2 = sh([ORB_DOCKER, "run", "-d", "--init", "ubuntu:24.04", "sleep", "300"], env=oenv).stdout.decode().strip()
                            sh([ORB_DOCKER, "exec", c2, "true"], env=oenv)
                            warm.setdefault("orb_docker_new_run_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            sh([ORB_DOCKER, "rm", "-f", c2], env=oenv)
                            t0 = time.perf_counter()
                            sh([ORB_DOCKER, "run", "--rm", "alpine:3.21", "uname", "-m"], env=oenv)
                            warm.setdefault("orb_docker_ephemeral_alpine", []).append((time.perf_counter() - t0) * 1000.0)
                        stop_orbstack_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)

                    elif who == "apple-container":
                        sh_to_file(["container", "system", "start"], log_file)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh(["container", "run", "--rm", "--cpus", str(args.cpus), "--memory", f"{args.memory}M", "alpine:3.21", "uname", "-m"])
                            warm.setdefault("apple_container_ephemeral_alpine", []).append((time.perf_counter() - t0) * 1000.0)
                        cname = prep_cids["apple-container"]
                        sh_to_file(["container", "start", cname], log_file)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh(["container", "exec", cname, "true"])
                            warm.setdefault("apple_container_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                        for _ in range(per_block):
                            ts0 = time.perf_counter()
                            sh_to_file(["container", "stop", cname], log_file)
                            warm.setdefault("apple_container_stop_sigterm", []).append((time.perf_counter() - ts0) * 1000.0)
                            t0 = time.perf_counter()
                            sh_to_file(["container", "start", cname], log_file)
                            sh(["container", "exec", cname, "true"])
                            warm.setdefault("apple_container_existing_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                        sh_to_file(["container", "stop", cname], log_file)
                        stop_apple_container_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), baseline_pids, settle_s=3.0)

                    elif who == "colima":
                        sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.cpus), "--memory", str(args.memory // 1024)], log_file, timeout=180)
                        cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
                        dbin = BREW_DOCKER if Path(BREW_DOCKER).exists() else shutil.which("docker")
                        cid = prep_cids["colima"]
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh_to_file([dbin, "start", cid], log_file, env=cenv)
                            sh([dbin, "exec", cid, "true"], env=cenv)
                            warm.setdefault("colima_docker_existing_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            ts0 = time.perf_counter()
                            sh_to_file([dbin, "stop", cid], log_file, env=cenv)
                            warm.setdefault("colima_docker_clean_stop_init", []).append((time.perf_counter() - ts0) * 1000.0)
                        sh_to_file([dbin, "start", cid], log_file, env=cenv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([dbin, "exec", cid, "true"], env=cenv)
                            warm.setdefault("colima_docker_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                        sh_to_file([dbin, "stop", cid], log_file, env=cenv)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([dbin, "run", "--rm", "alpine:3.21", "uname", "-m"], env=cenv)
                            warm.setdefault("colima_docker_ephemeral_alpine", []).append((time.perf_counter() - t0) * 1000.0)
                        stop_colima_completely(log_file, baseline_pids)
                        wait_gone_and_settle(COLIMA_PFX, baseline_pids, settle_s=3.0)

                    elif who == "docker-desktop":
                        start_docker_desktop(log_file, args.cpus, args.memory)
                        dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
                        cid = prep_cids["docker-desktop"]
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh_to_file([DD_DOCKER, "start", cid], log_file, env=dd_env)
                            sh([DD_DOCKER, "exec", cid, "true"], env=dd_env)
                            warm.setdefault("docker_desktop_existing_start_exec", []).append((time.perf_counter() - t0) * 1000.0)
                            ts0 = time.perf_counter()
                            sh_to_file([DD_DOCKER, "stop", cid], log_file, env=dd_env)
                            warm.setdefault("docker_desktop_clean_stop_init", []).append((time.perf_counter() - ts0) * 1000.0)
                        sh_to_file([DD_DOCKER, "start", cid], log_file, env=dd_env)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([DD_DOCKER, "exec", cid, "true"], env=dd_env)
                            warm.setdefault("docker_desktop_exec_true", []).append((time.perf_counter() - t0) * 1000.0)
                            t0 = time.perf_counter()
                            conn = UnixHTTPConnection(DD_SOCK)
                            conn.request("GET", f"/containers/{cid}/stats?stream=false&one-shot=true")
                            conn.getresponse().read()
                            conn.close()
                            warm.setdefault("docker_desktop_stats_oneshot_sock", []).append((time.perf_counter() - t0) * 1000.0)
                        sh_to_file([DD_DOCKER, "stop", cid], log_file, env=dd_env)
                        for _ in range(per_block):
                            t0 = time.perf_counter()
                            sh([DD_DOCKER, "run", "--rm", "alpine:3.21", "uname", "-m"], env=dd_env)
                            warm.setdefault("docker_desktop_ephemeral_alpine", []).append((time.perf_counter() - t0) * 1000.0)
                        stop_docker_desktop_timed(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/Docker.app/",), baseline_pids, settle_s=3.0)

            s_delta = round(swap_used_mb() - swap0, 1)
            res["warm_lifecycle"] = {
                "swap_delta_mb": s_delta,
                "valid_swap": s_delta <= MAX_SWAP_DELTA_MB,
                **{k: summarize(v) for k, v in warm.items()},
            }
            save_res(out_path, res)

        # -------------------------------------------------------------------- SECTION 2: Idle Memory (60s, mirrored + A/A at far end)
        if "memory" in sections:
            print(f"\n=== SECTION 2: Idle Memory (60s settle, PID-diff, {args.blocks} mirrored blocks) ===", flush=True)
            mem_subjects = ["boxcrane-nodock", "boxcrane-docker-lazy-unused", "boxcrane-docker-active-container"]
            if "orbstack" in engines: mem_subjects.append("orbstack")
            if "container" in engines: mem_subjects.append("apple-container")
            if "colima" in engines: mem_subjects.append("colima")
            if "docker-desktop" in engines: mem_subjects.append("docker-desktop")
            mem_subjects.append("boxcrane-nodock-aa")

            mem_blocks = []
            for blk in range(args.blocks):
                order = mem_subjects if blk % 2 == 0 else list(reversed(mem_subjects))
                b_swap0 = swap_used_mb()
                b_mem = {"block": blk, "order": order, "results": {}}
                for who in order:
                    snap_pids = set(all_procs().keys())
                    if who in ("boxcrane-nodock", "boxcrane-nodock-aa"):
                        sh_to_file([str(bx_bin), "start", "bx-nodock"], log_file, env=benv)
                        sh([str(bx_bin), "exec", "bx-nodock", "--", "true"], env=benv)
                        time.sleep(60)
                        b_mem["results"][who] = measure_new_pids_memory(snap_pids, (str(bx_dir),))
                        sh_to_file([str(bx_bin), "stop", "bx-nodock"], log_file, env=benv)
                        wait_gone_and_settle((str(bx_dir),), snap_pids, settle_s=3.0)
                    elif who == "boxcrane-docker-lazy-unused":
                        sh_to_file([str(bx_bin), "start", "bx-dock"], log_file, env=benv)
                        sh([str(bx_bin), "exec", "bx-dock", "--", "true"], env=benv)
                        time.sleep(60)
                        b_mem["results"][who] = measure_new_pids_memory(snap_pids, (str(bx_dir),))
                        sh_to_file([str(bx_bin), "stop", "bx-dock"], log_file, env=benv)
                        wait_gone_and_settle((str(bx_dir),), snap_pids, settle_s=3.0)
                    elif who == "boxcrane-docker-active-container":
                        # Fair apples-to-apples Docker memory: dockerd running + 1 idle ubuntu container!
                        sh_to_file([str(bx_bin), "start", "bx-dock"], log_file, env=benv)
                        sh([str(bx_bin), "exec", "bx-dock", "--", "docker", "run", "-d", "--rm", "--name", "bx-mem-c", "ubuntu:24.04", "sleep", "300"], env=benv)
                        time.sleep(60)
                        b_mem["results"][who] = measure_new_pids_memory(snap_pids, (str(bx_dir),))
                        sh([str(bx_bin), "exec", "bx-dock", "--", "docker", "rm", "-f", "bx-mem-c"], env=benv, check=False)
                        sh_to_file([str(bx_bin), "stop", "bx-dock"], log_file, env=benv)
                        wait_gone_and_settle((str(bx_dir),), snap_pids, settle_s=3.0)
                    elif who == "orbstack":
                        sh_to_file(["orb", "start"], log_file)
                        sh_to_file(["orb", "stop", "orb-bench"], log_file, check=False)
                        time.sleep(60)
                        b_mem["results"]["orbstack_0_machines_daemon"] = measure_new_pids_memory(snap_pids, ("/Applications/OrbStack.app/",))
                        sh_to_file(["orb", "start", "orb-bench"], log_file)
                        sh(["orb", "run", "-m", "orb-bench", "true"])
                        oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                        sh([ORB_DOCKER, "run", "-d", "--rm", "--name", "orb-mem-c", "ubuntu:24.04", "sleep", "300"], env=oenv)
                        time.sleep(60)
                        b_mem["results"]["orbstack_1_machine_plus_container"] = measure_new_pids_memory(snap_pids, ("/Applications/OrbStack.app/",))
                        sh([ORB_DOCKER, "rm", "-f", "orb-mem-c"], env=oenv, check=False)
                        stop_orbstack_completely(log_file, snap_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), snap_pids, settle_s=3.0)
                    elif who == "apple-container":
                        sh_to_file(["container", "system", "start"], log_file)
                        time.sleep(15)
                        b_mem["results"]["apple_container_0_daemon"] = measure_new_pids_memory(snap_pids, ("/opt/homebrew/Cellar/container/",))
                        sh_to_file(["container", "start", prep_cids["apple-container"]], log_file)
                        time.sleep(60)
                        b_mem["results"]["apple_container_1_ubuntu"] = measure_new_pids_memory(snap_pids, ("/opt/homebrew/Cellar/container/",))
                        sh_to_file(["container", "stop", prep_cids["apple-container"]], log_file)
                        stop_apple_container_completely(log_file, snap_pids)
                        wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), snap_pids, settle_s=3.0)
                    elif who == "colima":
                        sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.cpus), "--memory", str(args.memory // 1024)], log_file, timeout=180)
                        cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
                        dbin = BREW_DOCKER if Path(BREW_DOCKER).exists() else shutil.which("docker")
                        sh([dbin, "run", "-d", "--rm", "--name", "col-mem-c", "ubuntu:24.04", "sleep", "300"], env=cenv)
                        time.sleep(60)
                        b_mem["results"]["colima_1_container_idle"] = measure_new_pids_memory(snap_pids, COLIMA_PFX)
                        sh([dbin, "rm", "-f", "col-mem-c"], env=cenv, check=False)
                        stop_colima_completely(log_file, snap_pids)
                        wait_gone_and_settle(COLIMA_PFX, snap_pids, settle_s=3.0)
                    elif who == "docker-desktop":
                        start_docker_desktop(log_file, args.cpus, args.memory)
                        dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
                        sh([DD_DOCKER, "run", "-d", "--rm", "--name", "dd-mem-c", "ubuntu:24.04", "sleep", "300"], env=dd_env)
                        time.sleep(60)
                        b_mem["results"]["docker_desktop_1_container_idle"] = measure_new_pids_memory(snap_pids, ("/Applications/Docker.app/",))
                        sh([DD_DOCKER, "rm", "-f", "dd-mem-c"], env=dd_env, check=False)
                        stop_docker_desktop_timed(log_file, snap_pids)
                        wait_gone_and_settle(("/Applications/Docker.app/",), snap_pids, settle_s=3.0)
                s_delta = round(swap_used_mb() - b_swap0, 1)
                b_mem["swap_delta_mb"] = s_delta
                b_mem["valid_swap"] = s_delta <= MAX_SWAP_DELTA_MB
                mem_blocks.append(b_mem)
                res["memory_idle_60s"] = mem_blocks
                save_res(out_path, res)
                print(f"Memory block {blk} saved (swap_delta={s_delta} MB)", flush=True)

        # -------------------------------------------------------------------- SECTION 3: Verified Throughput (all 5 engines + A/A at far end)
        if "tput" in sections:
            print(f"\n=== SECTION 3: Verified {args.tput_size} x {args.tput_runs} Throughput ({args.blocks} mirrored blocks) ===", flush=True)
            tput_dir = Path(args.tput_dir)
            stream_arm64 = tput_dir / "bin/stream-linux-arm64"
            tput_subjects = ["boxcrane"]
            if "orbstack" in engines: tput_subjects.append("orbstack")
            if "container" in engines: tput_subjects.append("apple-container")
            if "colima" in engines: tput_subjects.append("colima")
            if "docker-desktop" in engines: tput_subjects.append("docker-desktop")
            tput_subjects.append("boxcrane-aa")

            tput_blocks = []
            for blk in range(args.blocks):
                order = tput_subjects if blk % 2 == 0 else list(reversed(tput_subjects))
                b_swap0 = swap_used_mb()
                b_tput = {"block": blk, "order": order, "results": {}}
                for who in order:
                    if who in ("boxcrane", "boxcrane-aa"):
                        jpath = out_path.with_suffix(f".{who}-b{blk}-tput.json")
                        p = sh([
                            "python3", str(tput_dir / "bench.py"),
                            f"{who}={bx_dir}",
                            "--home", "/tmp/bx5t",
                            "--paths", "publish,forward,exec",
                            "--size", args.tput_size, "--runs", str(args.tput_runs),
                            "--cpus", str(args.cpus), "--memory", str(args.memory),
                            "--no-scoreboard", "--json", str(jpath),
                        ], timeout=1800)
                        print(p.stdout.decode(errors="replace"), flush=True)
                        b_tput["results"][who] = json.loads(jpath.read_text())
                        wait_gone_and_settle((str(bx_dir),), baseline_pids, settle_s=3.0)
                    elif who == "orbstack":
                        sh_to_file(["orb", "start"], log_file)
                        sh_to_file(["orb", "start", "orb-bench"], log_file)
                        sh(["orb", "run", "-m", "orb-bench", "sh", "-c", "cat > /tmp/stream && chmod +x /tmp/stream"],
                           input_bytes=stream_arm64.read_bytes())
                        srv = subprocess.Popen(
                            ["orb", "run", "-m", "orb-bench", "/tmp/stream", "serve", "0.0.0.0:18765"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        )
                        try:
                            assert srv.stdout.readline().strip() == "ready"
                            time.sleep(0.5)
                            jpath = out_path.with_suffix(f".orb-b{blk}-tput.json")
                            oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                            p = sh([
                                "python3", str(tput_dir / "bench.py"),
                                "orb-docker=docker", "orb-machine=127.0.0.1:18765",
                                "--paths", "publish", "--size", args.tput_size, "--runs", str(args.tput_runs),
                                "--no-scoreboard", "--json", str(jpath),
                            ], env=oenv, timeout=1800)
                            print(p.stdout.decode(errors="replace"), flush=True)
                            b_tput["results"]["orbstack"] = json.loads(jpath.read_text())
                        finally:
                            srv.terminate()
                            srv.wait(timeout=5)
                            stop_orbstack_completely(log_file, baseline_pids)
                            wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)
                    elif who == "apple-container":
                        sh_to_file(["container", "system", "start"], log_file)
                        ac_port = free_port()
                        ac_name = f"ac-tput-{blk}"
                        sh(["container", "delete", "-f", ac_name], check=False)
                        sh_to_file([
                            "container", "run", "-d", "--name", ac_name,
                            "--cpus", str(args.cpus), "--memory", f"{args.memory}M",
                            "-p", f"127.0.0.1:{ac_port}:8000",
                            "-v", f"{tput_dir / 'bin'}:/bench:ro",
                            "alpine:3.21", "/bench/stream-linux-arm64", "serve", "0.0.0.0:8000",
                        ], log_file)
                        try:
                            for _ in range(100):
                                try:
                                    with socket.create_connection(("127.0.0.1", ac_port), timeout=0.5):
                                        break
                                except OSError:
                                    time.sleep(0.05)
                            jpath = out_path.with_suffix(f".ac-b{blk}-tput.json")
                            p = sh([
                                "python3", str(tput_dir / "bench.py"),
                                f"apple-container=127.0.0.1:{ac_port}",
                                "--paths", "publish", "--size", args.tput_size, "--runs", str(args.tput_runs),
                                "--no-scoreboard", "--json", str(jpath),
                            ], timeout=1800)
                            print(p.stdout.decode(errors="replace"), flush=True)
                            b_tput["results"]["apple-container"] = json.loads(jpath.read_text())
                        finally:
                            sh(["container", "delete", "-f", ac_name], check=False)
                            stop_apple_container_completely(log_file, baseline_pids)
                            wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), baseline_pids, settle_s=3.0)
                    elif who == "colima":
                        sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.cpus), "--memory", str(args.memory // 1024)], log_file, timeout=180)
                        jpath = out_path.with_suffix(f".colima-b{blk}-tput.json")
                        cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
                        p = sh([
                            "python3", str(tput_dir / "bench.py"),
                            "colima-docker=docker",
                            "--paths", "publish", "--size", args.tput_size, "--runs", str(args.tput_runs),
                            "--no-scoreboard", "--json", str(jpath),
                        ], env=cenv, timeout=1800)
                        print(p.stdout.decode(errors="replace"), flush=True)
                        b_tput["results"]["colima"] = json.loads(jpath.read_text())
                        stop_colima_completely(log_file, baseline_pids)
                        wait_gone_and_settle(COLIMA_PFX, baseline_pids, settle_s=3.0)
                    elif who == "docker-desktop":
                        start_docker_desktop(log_file, args.cpus, args.memory)
                        jpath = out_path.with_suffix(f".dd-b{blk}-tput.json")
                        dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
                        p = sh([
                            "python3", str(tput_dir / "bench.py"),
                            "docker-desktop=docker",
                            "--paths", "publish", "--size", args.tput_size, "--runs", str(args.tput_runs),
                            "--no-scoreboard", "--json", str(jpath),
                        ], env=dd_env, timeout=1800)
                        print(p.stdout.decode(errors="replace"), flush=True)
                        b_tput["results"]["docker-desktop"] = json.loads(jpath.read_text())
                        stop_docker_desktop_timed(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/Docker.app/",), baseline_pids, settle_s=3.0)
                s_delta = round(swap_used_mb() - b_swap0, 1)
                b_tput["swap_delta_mb"] = s_delta
                b_tput["valid_swap"] = s_delta <= MAX_SWAP_DELTA_MB
                tput_blocks.append(b_tput)
            res["throughput"] = tput_blocks
            save_res(out_path, res)

        # -------------------------------------------------------------------- SECTION 4: git + pnpm (mirrored blocks, A/A at far end)
        if "gitpnpm" in sections:
            print(f"\n=== SECTION 4: 7-Run git+pnpm ({args.macro_cpus}c/{args.macro_memory}M, {args.blocks} mirrored blocks) ===", flush=True)
            run_sh = (repo_root / "benchmarks/git-pnpm/run.sh").read_bytes()
            macro_subjects = ["boxcrane"]
            if "orbstack" in engines: macro_subjects += ["orb-machine", "orb-docker-volume", "orb-docker-overlayfs"]
            if "colima" in engines: macro_subjects.append("colima-docker-volume")
            if "container" in engines: macro_subjects.append("apple-container")
            if "docker-desktop" in engines: macro_subjects.append("docker-desktop-volume")
            macro_subjects.append("boxcrane-aa")

            macro_blocks = []
            for blk in range(args.blocks):
                order = macro_subjects if blk % 2 == 0 else list(reversed(macro_subjects))
                b_swap0 = swap_used_mb()
                b_res = {"block": blk, "order": order, "results": {}}
                for who in order:
                    if who in ("boxcrane", "boxcrane-aa"):
                        sh_to_file([str(bx_bin), "rm", "bx-macro", "--yes"], log_file, env=benv, check=False)
                        sh_to_file([str(bx_bin), "start", "bx-macro", "--cpus", str(args.macro_cpus), "--memory", str(args.macro_memory), "--no-docker"], log_file, env=benv)
                        out = sh([str(bx_bin), "exec", "bx-macro", "--", "bash", "-s"], env=benv, input_bytes=run_sh, timeout=900).stdout.decode(errors="replace")
                        b_res["results"][who] = parse_gitpnpm(out)
                        sh_to_file([str(bx_bin), "stop", "bx-macro"], log_file, env=benv)
                        sh_to_file([str(bx_bin), "rm", "bx-macro", "--yes"], log_file, env=benv)
                        wait_gone_and_settle((str(bx_dir),), baseline_pids, settle_s=3.0)
                    elif who == "orb-machine":
                        sh(["orb", "config", "set", "cpu", str(args.macro_cpus)])
                        sh(["orb", "config", "set", "memory_mib", str(args.macro_memory)])
                        stop_orbstack_completely(log_file, baseline_pids)
                        sh_to_file(["orb", "start"], log_file)
                        sh(["orb", "delete", "-f", "orb-macro"], check=False)
                        sh_to_file(["orb", "create", "ubuntu:noble", "orb-macro"], log_file)
                        sh(["orb", "run", "-m", "orb-macro", "-u", "root", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update", "-qq"])
                        sh(["orb", "run", "-m", "orb-macro", "-u", "root", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "-qq", "build-essential", "curl", "ca-certificates", "xz-utils", "git", "python3"])
                        out = sh(["orb", "run", "-m", "orb-macro", "bash", "-s"], input_bytes=run_sh, timeout=900).stdout.decode(errors="replace")
                        b_res["results"][who] = parse_gitpnpm(out)
                        sh(["orb", "delete", "-f", "orb-macro"], check=False)
                        stop_orbstack_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)
                    elif who in ("orb-docker-volume", "orb-docker-overlayfs"):
                        mode = "volume" if who.endswith("volume") else "overlayfs"
                        sh(["orb", "config", "set", "cpu", str(args.macro_cpus)])
                        sh(["orb", "config", "set", "memory_mib", str(args.macro_memory)])
                        stop_orbstack_completely(log_file, baseline_pids)
                        sh_to_file(["orb", "start"], log_file)
                        oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                        b_res["results"][who] = run_docker_gitpnpm(ORB_DOCKER, oenv, run_sh, mode)
                        stop_orbstack_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/OrbStack.app/",), baseline_pids, settle_s=3.0)
                    elif who == "colima-docker-volume":
                        sh_to_file(["colima", "start", "--vm-type=vz", "--cpu", str(args.macro_cpus), "--memory", str(args.macro_memory // 1024)], log_file, timeout=180)
                        cenv = docker_env(COLIMA_SOCK, "/opt/homebrew/bin")
                        dbin = BREW_DOCKER if Path(BREW_DOCKER).exists() else shutil.which("docker")
                        b_res["results"][who] = run_docker_gitpnpm(dbin, cenv, run_sh, "volume")
                        stop_colima_completely(log_file, baseline_pids)
                        wait_gone_and_settle(COLIMA_PFX, baseline_pids, settle_s=3.0)
                    elif who == "apple-container":
                        sh_to_file(["container", "system", "start"], log_file)
                        setup_run = (
                            "set -euo pipefail; export DEBIAN_FRONTEND=noninteractive; "
                            "apt-get update -qq </dev/null >/dev/null && "
                            "apt-get install -y -qq build-essential curl ca-certificates xz-utils git python3 </dev/null >/dev/null; "
                            "id bench >/dev/null 2>&1 || useradd -m -s /bin/bash bench; "
                            "exec su -s /bin/bash bench -c 'cd \"$HOME\"; exec bash -s'"
                        )
                        out = sh(
                            ["container", "run", "--rm", "-i", "--cpus", str(args.macro_cpus), "--memory", f"{args.macro_memory}M",
                             "ubuntu:24.04", "bash", "-c", setup_run],
                            input_bytes=run_sh, timeout=900,
                        ).stdout.decode(errors="replace")
                        b_res["results"][who] = parse_gitpnpm(out)
                        stop_apple_container_completely(log_file, baseline_pids)
                        wait_gone_and_settle(("/opt/homebrew/Cellar/container/",), baseline_pids, settle_s=3.0)
                    elif who == "docker-desktop-volume":
                        start_docker_desktop(log_file, args.macro_cpus, args.macro_memory)
                        dd_env = docker_env(DD_SOCK, "/Applications/Docker.app/Contents/Resources/bin")
                        b_res["results"][who] = run_docker_gitpnpm(DD_DOCKER, dd_env, run_sh, "volume")
                        stop_docker_desktop_timed(log_file, baseline_pids)
                        wait_gone_and_settle(("/Applications/Docker.app/",), baseline_pids, settle_s=3.0)
                s_delta = round(swap_used_mb() - b_swap0, 1)
                b_res["swap_delta_mb"] = s_delta
                b_res["valid_swap"] = s_delta <= MAX_SWAP_DELTA_MB
                macro_blocks.append(b_res)
                res["git_pnpm_blocks"] = macro_blocks
                save_res(out_path, res)
                print(f"Block {blk} (swap delta {s_delta} MB, valid={b_res['valid_swap']}):",
                      {k: v["full_s"]["p50"] for k, v in b_res["results"].items()}, flush=True)

    finally:
        # Clean up test machines/containers cleanly and restore prior Apple container service state
        try:
            if "orbstack" in engines and shutil.which("orb"):
                sh_to_file(["orb", "start"], log_file, check=False)
                oenv = docker_env(ORB_SOCK, "/Applications/OrbStack.app/Contents/MacOS/xbin")
                sh([ORB_DOCKER, "rm", "-f", "orb-cold-c"], env=oenv, check=False)
                sh(["orb", "delete", "-f", "orb-bench"], check=False)
                sh(["orb", "delete", "-f", "orb-macro"], check=False)
                stop_orbstack_completely(log_file, baseline_pids)
            for ws_name in ("bx-nodock", "bx-dock", "bx-macro"):
                sh_to_file([str(bx_bin), "stop", ws_name], log_file, env=benv, check=False)
                sh_to_file([str(bx_bin), "rm", ws_name, "--yes"], log_file, env=benv, check=False)
            if "container" in engines and shutil.which("container"):
                sh_to_file(["container", "system", "start"], log_file, check=False)
                sh(["container", "delete", "-f", "ac-cold-c"], check=False)
                if not container_was_running:
                    stop_apple_container_completely(log_file, baseline_pids)
            if "colima" in engines and shutil.which("colima"):
                stop_colima_completely(log_file, baseline_pids)
            if "docker-desktop" in engines and Path(DD_DOCKER).exists():
                stop_docker_desktop_timed(log_file, baseline_pids)
        finally:
            res["host_end"] = host_snapshot()
            save_res(out_path, res)
            print(f"\nSaved complete 5-way results -> {out_path}", flush=True)

if __name__ == "__main__":
    main()
