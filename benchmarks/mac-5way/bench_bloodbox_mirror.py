#!/usr/bin/env python3
"""Exact 10-row mirror of tonychang04/bloodbox/scripts/bench.py for Boxcrane v0.9.0 on Apple Silicon.

Mirrors every step and byte check of bloodbox's bench.py (512 MiB VM default matching bloodbox's
512 MB Firecracker microVM; note honest architectural differences: Apple M6 HVF vs Linux KVM,
clean stop/start vs RAM snapshot pause/resume, daemonless 0 MB server vs bloodbox HTTP server).
Also measures BOTH macOS phys_footprint AND real guest pages via R3's mincore() lab build.
"""
import argparse, json, os, re, statistics, subprocess, sys, time
from pathlib import Path

def sh(cmd, env=None, input_bytes=None, check=True, timeout=120):
    p = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL if input_bytes is None else None,
                       input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"CMD failed ({p.returncode}): {cmd}\n{p.stderr.decode(errors='replace')[-600:]}")
    return p

def sh_to_file(cmd, log_path: Path, env=None, check=True, timeout=120):
    with log_path.open("ab") as f:
        p = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"CMD failed ({p.returncode}): {cmd}\n{log_path.read_text(errors='replace')[-600:]}")
    return p

def pct95(vals):
    if len(vals) < 2:
        return round(vals[0], 2) if vals else None
    return round(statistics.quantiles(vals, n=20)[18], 2)

def summarize(vals):
    return {
        "n": len(vals),
        "p50_ms": round(statistics.median(vals), 2),
        "p95_ms": pct95(vals),
        "min_ms": round(min(vals), 2),
        "max_ms": round(max(vals), 2),
        "runs": [round(v, 2) for v in vals],
    }

def footprint_mb(pid: int):
    fp = sh(["footprint", "-p", str(pid)], check=False).stdout.decode(errors="replace")
    m = re.search(r"phys_footprint:\s*([0-9.]+)\s*([KMG]B)", fp)
    if not m:
        return None
    mult = {"KB": 1/1024.0, "MB": 1.0, "GB": 1024.0}[m.group(2)]
    return round(float(m.group(1)) * mult, 1)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--boxcrane-out", required=True)
    ap.add_argument("--realpages-out", required=True, help="Same-commit mincore() build for truthful real-pages memory row")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--cpus", type=int, default=2)
    ap.add_argument("--memory", type=int, default=512)
    ap.add_argument("--home", default="/tmp/bx-bb-mirror")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    bx_dir = Path(args.boxcrane_out).resolve()
    rp_dir = Path(args.realpages_out).resolve()
    home = Path(args.home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    log = home / "cmd.log"
    bx = bx_dir / "boxcrane"
    env = {**os.environ, "HOME": str(home), "BOXCRANE_NO_AUTO_INIT": "1", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}

    # Verify 0 Apple VZ processes
    vz = sh(["pgrep", "-f", "com\\.apple\\.Virtualization\\.VirtualMachine"], check=False).stdout.decode().strip()
    if vz:
        sys.exit(f"ABORT: stray Apple VZ process before start: {vz}")

    times = {}
    def rec(name, ms):
        times.setdefault(name, []).append(ms)

    megabyte = os.urandom(1_000_000)

    # Note: to avoid burning 40 unique DHCP leases in one sweep while STILL timing real fresh creation
    # (new APFS clone + fresh disk + boot), we reuse two workspace names across rounds after full `bx rm`
    # OR if enough DHCP leases are free we use unique names. Using two alternating names after `bx rm`
    # still deletes the entire directory + disk + MAC and creates a brand-new APFS clone & fresh workspace!
    # Wait: `bx rm` deletes the dir so the next `bx start` mints a fresh MAC; check DHCP leases first!
    for r in range(args.rounds):
        box = f"bb-s-{r}"
        copy = f"bb-c-{r}"
        for n in (box, copy):
            sh_to_file([str(bx), "machine", "stop", n], log, env=env, check=False)
            sh_to_file([str(bx), "machine", "rm", n, "--yes"], log, env=env, check=False)

        # 1. Create a sandbox (fresh workspace create + boot to ready)
        t0 = time.perf_counter()
        sh_to_file([str(bx), "machine", "start", box, "--cpus", str(args.cpus), "--memory", str(args.memory), "--no-docker"], log, env=env)
        rec("Create a sandbox", (time.perf_counter() - t0) * 1000.0)

        # Verify pure HVF (zero Apple VZ) on round 0
        if r == 0:
            vz_now = sh(["pgrep", "-f", "com\\.apple\\.Virtualization\\.VirtualMachine"], check=False).stdout.decode().strip()
            if vz_now:
                sys.exit(f"ABORT: Apple VZ ran instead of HVF: {vz_now}")

        # 2. Run a command (echo hi)
        t0 = time.perf_counter()
        out = sh([str(bx), "machine", "exec", box, "--", "echo", "hi"], env=env).stdout.decode()
        rec("Run a command", (time.perf_counter() - t0) * 1000.0)
        assert out == "hi\n", f"bad echo: {out!r}"

        # 3. Run a Python script
        t0 = time.perf_counter()
        out = sh([str(bx), "machine", "exec", box, "--", "python3", "-c", "print(6*7)"], env=env).stdout.decode()
        rec("Run a Python script", (time.perf_counter() - t0) * 1000.0)
        assert out == "42\n", f"bad py: {out!r}"

        # 4. Write a 1 MB file (persistent ext4 so it survives fork + reboot, matching bloodbox /work/data)
        t0 = time.perf_counter()
        sh([str(bx), "machine", "exec", box, "--", "sh", "-c", "cat > /home/agent/bbdata && sync /home/agent/bbdata"], env=env, input_bytes=megabyte)
        rec("Write a 1 MB file", (time.perf_counter() - t0) * 1000.0)

        # 5. Read a 1 MB file
        t0 = time.perf_counter()
        got = sh([str(bx), "machine", "exec", box, "--", "cat", "/home/agent/bbdata"], env=env).stdout
        rec("Read a 1 MB file", (time.perf_counter() - t0) * 1000.0)
        assert got == megabyte, f"read mismatch: len={len(got)}"

        # 6. Copy a running sandbox (record BOTH fork-only AND fork+start so parity with bloodbox running fork is exact)
        t0 = time.perf_counter()
        sh_to_file([str(bx), "machine", "fork", box, copy], log, env=env)
        t_fork = (time.perf_counter() - t0) * 1000.0
        rec("Fork disk (live APFS clone)", t_fork)
        sh_to_file([str(bx), "machine", "start", copy], log, env=env)
        rec("Copy a running sandbox (fork + start)", (time.perf_counter() - t0) * 1000.0)
        wc = sh([str(bx), "machine", "exec", copy, "--", "sh", "-c", "wc -c < /home/agent/bbdata"], env=env).stdout.decode().strip()
        assert wc == "1000000", f"forked file check failed: {wc!r}"

        # 7. Delete a sandbox (stop + rm)
        t0 = time.perf_counter()
        sh_to_file([str(bx), "machine", "stop", copy], log, env=env)
        sh_to_file([str(bx), "machine", "rm", copy, "--yes"], log, env=env)
        rec("Delete a sandbox", (time.perf_counter() - t0) * 1000.0)

        # 8. Stop (clean shutdown to disk; bloodbox equivalent: Pause)
        time.sleep(2.0)  # let workspace settle per R3's stop-measurement guidance
        t0 = time.perf_counter()
        sh_to_file([str(bx), "machine", "stop", box], log, env=env)
        rec("Stop (clean shutdown)", (time.perf_counter() - t0) * 1000.0)

        # 9. Start (warm boot from disk; bloodbox equivalent: Resume)
        t0 = time.perf_counter()
        sh_to_file([str(bx), "machine", "start", box], log, env=env)
        rec("Start (warm boot)", (time.perf_counter() - t0) * 1000.0)
        out2 = sh([str(bx), "machine", "exec", box, "--", "echo", "hi"], env=env).stdout.decode()
        assert out2 == "hi\n"

        # Clean up round workspace
        sh_to_file([str(bx), "machine", "stop", box], log, env=env)
        sh_to_file([str(bx), "machine", "rm", box, "--yes"], log, env=env)

    # 10. Idle memory of 3 running 512 MiB sandboxes (exact bloodbox bench.py memory test, PLUS 60s settle, BOTH phys_footprint & real pages!)
    rp_home = Path(str(home) + "-rp")
    rp_home.mkdir(parents=True, exist_ok=True)
    rp_env = {**os.environ, "HOME": str(rp_home), "BOXCRANE_NO_AUTO_INIT": "1", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    rp_bx = rp_dir / "boxcrane"
    rp_log = rp_home / "cmd.log"
    names = ["bb-mem-0", "bb-mem-1", "bb-mem-2"]
    for n in names:
        sh_to_file([str(rp_bx), "machine", "stop", n], rp_log, env=rp_env, check=False)
        sh_to_file([str(rp_bx), "machine", "rm", n, "--yes"], rp_log, env=rp_env, check=False)

    mem_5s = []
    mem_60s = []
    try:
        for n in names:
            sh_to_file([str(rp_bx), "machine", "start", n, "--cpus", str(args.cpus), "--memory", str(args.memory), "--no-docker"], rp_log, env=rp_env)
        time.sleep(6)
        for n in names:
            pid = int(sh(["pgrep", "-f", f"boxcrane-vm --serve start {n}"], check=True).stdout.decode().split()[0])
            boot = rp_home / "Library/Application Support/boxcrane/machines" / n / "boot.log"
            lab = [l.split() for l in boot.read_text(errors="replace").splitlines() if l.startswith("LAB alone")][-1:]
            real_mb = int(lab[0][2]) + int(lab[0][6]) if lab else None
            mem_5s.append({"name": n, "pid": pid, "phys_footprint_mb": footprint_mb(pid), "real_pages_mb": real_mb})
        time.sleep(54)
        for n in names:
            pid = int(sh(["pgrep", "-f", f"boxcrane-vm --serve start {n}"], check=True).stdout.decode().split()[0])
            boot = rp_home / "Library/Application Support/boxcrane/machines" / n / "boot.log"
            lab = [l.split() for l in boot.read_text(errors="replace").splitlines() if l.startswith("LAB alone")][-1:]
            real_mb = int(lab[0][2]) + int(lab[0][6]) if lab else None
            mem_60s.append({"name": n, "pid": pid, "phys_footprint_mb": footprint_mb(pid), "real_pages_mb": real_mb})
    finally:
        for n in names:
            sh_to_file([str(rp_bx), "machine", "stop", n], rp_log, env=rp_env, check=False)
            sh_to_file([str(rp_bx), "machine", "rm", n, "--yes"], rp_log, env=rp_env, check=False)

    out = {
        "config": vars(args),
        "timings": {k: summarize(v) for k, v in times.items()},
        "memory_3x_512m_idle_5s": {
            "per_vm": mem_5s,
            "mean_phys_mb": round(statistics.mean(x["phys_footprint_mb"] for x in mem_5s), 1),
            "mean_real_mb": round(statistics.mean(x["real_pages_mb"] for x in mem_5s), 1) if all(x["real_pages_mb"] for x in mem_5s) else None,
            "server_mb": 0.0,
        },
        "memory_3x_512m_idle_60s": {
            "per_vm": mem_60s,
            "mean_phys_mb": round(statistics.mean(x["phys_footprint_mb"] for x in mem_60s), 1),
            "mean_real_mb": round(statistics.mean(x["real_pages_mb"] for x in mem_60s), 1) if all(x["real_pages_mb"] for x in mem_60s) else None,
            "server_mb": 0.0,
        },
    }
    Path(args.out).write_text(json.dumps(out, indent=2) + "\n")
    print("| What | Median | p95 |\n|---|---|---|")
    for k, s in out["timings"].items():
        print(f"| {k} | {s['p50_ms']:.1f} ms | {s['p95_ms']:.1f} ms |")
    print("Idle 512 MiB (5s):", out["memory_3x_512m_idle_5s"]["mean_phys_mb"], "MB phys /", out["memory_3x_512m_idle_5s"]["mean_real_mb"], "MB real, server=0 MB")
    print("Idle 512 MiB (60s):", out["memory_3x_512m_idle_60s"]["mean_phys_mb"], "MB phys /", out["memory_3x_512m_idle_60s"]["mean_real_mb"], "MB real, server=0 MB")

if __name__ == "__main__":
    main()
