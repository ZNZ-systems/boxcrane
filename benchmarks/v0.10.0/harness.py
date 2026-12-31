"""Shared benchmark primitives for the Boxcrane v0.10.0 Apple M6 suite.

Provides exact blocking-waitpid command timing (`exact`, `timed`, `several`),
host quiet-gate checks (`busy`, `gate`), `phys_footprint` accounting, and the
unpacked `Kiri.app` runner helper imported by `bench_*_v010.py`.
"""
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE, UBUNTU, WARMUP = 'alpine:3.21', 'ubuntu:24.04', 5
NULL_ACTIONS = [(os.POSIX_SPAWN_OPEN, i, '/dev/null', os.O_RDWR, 0) for i in (0, 1, 2)]


def sh(*a, env=None, check=True, timeout=180):
    p = subprocess.run(
        [str(x) for x in a],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if check and p.returncode:
        raise RuntimeError(f'{a} ended with {p.returncode}: {p.stdout[-300:]!r} {p.stderr[-500:]!r}')
    return p.stdout.decode(errors='replace')


def boxcrane_cmd(box_out):
    """Return [bx] if present in box_out, else [boxcrane, 'machine']."""
    d = Path(box_out).resolve()
    bx = d / 'bx'
    return [bx] if bx.exists() else [d / 'boxcrane', 'machine']


def quiet(*a, env=None):
    """Run a setup/teardown command whose child may keep stdio open."""
    p = subprocess.run(
        [str(x) for x in a],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=180,
    )
    if p.returncode:
        raise RuntimeError(f'{a} ended with {p.returncode}')


def exact(prog, *a, env=None):
    """Spawn and wait via blocking waitpid(2), avoiding Python subprocess polling jitter."""
    pid = os.posix_spawn(
        str(prog),
        [str(prog), *map(str, a)],
        env if env is not None else os.environ,
        file_actions=NULL_ACTIONS,
    )
    _, st = os.waitpid(pid, 0)
    if st:
        raise RuntimeError(f'{prog} {a} exited with status {st}')


def timed(*calls):
    t = time.perf_counter()
    for c in calls:
        c()
    return (time.perf_counter() - t) * 1000.0


def several(call, n, pause=0.0):
    v = []
    for i in range(WARMUP + n):
        if pause:
            time.sleep(pause)
        t = timed(call)
        if i >= WARMUP:
            v.append(t)
    return v


def summary(v):
    s = sorted(v)
    return {
        'n': len(v),
        'p50': round(statistics.median(v), 2),
        'p95': round(s[max(0, -(-len(s) * 95 // 100) - 1)], 2) if len(v) >= 20 else None,
        'min': round(s[0], 2),
        'max': round(s[-1], 2),
        'runs': [round(x, 2) for x in v],
    }


def processes():
    rows = {}
    for line in sh('ps', '-axo', 'pid=,ppid=,command=').splitlines():
        pid, parent, command = line.strip().split(None, 2)
        rows[int(pid)] = (int(parent), command)
    return rows


def footprint(pids):
    total, parts = 0.0, []
    for pid in pids:
        m = re.search(r'phys_footprint:\s*([0-9.]+)\s*([KMG]B)', sh('footprint', '-p', pid, check=False))
        if not m:
            raise RuntimeError(f'no footprint for {pid}')
        mb = float(m[1]) * {'KB': 1 / 1024, 'MB': 1, 'GB': 1024}[m[2]]
        total += mb
        parts.append({'command': os.path.basename(processes()[pid][1].split(' ')[0]), 'mb': round(mb, 1)})
    return {'mb': round(total, 1), 'processes': parts}


def busy():
    """CPUs in use on the whole Mac before a block starts."""
    idle = re.findall(r'([0-9.]+)% idle', sh('top', '-l', '2', '-s', '1', '-n', '0'))[-1]
    return round((100 - float(idle)) / 100 * os.cpu_count(), 2)


def gate(limit, patience=1200):
    """Wait until the Mac is quiet and return the CPUs then in use."""
    end = time.time() + patience
    while (now := busy()) > limit:
        if time.time() > end:
            raise RuntimeError(f'the Mac was never quiet: {now} CPUs in use')
        time.sleep(3)
    return now


class Kiri:
    """Runs Kiri from an unpacked Kiri.app inside an isolated HOME directory."""

    def __init__(self, o, vmm, idle=60):
        self.name, self.vmm, self.app, self.p = f'kiri-{vmm}', vmm, Path(o.kiri_app).resolve(), None
        self.home = Path(o.work) / f'home-kiri-{vmm}'
        self.home.mkdir(parents=True, exist_ok=True)
        self.socket = str(self.home / '.kiri/run/docker.sock')
        port = 38080 if vmm == 'vz' else 38090
        self.env = {
            **os.environ,
            'HOME': str(self.home),
            'KIRI_VMM': vmm,
            'KIRI_CPUS': str(o.cpus),
            'KIRI_MEMORY_MIB': str(o.memory),
            'KIRI_IDLE_SECS': str(idle),
            'KIRI_NO_FINDER': '1',
            'KIRI_HTTP_PORT': str(port),
            'KIRI_HTTPS_PORT': str(port + 1),
            'DOCKER_HOST': f'unix://{self.socket}',
        }
        self.docker = self.app / 'Contents/Resources/bin/docker'
        self.log = open(Path(o.work) / f'{self.name}.log', 'ab')

    def daemon(self):
        self.p = subprocess.Popen(
            [str(self.app / 'Contents/MacOS/kiri'), 'daemon'],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=self.log,
        )
        for _ in range(20000):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(self.socket)
                return s.close()
            except OSError:
                s.close()
                time.sleep(0.0005)
        raise RuntimeError('the Kiri daemon did not answer')

    def start(self):
        try:
            self.daemon()
            for image in (IMAGE, UBUNTU):
                if not sh(self.docker, 'images', '-q', image, env=self.env).strip():
                    sh(self.docker, 'pull', '-q', image, env=self.env)
            self.run()
        except Exception:
            self.stop()
            raise

    def stop(self):
        if self.p:
            self.p.terminate()
            self.p.wait(30)
            self.p = None

    def awake(self):
        return json.loads(sh(self.app / 'Contents/MacOS/kiri', 'engine', 'status', '--json', env=self.env))['awake']

    def sleep(self):
        for _ in range(300):
            if not self.awake():
                return time.sleep(1)
            time.sleep(0.1)
        raise RuntimeError('the VM of Kiri did not go to sleep')

    def run(self, network='bridge'):
        exact(self.docker, 'run', '--rm', '--network', network, IMAGE, 'true', env=self.env)

    def container(self):
        return sh(self.docker, 'run', '-d', '--rm', UBUNTU, 'sleep', '99999', env=self.env).strip()

    def execute(self, c):
        exact(self.docker, 'exec', c, 'true', env=self.env)

    def end(self, c):
        sh(self.docker, 'kill', c, env=self.env)

    def api(self, *a):
        return json.loads(sh(sys.executable, HERE / 'api.py', a[0], self.socket, *a[1:]))

    def size(self):
        return sh(
            self.docker, 'info', '--format',
            '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}',
            env=self.env,
        ).strip()

    def pids(self):
        helper = [p for p, (_, c) in processes().items() if 'com.apple.Virtualization.VirtualMachine' in c] if self.vmm == 'vz' else []
        return [self.p.pid, *helper]
