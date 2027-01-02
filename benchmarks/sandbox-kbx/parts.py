#!/usr/bin/env python3
"""The parts of create, exec, rm, fork and memory of a boxcrane sandbox, for one or more builds in turns.

    parts.py --build before=/path/to/out --build after=engine/out [--hvboot hvboot] [--out parts.json]

hvboot is engine/hv/boot.blood: (cd engine/hv && blood build hv.boot.main --release -o hvboot), signed like boxcrane-vm.
"""
import argparse
import ctypes
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
import bench as B

K = B.K
ARGS = 'maxcpus=1 swiotlb=noforce page_reporting.page_reporting_order=2'
GUEST = r'''
import json, os, statistics, time
def t(f, n=200):
    v = []
    for _ in range(n):
        a = time.perf_counter(); f(); v.append((time.perf_counter() - a) * 1e6)
    return round(statistics.median(v), 1)
def spawn(a): os.waitpid(os.posix_spawn(a[0], a, {}), 0)
def fork():
    p = os.fork()
    if p == 0: os._exit(0)
    os.waitpid(p, 0)
print(json.dumps({'spawn_true_us': t(lambda: spawn(['/bin/true'])), 'sh_exec_true_us': t(lambda: spawn(['/bin/sh', '-c', 'exec /bin/true'])), 'fork_us': t(fork)}))
'''


def frame(kind, data=b''):
    return kind + struct.pack('<I', len(data)) + data


def exactly(s, n):
    b = b''
    while len(b) < n:
        x = s.recv(n - len(b))
        if not x:
            raise RuntimeError('connection lost')
        b += x
    return b


class Build(B.Boxcrane):
    def __init__(self, label, folder, home):
        super().__init__(Path(folder).resolve() / 'boxcrane', home)
        self.label, self.folder, self.vm = label, Path(folder).resolve(), str(Path(folder).resolve() / 'boxcrane-vm')
        self.store = home / 'Library/Application Support/boxcrane'

    def dir(self, name):
        return self.store / 'machines' / name

    def door(self, name):
        s = socket.socket(socket.AF_UNIX)
        if (self.dir(name) / 'exec.sock').exists():
            s.connect(str(self.dir(name) / 'exec.sock'))
        else:
            s.connect(str(self.dir(name) / 'forward.sock'))
            s.send(bytes(4))
            assert exactly(s, 1) == b'H'
        return s

    def raw(self, name, line):
        with self.door(name) as s:
            s.sendall(frame(b'R', line) + frame(b'I'))
            while True:
                h = exactly(s, 5)
                exactly(s, struct.unpack('<I', h[1:])[0])
                if h[:1] == b'Q':
                    return

    def stop(self, name):
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(self.dir(name) / 'forward.sock'))
            s.send(bytes([0, 0, 1, 0]))
            while s.recv(16):
                pass

    def serve(self, name):
        d = self.dir(name)
        d.mkdir(parents=True, exist_ok=True)
        r, w = os.pipe()
        acts = [(os.POSIX_SPAWN_OPEN, 0, '/dev/null', os.O_RDONLY, 0), (os.POSIX_SPAWN_DUP2, w, 1), (os.POSIX_SPAWN_OPEN, 2, '/dev/null', os.O_WRONLY, 0)]
        began = time.perf_counter()
        pid = os.posix_spawn(self.vm, [self.vm, '--serve', 'start', name, '--sandbox', '--cpus', '2', '--memory', '2048', '--image', B.IMAGES[0]], self.env, file_actions=acts)
        os.close(w)
        assert os.read(r, 16) == b'ready\n'
        took = (time.perf_counter() - began) * 1000
        os.close(r)
        return pid, took

    def end(self, name, pid):
        took = K.timed(lambda: self.stop(name))
        os.waitpid(pid, 0)
        unlink = K.timed(lambda: os.unlink(self.dir(name) / 'root.img'))
        for f in self.dir(name).iterdir():
            f.unlink()
        return took, unlink


def cpu_ms(pid):
    info = (ctypes.c_uint64 * 12)()
    ctypes.CDLL('/usr/lib/libproc.dylib').proc_pid_rusage(pid, 0, info)
    return round((info[2] + info[3]) / 24e3, 1)


def boot(hvboot, b, disk, n, pause=0):
    rows = {}
    for i in range(3 + n):
        time.sleep(pause)
        out = K.sh(hvboot, '-k', b.folder / 'kernel', '-i', b.folder / 'ramdisk', '-d', disk, '-c', 2, '-m', 2048, '-a', ARGS)
        m = {k: int(v) / 1000 for k, v in (l.split() for l in out.splitlines() if len(l.split()) == 2)}
        if i >= 3:
            for k, v in (('vm_setup', m['kernel_entry'] - m['main']), ('kernel_boot', m['BORN'] - m['kernel_entry']), ('mount', m['disk_mounted'] - m['BORN'])):
                rows.setdefault(k, []).append(v)
    return {k: B.stats(v) for k, v in rows.items()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--build', action='append', required=True)
    p.add_argument('--hvboot')
    p.add_argument('--n', type=int, default=30)
    p.add_argument('--out', default=str(B.HERE / 'parts.json'))
    p.add_argument('--registry', default='')
    o = p.parse_args()
    B.use_registry(o.registry)
    IMAGE = B.IMAGES[0]
    home = Path(tempfile.mkdtemp(prefix='sp', dir='/tmp'))
    builds = [Build(*x.split('=', 1), home) for x in o.build]
    data = {b.label: {} for b in builds}
    acc = {b.label: {} for b in builds}

    def add(b, k, v, keep=True):
        if keep:
            acc[b.label].setdefault(k, []).append(v)

    try:
        for b in builds:
            for image in (IMAGE, B.UBUNTU):
                shutil.rmtree(b.store / 'images', ignore_errors=True)
                time.sleep(3)
                data[b.label][f'cold_image_{image}'] = round(b.time(*b.create('cold', image)))
                b.out(*b.rm('cold'))
            shutil.rmtree(b.store / 'images', ignore_errors=True)
        for image in (IMAGE, B.UBUNTU):
            builds[-1].out(*builds[-1].create('prep', image))
            builds[-1].out(*builds[-1].rm('prep'))
        if o.hvboot:
            disk = home / 'd.img'
            subprocess.run(['cp', '-c', str(next((builds[0].store / 'images').glob('*/root.img'))), str(disk)], check=True)
            data['hvboot'] = {'pause_0s': boot(o.hvboot, builds[-1], disk, o.n), 'pause_1s': boot(o.hvboot, builds[-1], disk, 8, 1)}
            disk.unlink()

        for b in builds:
            b.out(*b.create(b.label, IMAGE))
            b.out(*b.create(b.label + 'g', None))
            data[b.label]['guest'] = json.loads(b.out(*b.exec(b.label + 'g', 'python3', '-c', GUEST)))
            b.out(*b.rm(b.label + 'g'))
        for i in range(5 + o.n * 3):
            for b in builds:
                k = i >= 5
                add(b, 'cli_version', b.time('--version'), k)
                add(b, 'cli_exec', b.time(*b.exec(b.label, 'true')), k)
                add(b, 'socket_exec_true', K.timed(lambda: b.raw(b.label, b"exec '/bin/true'")), k)
                add(b, 'socket_exec_builtin', K.timed(lambda: b.raw(b.label, b'exit 0')), k)
        for b in builds:
            b.out(*b.rm(b.label))

        for i in range(3 + o.n):
            for b in builds:
                k = i >= 3
                pid, took = b.serve('srv')
                add(b, 'server_start', took, k)
                stop, unlink = b.end('srv', pid)
                add(b, 'server_stop', stop, k)
                add(b, 'unlink_disk', unlink, k)
                add(b, 'cli_create', b.time(*b.create('cli', IMAGE)), k)
                add(b, 'cli_rm', b.time(*b.rm('cli')), k)

        for b in builds:
            b.out(*b.create(b.label, B.UBUNTU))
            b.out(*b.exec(b.label, 'sh', '-c', 'mkdir /data && dd if=/dev/urandom of=/data/f bs=1M count=900 2>/dev/null'))
        for i in range(1 + 10):
            for b in builds:
                k = i > 0
                add(b, 'snapshot', b.time('sandbox', 'snapshot', b.label, 'snap'), k)
                add(b, 'create_from_snapshot', b.time(*b.create('child', 'snap')), k)
                add(b, 'first_exec_from_snapshot', b.time(*b.exec('child', 'true')), k)
                b.out(*b.rm('child'))
                b.out('machine', 'rm', 'snap', '--yes')
        for b in builds:
            b.out(*b.rm(b.label))

        for i in range(3):
            for b in builds:
                pid, _ = b.serve('idle')
                time.sleep(12)
                add(b, 'idle_mb', B.resident([pid]))
                add(b, 'cpu_ms_first_12s', cpu_ms(pid))
                stop, _ = b.end('idle', pid)
                add(b, 'server_stop_after_12s', stop)
        for b in builds:
            data[b.label].update({k: B.stats(v) for k, v in acc[b.label].items()})
            print(b.label, {k: (v['p50'] if isinstance(v, dict) and 'p50' in v else v) for k, v in data[b.label].items()}, flush=True)
        if 'hvboot' in data:
            print({p: {k: v['p50'] for k, v in r.items()} for p, r in data['hvboot'].items()})
        Path(o.out).write_text(json.dumps(data, indent=1) + '\n')
    finally:
        builds[0].close()
        time.sleep(1)
        shutil.rmtree(home, ignore_errors=True)


if __name__ == '__main__':
    main()
