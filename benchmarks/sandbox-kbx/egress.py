#!/usr/bin/env python3
"""Egress through the proxy on the Mac, and `bx codex`.

    egress.py [--kiri /path/to/Kiri.app/Contents/MacOS/kiri] [--only net,local,copy,scale] [--out egress.json]

net    `npm ci` and a download from the internet, boxcrane against kbx.
local  latency and throughput between a sandbox and a server on this Mac.
copy   repository in and patch out, against `bx import` and `bx diff` in a workspace.
scale  many `bx codex` at once.
"""
import argparse
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / 'engine'))
sys.dont_write_bytecode = True
import bench as B
from bench import K, stats
from mock_model import Mock

KEY, SHOWN = 'sk-benchmark-not-a-real-key-0000', 'sk-ant-api03-boxcrane-placeholder-0000'
FILE = 'https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.358.tgz'
BYTES = 50_000_000
GIT = {'GIT_AUTHOR_NAME': 'b', 'GIT_AUTHOR_EMAIL': 'b@b', 'GIT_COMMITTER_NAME': 'b', 'GIT_COMMITTER_EMAIL': 'b@b'}

# Runs in the guest with Node, which the image has. Answers the seconds that the download took.
DOWNLOAD = r"""
const https=require('https'),http=require('http'),tls=require('tls');
const [url,n]=process.argv.slice(1),u=new URL(url),p=process.env.HTTPS_PROXY,t=process.hrtime.bigint();
const fail=e=>{console.error(e);process.exit(1)};
const get=o=>https.get({host:u.host,path:u.pathname,headers:{range:'bytes=0-'+(n-1)},...o},res=>{
  let got=0;res.on('data',d=>got+=d.length);
  res.on('end',()=>{if(got!=n)fail('got '+got);console.log(Number(process.hrtime.bigint()-t)/1e9);process.exit(0)})}).on('error',fail);
if(!p)get({});else{const q=new URL(p);
  http.request({host:q.hostname,port:q.port,method:'CONNECT',path:u.host+':443'}).on('error',fail)
  .on('connect',(res,s)=>{if(res.statusCode!=200)fail(res.statusCode);get({createConnection:()=>tls.connect({socket:s,servername:u.host})})}).end()}
"""

# Runs in the guest with Python. Times in microseconds.
PROBE = r"""
import socket, sys, time, json, statistics
port, shown, n, size = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
def req(path): return f'GET {path} HTTP/1.1\r\nHost: x\r\nx-api-key: {shown}\r\n\r\n'.encode()
small = req('/v1/models')
def conn(p=port):
    s = socket.create_connection(('127.0.0.1', p)); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1); return s
def answer(s):
    b = b''
    while not b.endswith(b'\r\n\r\nok'):
        d = s.recv(4096)
        if not d: raise SystemExit('closed')
        b += d
now = time.perf_counter
new, kept, refused, rate = [], [], [], []
for i in range(n + 20):
    t = now(); s = conn(); s.sendall(small); answer(s); d = now() - t; s.close()
    if i >= 20: new.append(d * 1e6)
    if port == 3129:
        t = now(); s = conn(3128); s.sendall(b'CONNECT no.example:443 HTTP/1.1\r\n\r\n'); s.recv(4096); d = now() - t; s.close()
        if i >= 20: refused.append(d * 1e6)
s = conn()
for i in range(n * 3 + 20):
    t = now(); s.sendall(small); answer(s)
    if i >= 20: kept.append((now() - t) * 1e6)
s.close()
buf = bytearray(1 << 20)
for i in range(5):
    s = conn(); t = now(); s.sendall(req(f'/v1/models/bytes-{size}')); got = 0
    while got < size:
        k = s.recv_into(buf)
        if not k: raise SystemExit('cut off')
        got += k
    rate.append(size / (now() - t) / 1e9); s.close()
print(json.dumps({'new': new, 'kept': kept, 'refused': refused, 'rate': rate}))
"""


def server():
    """A small HTTP server that is faster than what is measured."""
    ls = socket.socket()
    ls.bind(('127.0.0.1', 0))
    ls.listen(256)
    block = memoryview(b'x' * (1 << 20))

    def one(c):
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        buf = b''
        try:
            while True:
                while b'\r\n\r\n' not in buf:
                    d = c.recv(65536)
                    if not d:
                        return
                    buf += d
                head, buf = buf.split(b'\r\n\r\n', 1)
                path = head.split(b' ')[1]
                if b'bytes-' in path:
                    n = int(path.rsplit(b'-', 1)[1])
                    c.sendall(b'HTTP/1.1 200 OK\r\ncontent-length: %d\r\n\r\n' % n)
                    while n:
                        k = min(n, len(block))
                        c.sendall(block[:k])
                        n -= k
                else:
                    c.sendall(b'HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok')
        except OSError:
            pass
        finally:
            c.close()

    def loop():
        while True:
            threading.Thread(target=one, args=(ls.accept()[0],), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return ls.getsockname()[1]


class Proxied(B.Boxcrane):
    def create(self, name, image, size=B.SIZE, net=False, mount=None):
        a = super().create(name, image, size, False, mount)
        return a + (['--allow-host', 'registry.npmjs.org'] if net else [])


def download(t, n):
    name = t.name()
    t.out(*t.create(name, B.NODE, net=True))
    try:
        return stats([BYTES / float(t.out(*t.exec(name, 'node', '-e', DOWNLOAD, FILE, BYTES))) / 1e6 for _ in range(n)])
    finally:
        t.out(*t.rm(name), check=False)


def direct_download(n):
    v = []
    for _ in range(n):
        took, got = K.sh('/usr/bin/curl', '-fsS', '--noproxy', '*', '-o', '/dev/null', '-r', f'0-{BYTES - 1}', '-w', '%{time_total} %{size_download}', FILE).split()
        if int(got) != BYTES:
            raise RuntimeError(f'got {got} bytes')
        v.append(BYTES / float(took) / 1e6)
    return stats(v)


def net(o):
    out = {'direct_MBps': direct_download(o.n)}
    print('direct MB/s', out['direct_MBps']['p50'], flush=True)
    tools = []
    for kind, prog in ((Proxied, o.boxcrane), (B.Kbx, o.kiri)):
        if prog:
            tools.append(kind(prog, Path(tempfile.mkdtemp(prefix='eb', dir='/tmp'))))
    try:
        # In turns, so that both see the same internet.
        runs = {t.label: {'npm_ci': [], 'MBps': []} for t in tools}
        for t in tools:
            name = t.name()
            t.out(*t.create(name, B.NODE, net=True))
            t.out(*t.rm(name))
        for _ in range(o.n):
            for t in tools:
                name = t.name()
                t.out(*t.create(name, B.NODE, net=True, mount=HERE / 'npm'))
                try:
                    runs[t.label]['npm_ci'].append(t.time(*t.exec(name, 'sh', '-c', 'cd /app && npm ci --no-audit --no-fund')))
                finally:
                    t.out(*t.rm(name), check=False)
                runs[t.label]['MBps'] += download(t, 1)['runs']
        for label, r in runs.items():
            out[label] = {k: stats(v) for k, v in r.items()}
            print(label, {k: v['p50'] for k, v in out[label].items()}, flush=True)
    finally:
        for t in tools:
            t.close()
            time.sleep(1)
            shutil.rmtree(t.home, ignore_errors=True)
    return out


def summary(raw):
    """Without the single runs, of which there are thousands."""
    return {k: {f: x for f, x in stats(v).items() if f != 'runs'} for k, v in raw.items() if v}


def end(p):
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()


def local(o, home):
    port = server()
    vm = Path(o.boxcrane).with_name('boxcrane-vm')
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin'}
    d = home / 'Library/Application Support/boxcrane/machines/probe'
    d.mkdir(parents=True)
    cfg = {'allow': ['example.com'], 'api': 'anthropic', 'key': KEY, 'shown': SHOWN, 'url': f'http://127.0.0.1:{port}'}
    began = time.perf_counter()
    p = subprocess.Popen([vm, '--egress', 'start', 'probe', '--sandbox', '--cpus', '2', '--memory', '2048'], env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    args = [SHOWN, '300', str(1 << 30)]
    try:
        p.stdin.write(json.dumps({'egress': cfg}).encode() + b'\n')
        p.stdin.close()
        if not select.select([p.stdout], [], [], 60)[0] or p.stdout.readline() != b'ready\n':
            raise RuntimeError('the sandbox did not start')
        up = (time.perf_counter() - began) * 1000
        inside = summary(json.loads(K.sh(vm, '--machine', 'exec', 'probe', '--', 'python3', '-c', PROBE, '3129', *args, env=env)))
    finally:
        try:
            K.sh(vm, '--machine', 'stop', 'probe', env=env, check=False)
        finally:
            end(p)
    direct = summary(json.loads(K.sh(sys.executable, '-c', PROBE, str(port), *args)))
    print('local', {k: v['p50'] for k, v in inside.items()}, 'direct', {k: v['p50'] for k, v in direct.items()}, flush=True)
    return {'start_ms': round(up, 1), 'sandbox': inside, 'direct': direct}


def repo(path, files, size):
    path.mkdir()
    env = {**os.environ, **GIT}
    line = 'the quick brown fox jumps over the lazy dog 0123456789\n'
    for i in range(files):
        d = path / f'd{i // 100}'
        d.mkdir(exist_ok=True)
        head = f'file {i}\n'
        (d / f'f{i}.txt').write_text(head + (line * (size // len(line) + 1))[:size - len(head)])
    for a in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'init']):
        K.sh('git', '-C', path, *a, env=env)


def agent(o, home, where, mock, *more):
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'OPENAI_API_KEY': KEY, 'BOXCRANE_OPENAI_URL': mock.url, 'BOXCRANE_AGENT_TIMES': '1'}
    began = time.perf_counter()
    try:
        p = subprocess.run([o.boxcrane, 'machine', 'codex', '--prompt', 'go', *more], cwd=where, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise RuntimeError(str(e)) from e
    took = (time.perf_counter() - began) * 1000
    m = re.search(r'copy_us=(\d+) agent_us=(\d+) patch_us=(\d+)', p.stderr)
    if p.returncode or not m:
        raise RuntimeError(p.stderr[-2000:])
    return {'total': took, 'copy': int(m[1]) / 1000, 'agent': int(m[2]) / 1000, 'patch': int(m[3]) / 1000}


def copy(o, home):
    out = {}
    # The pause stands for the time an agent works.
    mock = Mock(KEY, 'sleep 1.5; echo changed >> d0/f0.txt; echo new > new.txt')
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin'}
    for files, size in ((400, 20000), (10000, 4000)):
        where = home / f'r{files}'
        repo(where, files, size)
        runs = [agent(o, home, where, mock) for _ in range(o.n)]
        row = {'files': files, 'MB': files * size / 1e6, 'copy': stats([r['copy'] for r in runs]), 'patch': stats([r['patch'] for r in runs])}
        row['git_archive'] = stats([K.timed(lambda: K.exact('/usr/bin/git', '-C', where, 'archive', 'HEAD')) for _ in range(o.n)])
        before_in, before_out = [], []
        for i in range(min(o.n, 3)):
            name = f'w{files}x{i}'
            bx = lambda *a: K.exact(o.boxcrane, 'machine', *a, env=env)
            bx('start', name, '--cpus', '4', '--memory', '4096')
            try:
                before_in.append(K.timed(lambda: bx('import', name, where)))
                bx('run', name, '--', 'sh', '-c', 'sleep 1.5; echo changed >> d0/f0.txt; echo new > new.txt')
                before_out.append(K.timed(lambda: bx('diff', name)))
            finally:
                bx('stop', name)
                bx('rm', name, '--yes')
        row['import_before'], row['diff_before'] = stats(before_in), stats(before_out)
        print('copy', files, {k: v['p50'] for k, v in row.items() if isinstance(v, dict)}, flush=True)
        out[str(files)] = row
    mock.close()
    return out


def scale(o, home):
    mock = Mock(KEY, 'hostname > who.txt')
    where = home / 'r'
    repo(where, 100, 4000)
    agent(o, home, where, mock)
    out = []
    for n in (1, 2, 4, 8, 16):
        took, walls, errors = [], [], []
        for _ in range(o.n):
            t, wall, e = B.at_once([lambda: agent(o, home, where, mock, '--cpus', '2', '--memory', '2048')['total'] for _ in range(n)])
            took += t
            walls.append(wall)
            errors += e
        row = {'agents': n, 'wall': stats(walls), 'each': stats(took) if took else {}, 'failures': len(errors)}
        if errors:
            row['error'] = errors[0]
        print('scale', n, row['wall']['p50'], row['each'].get('p50'), len(errors), flush=True)
        out.append(row)
    mock.close()
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--kiri')
    p.add_argument('--boxcrane', default=str(HERE.parent.parent / 'engine/out/boxcrane'))
    p.add_argument('--out', default=str(HERE / 'egress.json'))
    p.add_argument('--n', type=int, default=5)
    p.add_argument('--only', default='net,local,copy,scale')
    p.add_argument('--registry', default='')
    o = p.parse_args()
    o.boxcrane = str(Path(o.boxcrane).resolve())
    B.use_registry(o.registry)
    data = json.loads(Path(o.out).read_text()) if Path(o.out).exists() else {}
    data.update({'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': K.sh('sysctl', '-n', 'machdep.cpu.brand_string').strip()})
    for part in o.only.split(','):
        home = Path(tempfile.mkdtemp(prefix='eb', dir='/tmp'))
        try:
            data[part] = net(o) if part == 'net' else {'local': local, 'copy': copy, 'scale': scale}[part](o, home)
        finally:
            shutil.rmtree(home, ignore_errors=True)
        Path(o.out).write_text(json.dumps(data, indent=1) + '\n')


if __name__ == '__main__':
    main()
