#!/usr/bin/env python3
"""boxcrane sandbox against kbx (Kiri 0.4.0), with the same images, 2 vCPUs and 2 GiB.

    bench.py --kiri /path/to/Kiri.app/Contents/MacOS/kiri [--boxcrane engine/out/boxcrane] [--out results.json]

Both run in a HOME of their own, one after the other. Only processes that this run started are touched.
"""
import argparse
import ctypes
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'v0.10.0'))
sys.dont_write_bytecode = True
import harness as K

IMAGES = ['alpine:3.21', 'ubuntu:24.04']
NODE = 'node:22-slim'
UBUNTU = 'ubuntu:24.04'
SIZE = (2, 2048)


def stats(v):
    s = sorted(v)
    return {'n': len(s), 'p50': round(statistics.median(s), 2), 'p95': round(s[max(0, -(-len(s) * 95 // 100) - 1)], 2),
            'min': round(s[0], 2), 'max': round(s[-1], 2), 'runs': [round(x, 2) for x in v]}


class Tool:
    def __init__(self, prog, home):
        self.prog, self.home = str(prog), home
        self.env = {'HOME': str(home), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'USER': os.environ.get('USER', 'me'), 'TMPDIR': os.environ.get('TMPDIR', '/tmp')}
        self.count = 0

    def name(self):
        self.count += 1
        return f'bm{self.count}'

    def time(self, *a):
        return K.timed(lambda: K.exact(self.prog, *a, env=self.env))

    def out(self, *a, check=True, timeout=600):
        return K.sh(self.prog, *a, env=self.env, check=check, timeout=timeout)

    def pids(self):
        """Processes that carry this run's HOME in their environment."""
        rows = K.sh('/bin/ps', '-Eaxww', '-o', 'pid=,command=', check=False).splitlines()
        return [int(r.split()[0]) for r in rows if f'HOME={self.home}' in r.split() and self.mark in r]


class Boxcrane(Tool):
    label, mark = 'boxcrane', '--serve'

    def create(self, name, image, size=SIZE, net=False, mount=None):
        a = ['sandbox', 'create', '--name', name, '--cpus', size[0], '--memory', f'{size[1]}M']
        if image:
            a += ['--image', image]
        if net:
            a += ['--net']
        if mount:
            a += ['--mount', f'{mount}:/app']
        return a

    def exec(self, name, *cmd):
        return ['sandbox', 'exec', name, '--timeout', '10m', '--', *cmd]

    def rm(self, name):
        return ['sandbox', 'rm', name]

    def fork(self, src, dst, size):
        """No fork command: a snapshot, and a sandbox from it."""
        return self.time('sandbox', 'snapshot', src, f'{dst}s') + self.time(*self.create(dst, f'{dst}s', size))

    def drop_fork(self, dst, check=True):
        self.out(*self.rm(dst), check=check)
        self.out('machine', 'rm', f'{dst}s', '--yes', check=check)

    def close(self):
        self.out('sandbox', 'rm', '--all', check=False)


class Kbx(Tool):
    label, mark = 'kbx', 'kiri'

    def __init__(self, prog, home):
        super().__init__(prog, home)
        self.env['KIRI_NO_FINDER'] = '1'
        self.out('box', 'pool', '--size', '0')

    def create(self, name, image, size=SIZE, net=False, mount=None):
        a = ['box', 'create', '--name', name, '--cpus', size[0], '--memory', size[1], '--image', image]
        if net:
            a += ['--allow-host', 'registry.npmjs.org']
        if mount:
            a += ['--copy', f'{mount}:/app']
        return a

    def exec(self, name, *cmd):
        return ['box', 'exec', '--timeout', '10m', name, *cmd]

    def rm(self, name):
        return ['box', 'rm', name]

    def fork(self, src, dst, size):
        return self.time('box', 'fork', src, dst)

    def drop_fork(self, dst, check=True):
        self.out(*self.rm(dst), check=check)

    def close(self):
        left = self.out('box', 'ls', '-q', check=False).split()
        if left:
            self.out('box', 'rm', *left, check=False)
        self.out('box', 'reap', check=False)


def lifecycle(t, image, pause, n):
    create, first, total, rm, ex = [], [], [], [], []
    for i in range(3 + n):
        name = t.name()
        time.sleep(pause)
        c = t.time(*t.create(name, image))
        e = t.time(*t.exec(name, 'true'))
        time.sleep(pause)
        r = t.time(*t.rm(name))
        if i >= 3:
            create.append(c), first.append(e), total.append(c + e), rm.append(r)
    name = t.name()
    t.out(*t.create(name, image))
    for i in range(5 + n * 2):
        time.sleep(pause)
        e = t.time(*t.exec(name, 'true'))
        if i >= 5:
            ex.append(e)
    t.out(*t.rm(name))
    return {'create_exec': stats(total), 'create': stats(create), 'first_exec': stats(first), 'exec': stats(ex), 'rm': stats(rm)}


def idle(t, image, seconds):
    name = t.name()
    t.out(*t.create(name, image))
    t.out(*t.exec(name, 'true'))
    time.sleep(seconds)
    pids = t.pids()
    if not pids:
        raise RuntimeError(f'no process of {t.label} found')
    got = K.footprint(pids)
    t.out(*t.rm(name))
    return got


def fork(t, mib, size, n):
    src = t.name()
    t.out(*t.create(src, UBUNTU, size))
    try:
        t.out(*t.exec(src, 'sh', '-c', f'mkdir /data && dd if=/dev/urandom of=/data/f bs=1M count={mib} 2>/dev/null'))
        want = t.out(*t.exec(src, 'sh', '-c', 'tail -c 1048576 /data/f | md5sum'))
        runs, total = [], []
        for i in range(1 + n):
            dst = t.name()
            try:
                f = t.fork(src, dst, size)
                e = t.time(*t.exec(dst, 'true'))
                if t.out(*t.exec(dst, 'sh', '-c', 'tail -c 1048576 /data/f | md5sum')) != want:
                    raise RuntimeError('the fork lacks data')
            except BaseException:
                t.drop_fork(dst, check=False)
                raise
            t.drop_fork(dst)
            if i:
                runs.append(f), total.append(f + e)
        return {'data_mib': mib, 'memory_mib': size[1], 'fork': stats(runs), 'fork_exec': stats(total)}
    except RuntimeError as e:
        return {'data_mib': mib, 'memory_mib': size[1], 'error': str(e)}
    finally:
        t.out(*t.rm(src), check=False)


def npm(t, n):
    runs = []
    for i in range(1 + n):
        name = t.name()
        t.out(*t.create(name, NODE, net=True, mount=HERE / 'npm'))
        try:
            took = t.time(*t.exec(name, 'sh', '-c', 'cd /app && npm ci --no-audit --no-fund'))
        except RuntimeError as e:
            return {'error': str(e)}
        finally:
            t.out(*t.rm(name), check=False)
        if i:
            runs.append(took)
    return stats(runs)


def use_registry(prefix):
    """Takes the same images from another registry, such as mirror.gcr.io/library/."""
    global IMAGES, NODE, UBUNTU
    IMAGES, NODE, UBUNTU = [prefix + i for i in IMAGES], prefix + NODE, prefix + UBUNTU


def at_once(calls):
    """Starts all calls together. Answers the time of each, the time until the last ended, and the failures."""
    gate, took, errors = threading.Barrier(len(calls) + 1), [], []

    def one(c):
        gate.wait()
        try:
            took.append(c())
        except RuntimeError as e:
            errors.append(str(e))
    threads = [threading.Thread(target=one, args=(c,)) for c in calls]
    for th in threads:
        th.start()
    began = time.perf_counter()
    gate.wait()
    for th in threads:
        th.join()
    return took, round((time.perf_counter() - began) * 1000, 1), errors


def resident(pids):
    """phys_footprint of all, in MB. ri_phys_footprint is the tenth word of rusage_info_v0."""
    lib, total = ctypes.CDLL('/usr/lib/libproc.dylib'), 0
    for pid in pids:
        info = (ctypes.c_uint64 * 12)()
        if lib.proc_pid_rusage(pid, 0, info) == 0:
            total += info[9]
    return round(total / 2**20, 1)


def scale(t, counts):
    image = IMAGES[0]
    out = []
    name = t.name()
    t.out(*t.create(name, image))
    t.out(*t.rm(name))
    for n in counts:
        row = {'sandboxes': n}
        times = {'create': [], 'exec': [], 'rm': []}
        walls = {'create': [], 'exec': [], 'rm': []}
        errors = []
        for _ in range(max(1, min(5, 32 // n))):
            names = [t.name() for _ in range(n)]
            for step, make in (('create', lambda x: t.create(x, image)), ('exec', lambda x: t.exec(x, 'true')), ('rm', lambda x: t.rm(x))):
                if step == 'rm' and 'memory_mb' not in row:
                    time.sleep(5)
                    row['memory_mb'] = resident(t.pids())
                took, wall, bad = at_once([lambda x=x: t.time(*make(x)) for x in names])
                times[step] += took
                walls[step].append(wall)
                errors += bad
        for step in times:
            row[step] = {**(stats(times[step]) if times[step] else {}), 'wall': walls[step]}
        row['failures'] = len(errors)
        if errors:
            row['error'] = errors[0]
        out.append(row)
        print(t.label, 'scale', n, {s: (row[s].get('p50'), statistics.median(walls[s])) for s in times}, row['memory_mb'], 'MB', len(errors), 'failed', flush=True)
        if errors:
            break
    return out


def control(n, paused):
    """What starting any program costs on this Mac right now."""
    out = {}
    for pause, k in ((0, n), (1, paused)):
        v = []
        for i in range(2 + k):
            time.sleep(pause)
            took = K.timed(lambda: K.exact('/usr/bin/true'))
            if i >= 2:
                v.append(took)
        out[f'pause_{pause}s'] = stats(v)
    print('control /usr/bin/true', {k: v['p50'] for k, v in out.items()}, flush=True)
    return out


def suite(t, o):
    if o.only == 'scale':
        return {'scale': scale(t, o.scale)}
    res = {'busy_cpus_before': K.busy(), 'control_true': control(o.n, o.paused), 'images': {}}
    images = IMAGES + ([None] if isinstance(t, Boxcrane) else [])
    for image in images:
        key = image or 'default'
        name = t.name()
        began = time.perf_counter()
        t.out(*t.create(name, image))
        r = res['images'][key] = {'first_create_ms': round((time.perf_counter() - began) * 1000)}
        t.out(*t.rm(name))
        for pause, n in ((0, o.n), (1, o.paused)):
            r[f'pause_{pause}s'] = lifecycle(t, image, pause, n)
            print(t.label, key, pause, {k: v['p50'] for k, v in r[f'pause_{pause}s'].items()}, flush=True)
        r['idle'] = idle(t, image, o.idle)
        print(t.label, key, 'idle', r['idle'], flush=True)
    res['fork'] = [fork(t, 900, SIZE, o.forks), fork(t, 1024, (2, 4096), o.forks)]
    print(t.label, 'fork', [(f.get('fork_exec') or f).get('p50', f.get('error')) for f in res['fork']], flush=True)
    res['npm_ci'] = npm(t, o.npm)
    print(t.label, 'npm ci', res['npm_ci'].get('p50', res['npm_ci']), flush=True)
    if o.scale:
        res['scale'] = scale(t, o.scale)
    res['busy_cpus_after'] = K.busy()
    return res


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--kiri')
    p.add_argument('--boxcrane', default=str(HERE.parent.parent / 'engine/out/boxcrane'))
    p.add_argument('--out', default=str(HERE / 'results.json'))
    p.add_argument('--n', type=int, default=30)
    p.add_argument('--paused', type=int, default=10)
    p.add_argument('--idle', type=int, default=30)
    p.add_argument('--forks', type=int, default=5)
    p.add_argument('--npm', type=int, default=5)
    p.add_argument('--scale', type=lambda s: [int(x) for x in s.split(',') if x], default=[1, 4, 8, 16, 32, 64])
    p.add_argument('--only', choices=['scale'])
    p.add_argument('--registry', default='', help='prefix for image names, such as mirror.gcr.io/library/')
    o = p.parse_args()
    use_registry(o.registry)
    data = {'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': K.sh('sysctl', '-n', 'machdep.cpu.brand_string').strip(),
            'macos': K.sh('sw_vers', '-productVersion').strip(), 'kiri': K.sh(o.kiri, '--version').strip() if o.kiri else None, 'cpus': SIZE[0], 'memory_mib': SIZE[1]}
    for kind, prog in ((Boxcrane, o.boxcrane), (Kbx, o.kiri)):
        if not prog:
            continue
        home = Path(tempfile.mkdtemp(prefix='sb', dir='/tmp'))
        t = kind(prog, home)
        try:
            data[t.label] = suite(t, o)
        finally:
            t.close()
            time.sleep(1)
            shutil.rmtree(home, ignore_errors=True)
        Path(o.out).write_text(json.dumps(data, indent=1) + '\n')
        time.sleep(3)


if __name__ == '__main__':
    main()
