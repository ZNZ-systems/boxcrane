#!/usr/bin/env python3
"""Exact-timer solo quiet M6 benchmark: Boxcrane v0.10.0 (default native engine) vs Kiri 0.3.4 (vz & hvf).

Fixes the baseline Python subprocess.run(timeout=...) polling bug by using os.posix_spawn + blocking
os.waitpid(pid, 0) identically for EVERY engine, and uses the exact same official Docker CLI 29.10.2
binary for both Boxcrane and Kiri.
"""
import argparse, json, os, re, shutil, socket, statistics, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import harness as K

DOCKER = os.environ.get('DOCKER_BIN') or shutil.which('docker') or 'docker'
CLI_PLUGINS = Path(os.environ.get('DOCKER_CLI_PLUGINS', str(Path.home() / '.docker/cli-plugins')))
NULL_ACTIONS = [(os.POSIX_SPAWN_OPEN, i, '/dev/null', os.O_RDWR, 0) for i in (0, 1, 2)]


def exact(prog, *a, env=None):
    pid = os.posix_spawn(str(prog), [str(prog), *map(str, a)], env if env is not None else os.environ, file_actions=NULL_ACTIONS)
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
    for i in range(K.WARMUP + n):
        if pause:
            time.sleep(pause)
        t = timed(call)
        if i >= K.WARMUP:
            v.append(t)
    return v


class ExactKiri(K.Kiri):
    def __init__(self, o, vmm, idle=60):
        super().__init__(o, vmm, idle=idle)
        self.cli_home = Path(o.work) / f'clihome-{vmm}'
        (self.cli_home / '.docker').mkdir(parents=True, exist_ok=True)
        plug = self.cli_home / '.docker/cli-plugins'
        if not plug.exists() and CLI_PLUGINS.exists():
            os.symlink(str(CLI_PLUGINS), plug)
        self.cli_env = {'HOME': str(self.cli_home), 'PATH': '/usr/bin:/bin', 'DOCKER_HOST': f'unix://{self.socket}'}

    def run(self, network='bridge'):
        exact(DOCKER, 'run', '--rm', '--network', network, K.IMAGE, 'true', env=self.cli_env)

    def execute(self, c):
        exact(DOCKER, 'exec', c, 'true', env=self.cli_env)

    def container(self):
        return K.sh(DOCKER, 'run', '-d', '--rm', K.UBUNTU, 'sleep', '99999', env=self.cli_env).strip()

    def end(self, c):
        K.sh(DOCKER, 'kill', c, env=self.cli_env)

    def size(self):
        return K.sh(DOCKER, 'info', '--format', '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}', env=self.cli_env).strip()


class ExactBoxcrane:
    """Boxcrane v0.10.0 default native container engine (ZERO BOXCRANE_DOCKER env var)."""
    name = 'boxcrane'

    def __init__(self, o):
        self.dir = Path(o.boxcrane_out).resolve()
        self.bx = self.dir / 'bx'
        self.home = Path(o.work) / 'bx'
        self.home.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'BOXCRANE_NO_AUTO_INIT': '1'}
        # Remove any inherited BOXCRANE_DOCKER or BOXCRANE_VM so pure defaults run
        self.env.pop('BOXCRANE_DOCKER', None)
        self.env.pop('BOXCRANE_VM', None)
        self.socket = str(self.home / 'Library/Application Support/boxcrane/machines/dock/docker.sock')
        self.cli_home = Path(o.work) / 'clihome-bx'
        (self.cli_home / '.docker').mkdir(parents=True, exist_ok=True)
        plug = self.cli_home / '.docker/cli-plugins'
        if not plug.exists() and CLI_PLUGINS.exists():
            os.symlink(str(CLI_PLUGINS), plug)
        self.cli_env = {'HOME': str(self.cli_home), 'PATH': '/usr/bin:/bin', 'DOCKER_HOST': f'unix://{self.socket}'}

    def up(self, ws, docker=False):
        args = ['start', ws, '--cpus', '4', '--memory', '4096', '--docker' if docker else '--no-docker']
        exact(self.bx, *args, env=self.env)

    def off(self, ws):
        exact(self.bx, 'stop', ws, env=self.env)

    def vm(self):
        exact(self.dir / 'boxcrane', 'vm', '--', 'true', env=self.env)

    def true(self):
        exact(self.bx, 'exec', 'work', '--', 'true', env=self.env)

    def start(self):
        self.up('dock', docker=True)
        for image in (K.IMAGE, K.UBUNTU):
            if not K.sh(DOCKER, 'images', '-q', image, env=self.cli_env).strip():
                K.sh(DOCKER, 'pull', '-q', image, env=self.cli_env)
        self.run()

    def stop(self):
        self.off('dock')

    def run(self, network='bridge'):
        exact(DOCKER, 'run', '--rm', '--network', network, K.IMAGE, 'true', env=self.cli_env)

    def container(self):
        return K.sh(DOCKER, 'run', '-d', '--rm', K.UBUNTU, 'sleep', '99999', env=self.cli_env).strip()

    def execute(self, c):
        exact(DOCKER, 'exec', c, 'true', env=self.cli_env)

    def end(self, c):
        K.sh(DOCKER, 'kill', c, env=self.cli_env)

    def api(self, *a):
        return json.loads(K.sh(sys.executable, BASE / 'api.py', a[0], self.socket, *a[1:]))

    def size(self):
        return K.sh(DOCKER, 'info', '--format', '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}', env=self.cli_env).strip()

    def pids(self, ws='dock'):
        return [p for p, (_, c) in K.processes().items()
                if re.search(rf'boxcrane-vm --serve start {ws}\b', c)]


def build_bench(engines, work):
    """Compare docker build speed across Boxcrane v0.10.0 default native BuildKit and Kiri 0.3.4."""
    cases = {}
    ctx_base = Path(work) / 'build-ctx'
    if ctx_base.exists():
        shutil.rmtree(ctx_base)

    # 1. one_run
    d1 = ctx_base / 'one_run'; d1.mkdir(parents=True)
    (d1 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\nRUN echo hi > /hi\n')
    # 2. twenty_run
    d2 = ctx_base / 'twenty_run'; d2.mkdir(parents=True)
    (d2 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\n' + ''.join(f'RUN echo {i} > /f{i}\n' for i in range(20)))
    # 3. twenty_copy
    d3 = ctx_base / 'twenty_copy'; d3.mkdir(parents=True)
    for i in range(20):
        (d3 / f'a{i}.txt').write_text(f'payload-{i}\n')
    (d3 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\n' + ''.join(f'COPY a{i}.txt /a{i}.txt\n' for i in range(20)))

    out = {}
    for e in engines:
        e.start()
        try:
            e_res = {}
            for name, ctx, nocache in (
                ('one_run', d1, True),
                ('twenty_run', d2, True),
                ('twenty_copy', d3, True),
                ('all_cached', d2, False),
            ):
                # Warm once (populates cache for all_cached)
                tag = f'bench-{name}:latest'
                args = ['build', '-q', '-t', tag] + (['--no-cache'] if nocache else []) + [str(ctx)]
                exact(DOCKER, *args, env=e.cli_env)
                times = []
                for _ in range(5):
                    times.append(timed(lambda: exact(DOCKER, *args, env=e.cli_env)))
                e_res[name] = K.summary(times)
                print(f'build {e.name:10} {name:12} p50={e_res[name]["p50"]:7.1f} ms', flush=True)
            out[e.name] = e_res
        finally:
            e.stop()
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--kiri-app', required=True)
    p.add_argument('--boxcrane-out', required=True)
    p.add_argument('--work', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--runs', type=int, default=40)
    p.add_argument('--cold-rounds', type=int, default=15)
    p.add_argument('--busy', type=float, default=1.0)
    o = p.parse_args()
    o.cpus = 4
    o.memory = 4096

    work = Path(o.work); work.mkdir(parents=True, exist_ok=True)
    bx = ExactBoxcrane(o)
    kvz = ExactKiri(o, 'vz', idle=5)
    khv = ExactKiri(o, 'hvf', idle=5)
    engines = [bx, kvz, khv]

    # Pre-warm workspace 'work' and 'dock' images
    bx.up('work', docker=False); bx.off('work')

    res = {'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'exact_timer': True, 'docker_cli': K.sh(DOCKER, '--version').strip()}

    # 1. Warm API & CLI (2 mirrored blocks: bx, kvz, khv then khv, kvz, bx)
    warm_data, warm_loads, sizes = {}, [], {}
    for b in range(2):
        order = engines if b == 0 else engines[::-1]
        for e in order:
            busy_before = K.gate(o.busy)
            e.start()
            try:
                sizes[e.name] = e.size()
                add = lambda k, v: warm_data.setdefault(k, {}).setdefault(e.name, []).extend(v)
                for net in ('none', 'bridge'):
                    add(f'api_run_{net}', e.api('run', net, o.runs, 0))
                    add(f'cli_run_{net}', several(lambda net=net: e.run(net), o.runs))
                add('api_run_bridge_paused', e.api('run', 'bridge', o.runs, 0.25))
                add('cli_run_bridge_paused', several(e.run, 25, 0.25))
                c = e.container()
                add('api_exec', e.api('exec', c, o.runs, 0))
                add('cli_exec', several(lambda: e.execute(c), o.runs))
                e.end(c)
                if e.name == 'boxcrane':
                    bx.up('work', docker=False)
                    try:
                        add('workspace_exec', several(bx.true, o.runs))
                    finally:
                        bx.off('work')
                    add('own_vm', several(bx.vm, o.runs))
                    add('own_vm_paused', several(bx.vm, 20, 0.25))
            finally:
                e.stop()
            busy_after = K.busy()
            warm_loads.append({'block': b, 'engine': e.name, 'busy_before': busy_before, 'busy_after': busy_after})
            print(f'warm block {b} {e.name}: busy {busy_before} -> {busy_after}', flush=True)
    res['warm'] = {'sizes': sizes, 'load': warm_loads, **{k: {en: K.summary(v) for en, v in d.items()} for k, d in warm_data.items()}}
    Path(o.out).write_text(json.dumps(res, indent=2) + '\n')

    # 2. Cold starts (alternating order)
    cold_data, cold_loads = {}, []
    kvz.start(); khv.start()
    def bx_ws_cold():
        t = timed(lambda: bx.up('work', docker=False), bx.true)
        time.sleep(1.5); bx.off('work'); return t
    def bx_dkr_cold():
        t = timed(lambda: bx.up('dock', docker=True), bx.run)
        time.sleep(1.5); bx.off('dock'); return t
    def kiri_asleep(k):
        k.sleep(); return timed(k.run)
    def kiri_nothing(k):
        k.stop(); time.sleep(1); return timed(k.daemon, k.run)

    subjects = [
        ('boxcrane_vm', lambda: timed(bx.vm)),
        ('boxcrane_workspace', bx_ws_cold),
        ('boxcrane_docker', bx_dkr_cold),
        ('kiri-vz_asleep', lambda: kiri_asleep(kvz)),
        ('kiri-vz_no_daemon', lambda: kiri_nothing(kvz)),
        ('kiri-hvf_asleep', lambda: kiri_asleep(khv)),
        ('kiri-hvf_no_daemon', lambda: kiri_nothing(khv)),
    ]
    try:
        for r in range(o.cold_rounds):
            cold_loads.append(K.gate(o.busy))
            for key, fn in (subjects if r % 2 == 0 else subjects[::-1]):
                for k in (kvz, khv):
                    k.sleep()
                cold_data.setdefault(key, []).append(fn())
            print(f'cold round {r+1}/{o.cold_rounds} done (busy {cold_loads[-1]})', flush=True)
    finally:
        kvz.stop(); khv.stop()
    res['cold'] = {'load': cold_loads, **{k: K.summary(v) for k, v in cold_data.items()}}
    Path(o.out).write_text(json.dumps(res, indent=2) + '\n')

    # 3. 60-second idle memory (one engine at a time, zero interference)
    mem = {}
    # Boxcrane stopped = 0.0 MB
    mem['boxcrane_stopped'] = {'mb': 0.0, 'processes': []}
    # Boxcrane workspace without Docker
    K.gate(o.busy)
    bx.up('work', docker=False)
    try:
        time.sleep(60)
        mem['boxcrane_workspace_no_docker'] = K.footprint(bx.pids('work'))
    finally:
        bx.off('work')
    # Boxcrane default native Docker + 1 idle Ubuntu container (60s)
    K.gate(o.busy)
    bx.up('dock', docker=True)
    try:
        c = bx.container()
        time.sleep(60)
        pids = bx.pids('dock')
        assert len(pids) == 1
        mem['boxcrane_docker_one_container'] = K.footprint(pids)
        # Verify zero Apple VZ helper processes
        vz_helpers = [p for p, (_, cmd) in K.processes().items() if 'com.apple.Virtualization.VirtualMachine' in cmd]
        mem['boxcrane_vz_helpers'] = len(vz_helpers)
        bx.end(c)
    finally:
        bx.off('dock')
    # Kiri vz & hvf: idle (asleep, 0 containers) and 1 idle Ubuntu container (60s)
    for k in (kvz, khv):
        K.gate(o.busy)
        k.start()
        try:
            k.sleep()
            time.sleep(10)
            mem[f'{k.name}_idle_no_container'] = K.footprint(k.pids())
            c = k.container()
            time.sleep(60)
            mem[f'{k.name}_one_container'] = K.footprint(k.pids())
            k.end(c)
        finally:
            k.stop()
    res['memory'] = mem
    Path(o.out).write_text(json.dumps(res, indent=2) + '\n')

    # 4. docker build benchmark (native BuildKit vs Kiri vz & hvf)
    K.gate(o.busy)
    res['build'] = build_bench([bx, kvz, khv], work)
    Path(o.out).write_text(json.dumps(res, indent=2) + '\n')
    print('=== KIRI VS BOXCRANE v0.10.0 COMPLETE ===', flush=True)


if __name__ == '__main__':
    main()
