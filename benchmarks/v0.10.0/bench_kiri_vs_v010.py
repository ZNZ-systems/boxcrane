#!/usr/bin/env python3
"""Exact-timer solo quiet M6 benchmark: Boxcrane v0.10.0 (default native engine) vs Kiri 0.3.4 (vz & hvf).

Uses os.posix_spawn + blocking os.waitpid(pid, 0) from harness.py identically for EVERY engine,
and calls the exact same official Docker CLI binary over each runtime's Unix docker.sock.
"""
import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import harness as K

DOCKER = os.environ.get('DOCKER_BIN') or shutil.which('docker') or 'docker'
CLI_PLUGINS = Path(os.environ.get('DOCKER_CLI_PLUGINS', str(Path.home() / '.docker/cli-plugins')))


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
        K.exact(DOCKER, 'run', '--rm', '--network', network, K.IMAGE, 'true', env=self.cli_env)

    def execute(self, c):
        K.exact(DOCKER, 'exec', c, 'true', env=self.cli_env)

    def container(self):
        return K.sh(DOCKER, 'run', '-d', '--rm', K.UBUNTU, 'sleep', '99999', env=self.cli_env).strip()

    def end(self, c):
        K.sh(DOCKER, 'kill', c, env=self.cli_env)

    def size(self):
        return K.sh(
            DOCKER, 'info', '--format',
            '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}',
            env=self.cli_env,
        ).strip()


class ExactBoxcrane:
    """Boxcrane v0.10.0 default native container engine (zero BOXCRANE_DOCKER env var)."""
    name = 'boxcrane'

    def __init__(self, o):
        self.dir = Path(o.boxcrane_out).resolve()
        self.bx_cmd = K.boxcrane_cmd(self.dir)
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
        K.exact(*self.bx_cmd, *args, env=self.env)

    def off(self, ws, check=True):
        if check:
            K.exact(*self.bx_cmd, 'stop', ws, env=self.env)
        else:
            K.sh(*self.bx_cmd, 'stop', ws, env=self.env, check=False)

    def vm(self):
        K.exact(self.dir / 'boxcrane', 'vm', '--', 'true', env=self.env)

    def true(self):
        K.exact(*self.bx_cmd, 'exec', 'work', '--', 'true', env=self.env)

    def start(self):
        try:
            self.up('dock', docker=True)
            for image in (K.IMAGE, K.UBUNTU):
                if not K.sh(DOCKER, 'images', '-q', image, env=self.cli_env).strip():
                    K.sh(DOCKER, 'pull', '-q', image, env=self.cli_env)
            self.run()
        except Exception:
            self.off('dock', check=False)
            raise

    def stop(self, check=True):
        self.off('dock', check=check)

    def run(self, network='bridge'):
        K.exact(DOCKER, 'run', '--rm', '--network', network, K.IMAGE, 'true', env=self.cli_env)

    def container(self):
        return K.sh(DOCKER, 'run', '-d', '--rm', K.UBUNTU, 'sleep', '99999', env=self.cli_env).strip()

    def execute(self, c):
        K.exact(DOCKER, 'exec', c, 'true', env=self.cli_env)

    def end(self, c):
        K.sh(DOCKER, 'kill', c, env=self.cli_env)

    def api(self, *a):
        return json.loads(K.sh(sys.executable, HERE / 'api.py', a[0], self.socket, *a[1:]))

    def size(self):
        return K.sh(
            DOCKER, 'info', '--format',
            '{{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}, {{.ServerVersion}}',
            env=self.cli_env,
        ).strip()

    def pids(self, ws='dock'):
        return [p for p, (_, c) in K.processes().items() if re.search(rf'boxcrane-vm --serve start {ws}\b', c)]


def run_warm(bx, engines, runs, busy_limit):
    warm_data, warm_loads, sizes = {}, [], {}
    for b in range(2):
        order = engines if b == 0 else engines[::-1]
        for e in order:
            busy_before = K.gate(busy_limit)
            ok = False
            try:
                e.start()
                sizes[e.name] = e.size()
                add = lambda k, v: warm_data.setdefault(k, {}).setdefault(e.name, []).extend(v)
                for net in ('none', 'bridge'):
                    add(f'api_run_{net}', e.api('run', net, runs, 0))
                    add(f'cli_run_{net}', K.several(lambda net=net: e.run(net), runs))
                add('api_run_bridge_paused', e.api('run', 'bridge', runs, 0.25))
                add('cli_run_bridge_paused', K.several(e.run, 25, 0.25))
                c = e.container()
                add('api_exec', e.api('exec', c, runs, 0))
                add('cli_exec', K.several(lambda: e.execute(c), runs))
                e.end(c)
                if e.name == 'boxcrane':
                    ws_ok = False
                    try:
                        bx.up('work', docker=False)
                        add('workspace_exec', K.several(bx.true, runs))
                        ws_ok = True
                    finally:
                        bx.off('work', check=ws_ok)
                    add('own_vm', K.several(bx.vm, runs))
                    add('own_vm_paused', K.several(bx.vm, 20, 0.25))
                ok = True
            finally:
                if e is bx:
                    bx.stop(check=ok)
                else:
                    e.stop()
            busy_after = K.busy()
            warm_loads.append({'block': b, 'engine': e.name, 'busy_before': busy_before, 'busy_after': busy_after})
            print(f'warm block {b} {e.name}: busy {busy_before} -> {busy_after}', flush=True)
    return {'sizes': sizes, 'load': warm_loads, **{k: {en: K.summary(v) for en, v in d.items()} for k, d in warm_data.items()}}


def run_cold(bx, kvz, khv, rounds, busy_limit):
    cold_data, cold_loads = {}, []

    def bx_ws_cold():
        ok = False
        try:
            t = K.timed(lambda: bx.up('work', docker=False), bx.true)
            time.sleep(1.5)
            ok = True
            return t
        finally:
            bx.off('work', check=ok)

    def bx_dkr_cold():
        ok = False
        try:
            t = K.timed(lambda: bx.up('dock', docker=True), bx.run)
            time.sleep(1.5)
            ok = True
            return t
        finally:
            bx.off('dock', check=ok)

    def kiri_asleep(k):
        k.sleep()
        return K.timed(k.run)

    def kiri_nothing(k):
        k.stop()
        time.sleep(1)
        return K.timed(k.daemon, k.run)

    subjects = [
        ('boxcrane_vm', lambda: K.timed(bx.vm)),
        ('boxcrane_workspace', bx_ws_cold),
        ('boxcrane_docker', bx_dkr_cold),
        ('kiri-vz_asleep', lambda: kiri_asleep(kvz)),
        ('kiri-vz_no_daemon', lambda: kiri_nothing(kvz)),
        ('kiri-hvf_asleep', lambda: kiri_asleep(khv)),
        ('kiri-hvf_no_daemon', lambda: kiri_nothing(khv)),
    ]
    try:
        kvz.start()
        khv.start()
        for r in range(rounds):
            cold_loads.append(K.gate(busy_limit))
            for key, fn in (subjects if r % 2 == 0 else subjects[::-1]):
                for k in (kvz, khv):
                    k.sleep()
                cold_data.setdefault(key, []).append(fn())
            print(f'cold round {r + 1}/{rounds} done (busy {cold_loads[-1]})', flush=True)
    finally:
        kvz.stop()
        khv.stop()
    return {'load': cold_loads, **{k: K.summary(v) for k, v in cold_data.items()}}


def run_memory(bx, kvz, khv, busy_limit):
    mem = {'boxcrane_stopped': {'mb': 0.0, 'processes': []}}
    K.gate(busy_limit)
    ok = False
    try:
        bx.up('work', docker=False)
        time.sleep(60)
        mem['boxcrane_workspace_no_docker'] = K.footprint(bx.pids('work'))
        ok = True
    finally:
        bx.off('work', check=ok)

    K.gate(busy_limit)
    ok = False
    try:
        bx.up('dock', docker=True)
        c = bx.container()
        time.sleep(60)
        pids = bx.pids('dock')
        assert len(pids) == 1
        mem['boxcrane_docker_one_container'] = K.footprint(pids)
        vz_helpers = [p for p, (_, cmd) in K.processes().items() if 'com.apple.Virtualization.VirtualMachine' in cmd]
        mem['boxcrane_vz_helpers'] = len(vz_helpers)
        bx.end(c)
        ok = True
    finally:
        bx.off('dock', check=ok)

    for k in (kvz, khv):
        K.gate(busy_limit)
        try:
            k.start()
            k.sleep()
            time.sleep(10)
            mem[f'{k.name}_idle_no_container'] = K.footprint(k.pids())
            c = k.container()
            time.sleep(60)
            mem[f'{k.name}_one_container'] = K.footprint(k.pids())
            k.end(c)
        finally:
            k.stop()
    return mem


def run_build(engines, work, busy_limit):
    """Compare docker build speed across Boxcrane v0.10.0 default native engine and Kiri 0.3.4."""
    K.gate(busy_limit)
    ctx_base = Path(work) / 'build-ctx'
    if ctx_base.exists():
        shutil.rmtree(ctx_base)

    d1 = ctx_base / 'one_run'
    d1.mkdir(parents=True)
    (d1 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\nRUN echo hi > /hi\n')

    d2 = ctx_base / 'twenty_run'
    d2.mkdir(parents=True)
    (d2 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\n' + ''.join(f'RUN echo {i} > /f{i}\n' for i in range(20)))

    d3 = ctx_base / 'twenty_copy'
    d3.mkdir(parents=True)
    for i in range(20):
        (d3 / f'a{i}.txt').write_text(f'payload-{i}\n')
    (d3 / 'Dockerfile').write_text(f'FROM {K.IMAGE}\n' + ''.join(f'COPY a{i}.txt /a{i}.txt\n' for i in range(20)))

    out = {}
    for e in engines:
        ok = False
        try:
            e.start()
            e_res = {}
            for name, ctx, nocache in (
                ('one_run', d1, True),
                ('twenty_run', d2, True),
                ('twenty_copy', d3, True),
                ('all_cached', d2, False),
            ):
                tag = f'bench-{name}:latest'
                args = ['build', '-q', '-t', tag] + (['--no-cache'] if nocache else []) + [str(ctx)]
                K.exact(DOCKER, *args, env=e.cli_env)
                times = [K.timed(lambda: K.exact(DOCKER, *args, env=e.cli_env)) for _ in range(5)]
                e_res[name] = K.summary(times)
                print(f'build {e.name:10} {name:12} p50={e_res[name]["p50"]:7.1f} ms', flush=True)
            out[e.name] = e_res
            ok = True
        finally:
            if isinstance(e, ExactBoxcrane):
                e.stop(check=ok)
            else:
                e.stop()
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--kiri-app', required=True)
    p.add_argument('--boxcrane-out', required=True)
    p.add_argument('--work', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--sections', default='warm,cold,memory,build')
    p.add_argument('--runs', type=int, default=40)
    p.add_argument('--cold-rounds', type=int, default=15)
    p.add_argument('--busy', type=float, default=1.0)
    o = p.parse_args()
    o.cpus = 4
    o.memory = 4096

    work = Path(o.work)
    work.mkdir(parents=True, exist_ok=True)
    bx = ExactBoxcrane(o)
    kvz = ExactKiri(o, 'vz', idle=5)
    khv = ExactKiri(o, 'hvf', idle=5)
    engines = [bx, kvz, khv]

    bx.up('work', docker=False)
    bx.off('work')

    out_path = Path(o.out)
    res = json.loads(out_path.read_text()) if out_path.exists() else {}
    res.update({'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'exact_timer': True, 'docker_cli': K.sh(DOCKER, '--version').strip()})

    sections = [s.strip() for s in o.sections.split(',') if s.strip()]
    runners = {
        'warm': lambda: run_warm(bx, engines, o.runs, o.busy),
        'cold': lambda: run_cold(bx, kvz, khv, o.cold_rounds, o.busy),
        'memory': lambda: run_memory(bx, kvz, khv, o.busy),
        'build': lambda: run_build(engines, work, o.busy),
    }
    for sec in sections:
        if sec not in runners:
            raise SystemExit(f'unknown section: {sec}')
        res[sec] = runners[sec]()
        out_path.write_text(json.dumps(res, indent=2) + '\n')
    print('=== KIRI VS BOXCRANE v0.10.0 COMPLETE ===', flush=True)


if __name__ == '__main__':
    main()
