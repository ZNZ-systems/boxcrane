#!/usr/bin/env python3
"""Boxcrane and Kiri on one Mac: starts, commands, cold starts and idle memory.

Kiri runs from an unpacked Kiri.app with a HOME of its own, so it installs nothing. See README.md.

    python3 bench.py --kiri-app DIR/Kiri.app --boxcrane-out DIR --work /tmp/kb --sections warm,cold,memory --out results.json

- warm:   engines take turns, one alive at a time, in the order A B C, C B A, and so on.
- cold:   one start of each per round, the order reversed in every second round.
- memory: all engines at once, because an idle engine does not disturb another one's footprint.
"""
import argparse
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


def sh(*a, env=None, check=True, timeout=180):
    p = subprocess.run([str(x) for x in a], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f'{a} ended with {p.returncode}: {p.stdout[-300:]!r} {p.stderr[-500:]!r}')
    return p.stdout.decode(errors='replace')


def quiet(*a, env=None):
    """For commands that leave something running: a pipe would stay open and the timer would wait for it."""
    p = subprocess.run([str(x) for x in a], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    if p.returncode:
        raise RuntimeError(f'{a} ended with {p.returncode}')


def timed(*calls):
    t = time.perf_counter()
    for c in calls:
        c()
    return (time.perf_counter() - t) * 1000


def summary(v):
    s = sorted(v)
    return {'n': len(v), 'p50': round(statistics.median(v), 2), 'p95': round(s[max(0, -(-len(s) * 95 // 100) - 1)], 2) if len(v) >= 20 else None,
            'min': round(s[0], 2), 'max': round(s[-1], 2), 'runs': [round(x, 2) for x in v]}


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
    """Waits until the Mac is quiet and returns the CPUs then in use. macOS analyses photos and text in bursts of several CPUs."""
    end = time.time() + patience
    while (now := busy()) > limit:
        if time.time() > end:
            raise RuntimeError(f'the Mac was never quiet: {now} CPUs in use')
        time.sleep(3)
    return now


class Kiri:
    def __init__(self, o, vmm, idle=60):
        self.name, self.vmm, self.app, self.p = f'kiri-{vmm}', vmm, Path(o.kiri_app).resolve(), None
        self.home = Path(o.work) / f'home-kiri-{vmm}'
        self.home.mkdir(parents=True, exist_ok=True)
        self.socket = str(self.home / '.kiri/run/docker.sock')
        port = 38080 if vmm == 'vz' else 38090
        self.env = {**os.environ, 'HOME': str(self.home), 'KIRI_VMM': vmm, 'KIRI_CPUS': str(o.cpus), 'KIRI_MEMORY_MIB': str(o.memory), 'KIRI_IDLE_SECS': str(idle),
                    'KIRI_NO_FINDER': '1', 'KIRI_HTTP_PORT': str(port), 'KIRI_HTTPS_PORT': str(port + 1), 'DOCKER_HOST': f'unix://{self.socket}'}
        self.docker = self.app / 'Contents/Resources/bin/docker'
        self.log = open(Path(o.work) / f'{self.name}.log', 'ab')

    def daemon(self):
        self.p = subprocess.Popen([str(self.app / 'Contents/MacOS/kiri'), 'daemon'], env=self.env, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        for _ in range(20000):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(self.socket)
                return s.close()
            except OSError:
                s.close()
                time.sleep(.0005)
        raise RuntimeError('the Kiri daemon did not answer')

    def start(self):
        self.daemon()
        for image in (IMAGE, UBUNTU):
            if not sh(self.docker, 'images', '-q', image, env=self.env).strip():
                sh(self.docker, 'pull', '-q', image, env=self.env)
        self.run()

    def stop(self):
        if self.p:
            self.p.terminate()
            self.p.wait(30)
            self.p = None

    def awake(self): return json.loads(sh(self.app / 'Contents/MacOS/kiri', 'engine', 'status', '--json', env=self.env))['awake']

    def sleep(self):
        for _ in range(300):
            if not self.awake():
                return time.sleep(1)
            time.sleep(.1)
        raise RuntimeError('the VM of Kiri did not go to sleep')

    def run(self, network='bridge'): quiet(self.docker, 'run', '--rm', '--network', network, IMAGE, 'true', env=self.env)
    def container(self): return sh(self.docker, 'run', '-d', '--rm', UBUNTU, 'sleep', '99999', env=self.env).strip()
    def execute(self, c): quiet(self.docker, 'exec', c, 'true', env=self.env)
    def end(self, c): sh(self.docker, 'kill', c, env=self.env)
    def api(self, *a): return json.loads(sh(sys.executable, HERE / 'api.py', a[0], self.socket, *a[1:]))
    def size(self): return sh(self.docker, 'info', '--format', '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}', env=self.env).strip()

    def pids(self):
        helper = [p for p, (_, c) in processes().items() if 'com.apple.Virtualization.VirtualMachine' in c] if self.vmm == 'vz' else []
        return [self.p.pid, *helper]


class Boxcrane:
    """`dock` is a workspace with Docker, `work` one without. Their dockerd is only reachable in Linux, so api.py runs there."""
    name, socket = 'boxcrane', '/var/run/docker.sock'

    def __init__(self, o):
        self.dir = Path(o.boxcrane_out).resolve()
        self.env = {**os.environ, 'HOME': str(Path(o.work) / 'bx'), 'BOXCRANE_NO_AUTO_INIT': '1'}
        self.bx = self.dir / 'bx'

    def on(self, ws, *a): return [self.bx, 'exec', ws, '--', *a]
    def up(self, ws): quiet(self.bx, 'start', ws, env=self.env)
    def off(self, ws): quiet(self.bx, 'stop', ws, env=self.env)
    def true(self): quiet(*self.on('work', 'true'), env=self.env)
    def vm(self): quiet(self.dir / 'boxcrane', 'vm', '--', 'true', env=self.env)
    def start(self): self.up('dock'); self.up('work'); self.run()
    def stop(self): self.off('dock'); self.off('work')
    def run(self, network='bridge'): quiet(*self.on('dock', 'docker', 'run', '--rm', '--network', network, IMAGE, 'true'), env=self.env)
    def container(self): return sh(*self.on('dock', 'docker', 'run', '-d', '--rm', UBUNTU, 'sleep', '99999'), env=self.env).strip()
    def execute(self, c): quiet(*self.on('dock', 'docker', 'exec', c, 'true'), env=self.env)
    def end(self, c): sh(*self.on('dock', 'docker', 'kill', c), env=self.env)
    def api(self, *a): return json.loads(sh(*self.on('dock', 'python3', '/home/agent/api.py', a[0], self.socket, *a[1:]), env=self.env))
    def size(self): return sh(*self.on('dock', 'docker', 'info', '--format', '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}'), env=self.env).strip()

    def pids(self, ws):
        return [p for p, (_, c) in processes().items() if c.startswith((str(self.dir), str(self.dir).replace('/private', '', 1))) and re.search(rf'boxcrane-vm --serve start {ws}\b', c)]


def several(call, n, pause=0.0):
    v = []
    for i in range(WARMUP + n):
        time.sleep(pause)
        t = timed(call)
        if i >= WARMUP:
            v.append(t)
    return v


def warm(engines, n, pause, blocks, limit):
    data, loads, sizes = {}, [], {}
    for b in range(blocks):
        for e in engines if b % 2 == 0 else engines[::-1]:
            loads.append({'engine': e.name, 'busy_cpus_before': gate(limit)})
            add = lambda key, v: data.setdefault(key, {}).setdefault(e.name, []).extend(v)
            e.start()
            try:
                sizes.setdefault(e.name, e.size())
                for network in ('none', 'bridge'):
                    add(f'api_run_{network}', e.api('run', network, n, 0))
                    add(f'cli_run_{network}', several(lambda: e.run(network), n))
                add('api_run_bridge_paused', e.api('run', 'bridge', n, pause))
                add('cli_run_bridge_paused', several(e.run, n, pause))
                c = e.container()
                add('api_exec', e.api('exec', c, n, 0))
                add('cli_exec', several(lambda: e.execute(c), n))
                e.end(c)
                if e.name == 'boxcrane':
                    add('own_vm', several(e.vm, n))
                    add('own_vm_paused', several(e.vm, n, pause))
                    add('workspace_exec', several(e.true, n))
            finally:
                e.stop()
            loads[-1]['busy_cpus_after'] = busy()
            print('warm', e.name, loads[-1], flush=True)
    return {'sizes': sizes, 'pause_seconds': pause, 'load': loads, **{k: {e: summary(v) for e, v in d.items()} for k, d in data.items()}}


def cold(o, engines, rounds, limit):
    """From no running VM to the end of the first `true`. Kiri keeps its daemon and puts only its VM to sleep, as it does by itself after a minute."""
    data, loads = {}, []
    kiris, box = [e for e in engines if isinstance(e, Kiri)], next(e for e in engines if e.name == 'boxcrane')

    def asleep(k):
        k.sleep()
        return timed(k.run)

    def nothing(k):
        k.stop()
        time.sleep(1)
        return timed(k.daemon, k.run)

    def workspace():
        t = timed(lambda: box.up('work'), box.true)
        time.sleep(1)
        box.off('work')
        return t

    def docker():
        t = timed(lambda: box.up('dock'), box.run)
        time.sleep(1)
        box.off('dock')
        return t

    subjects = [('boxcrane_vm', lambda: timed(box.vm)), ('boxcrane_workspace', workspace), ('boxcrane_docker', docker)]
    for k in kiris:
        k.start()
        subjects += [(f'{k.name}_asleep', lambda k=k: asleep(k)), (f'{k.name}_no_daemon', lambda k=k: nothing(k))]
    try:
        for r in range(rounds):
            loads.append(gate(limit))
            for key, call in subjects if r % 2 == 0 else subjects[::-1]:
                for k in kiris:
                    k.sleep()
                data.setdefault(key, []).append(call())
            print('cold round', r + 1, flush=True)
    finally:
        for k in kiris:
            k.stop()
    return {'busy_cpus_before_rounds': loads, **{k: summary(v) for k, v in data.items()}}


def memory(engines, settle):
    result = {}
    kiris, box = [e for e in engines if isinstance(e, Kiri)], next(e for e in engines if e.name == 'boxcrane')
    try:
        for k in kiris:
            k.start()
        box.up('work')
        box.true()
        for k in kiris:
            k.sleep()
        time.sleep(settle)
        for k in kiris:
            assert not k.awake()
            result[f'{k.name}_vm_asleep'] = footprint([k.p.pid])
        result['boxcrane_no_workspace'] = {'mb': 0.0, 'processes': []}
        result['boxcrane_workspace'] = footprint(box.pids('work'))
        box.off('work')
        box.up('dock')
        running = [(e, e.container()) for e in [*kiris, box]]
        time.sleep(settle)
        for e, _ in running:
            result[f'{e.name}_one_container'] = footprint(box.pids('dock') if e is box else e.pids())
        for e, c in running:
            e.end(c)
    finally:
        for k in kiris:
            k.stop()
        box.off('dock')
    return {'settle_seconds': settle, **result}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--kiri-app', required=True)
    p.add_argument('--boxcrane-out', required=True, help='folder with boxcrane, bx, boxcrane-vm, kernel, ramdisk, alpine.img, ubuntu.img and ubuntu-start')
    p.add_argument('--work', required=True, help='short path for the HOME folders; WORK/bx needs the workspaces `work` and `dock`')
    p.add_argument('--sections', default='warm,cold,memory')
    p.add_argument('--cpus', type=int, default=4)
    p.add_argument('--memory', type=int, default=4096)
    p.add_argument('--runs', type=int, default=10, help='per block')
    p.add_argument('--blocks', type=int, default=4, help='even, so that each order is used equally often')
    p.add_argument('--busy', type=float, default=1.5, help='start a block or round only when the Mac uses at most this many CPUs')
    p.add_argument('--rounds', type=int, default=15)
    p.add_argument('--pause', type=float, default=.25)
    p.add_argument('--settle', type=int, default=60)
    p.add_argument('--out', required=True)
    o = p.parse_args()
    out = Path(o.out)
    res = json.loads(out.read_text()) if out.exists() else {}
    for section in o.sections.split(','):
        engines = [Kiri(o, 'vz', 60 if section == 'warm' else 2), Kiri(o, 'hvf', 60 if section == 'warm' else 2), Boxcrane(o)]
        begin = {'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'busy_cpus': busy(), 'macos': sh('sw_vers', '-productVersion').strip(), 'chip': sh('sysctl', '-n', 'machdep.cpu.brand_string').strip()}
        got = warm(engines, o.runs, o.pause, o.blocks, o.busy) if section == 'warm' else cold(o, engines, o.rounds, o.busy) if section == 'cold' else memory(engines, o.settle)
        res[section] = {'begin': begin, **got}
        out.write_text(json.dumps(res, indent=1) + '\n')
    print('done', flush=True)


if __name__ == '__main__':
    main()
