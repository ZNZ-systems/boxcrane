#!/usr/bin/env python3
"""How fast is one stream through a forwarded port? Boxcrane (HVF zero-share default or VZ), Docker, or any HOST:PORT. See README.md."""
import argparse, atexit, collections, hashlib, json, os, platform, re, select, shutil, signal, socket, statistics, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAC = sys.platform == 'darwin'
ARCH = {'x86_64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine(), platform.machine())
STREAM = str(HERE / 'bin' / ('stream-darwin' if MAC else f'stream-linux-{ARCH}'))
GUEST = str(HERE / 'bin' / 'stream-linux-arm64')  # Boxcrane runs on Apple silicon only
IMAGE = 'port-forward-bench'
MIB128 = 128 << 20
left = []  # what must be ended when this script ends, newest last


def sh(*a, check=True, **k):
    p = subprocess.run([str(x) for x in a], capture_output=True, text=True, **k)
    if check and p.returncode: sys.exit(f'{" ".join(str(x) for x in a)[:200]}\nfailed with {p.returncode}: {(p.stderr or p.stdout).strip()[-600:]}')
    return p.stdout.strip()


def spawn(*a, **k):
    p = subprocess.Popen([str(x) for x in a], stdin=k.pop('stdin', subprocess.DEVNULL), **k)
    left.append(lambda: (p.poll() is None and p.kill(), p.wait()))
    return p


def clean():
    while left:
        try: left.pop()()
        except Exception as e: print(f'cleaning up: {e}', file=sys.stderr)


def free_port():
    with socket.socket() as s: s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


def wait_line(p, word, seconds=60):
    if not select.select([p.stdout], [], [], seconds)[0] or p.stdout.readline().strip() != word: sys.exit(f'no "{word}" from {p.args[:6]}')


def number(text):
    m = re.fullmatch(r'(\d+)([KMG]?)', text)
    if not m: raise argparse.ArgumentTypeError('use a number with K, M or G (powers of 1024)')
    return int(m[1]) << {'': 0, 'K': 10, 'M': 20, 'G': 30}[m[2]]


def machine_cpu(*pids): return [float(x) for x in sh(STREAM, 'cpu', *pids).split()]


class Port:
    """A TCP port on this machine with `stream serve` somewhere behind it."""
    def __init__(self, name, path, where, pids=None): self.name, self.path, self.where, self.pids = name, path, where, pids or {}

    def run(self, direction, size):
        p = subprocess.run([STREAM, 'get' if direction == 'down' else 'put', self.where, str(size), *map(str, self.pids.values())], capture_output=True, text=True, timeout=60 + size / 20e6)
        if not p.stdout: return {'error': p.stderr.strip()}
        r = json.loads(p.stdout); r['cpu'] = dict(zip(self.pids, r['cpu'])); r['cpu']['client'] = r.pop('cpu_client'); return r

    def echo(self):
        p = subprocess.run([STREAM, 'echo', self.where, '2000'], capture_output=True, text=True, timeout=60)
        return json.loads(p.stdout) if p.returncode == 0 else None


class Command:
    """`bx exec`: the data goes through the standard output or input of a command in the workspace."""
    def __init__(self, name, call, pids): self.name, self.path, self.call, self.pids = name, 'exec', call, pids

    def run(self, direction, size):
        far, near = ('gen', 'sink') if direction == 'down' else ('sink', 'gen'); pids = self.pids; before = machine_cpu(*pids.values()); t = time.perf_counter()
        there = [*self.call('/tmp/stream', far, size)]; here = [STREAM, near, str(size)]
        a = subprocess.Popen(there if direction == 'down' else here, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        b = subprocess.run(here if direction == 'down' else there, stdin=a.stdout, capture_output=True, text=True, timeout=60 + size / 20e6); a.stdout.close(); a.wait()
        t = time.perf_counter() - t; after = machine_cpu(*pids.values())
        if b.returncode or a.returncode or not b.stdout: return {'error': b.stderr.strip() or f'exit codes {a.returncode}, {b.returncode}'}
        c = [y - x for x, y in zip(before, after)]
        return {'bytes': size, 'seconds': t, 'MBps': size / 1e6 / t, 'intact': json.loads(b.stdout)['intact'], 'cpu_machine': c[0], 'cpu': dict(zip(pids, c[1:]))}


class Pipe(Command):
    """The ceiling for `bx exec`: the same two programs on this machine, joined by a pipe."""
    def __init__(self): super().__init__('this machine, no VM', lambda _, *a: [STREAM, *map(str, a)], {})


class Boxcrane:
    def __init__(self, name, folder, options):
        self.name, self.dir, self.o = name, Path(folder).expanduser().resolve(), options
        need = ['boxcrane-vm', 'ramdisk', 'kernel'] + (['alpine.img'] if 'publish' in options.paths else []) + (['ubuntu.img', 'ubuntu-start'] if {'forward', 'exec'} & set(options.paths) else [])
        gone = [f for f in need if not (self.dir / f).exists()]
        if gone: sys.exit(f'{self.dir} lacks {", ".join(gone)}')
        self.home = Path(options.home).expanduser(); self.home.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, 'HOME': str(self.home), 'BOXCRANE_NO_AUTO_INIT': '1'}
        cli = self.dir / 'boxcrane'  # what users type; bx is `boxcrane machine`
        self.vm_command, self.bx = ([cli, 'vm'], [cli, 'machine']) if cli.exists() else ([self.dir / 'boxcrane-vm', '--vm'], [self.dir / 'boxcrane-vm', '--machine'])
        self.ws = 'bench-' + re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:30]; self.up = False
        self.expect_hv = os.environ.get('BOXCRANE_VM', '').lower() != 'vz'

    def about(self):
        h = lambda f: hashlib.sha256((self.dir / f).read_bytes()).hexdigest()[:16] if (self.dir / f).exists() else 'missing'
        return {'folder': str(self.dir), **{f: h(f) for f in ('boxcrane-vm', 'libboxcrane.dylib', 'ramdisk', 'kernel')}, 'cpus': self.o.cpus, 'memory_mib': self.o.memory, 'engine_mode': 'vz' if not self.expect_hv else 'hv-default'}

    def pids(self, host):
        """On HVF, boxcrane-vm itself runs guest vCPUs (assert 0 Apple VZ XPCs). On VZ, also include Apple's VirtualMachine XPC."""
        out = sh('launchctl', 'print', f'pid/{host}', check=False)
        m = re.search(r'^\s+(\d+)\s+\S+\s+com\.apple\.Virtualization\.VirtualMachine\.[0-9A-F-]+$', out, re.M)
        if self.expect_hv:
            vz_any = sh('pgrep', '-f', 'com\\.apple\\.Virtualization\\.VirtualMachine', check=False)
            if m or vz_any:
                sys.exit(f'ABORT: expected pure-Blood HVF VMM for {self.name}, but Apple Virtualization.framework VM is running: {vz_any or m[1]}')
            return {'boxcrane_vm_with_guest': host}
        if not m: print(f'NOTE: no Apple VM process found for {host}, so its CPU time is missing', file=sys.stderr)
        return {'boxcrane': host, **({'apple_vm_with_guest': int(m[1])} if m else {})}

    def publish(self):
        """Starts ephemeral VM with NO --share (so HVF stays active), streaming `stream-linux-arm64` over stdin."""
        port = free_port()
        guest_bytes = Path(GUEST).read_bytes()
        cmd = f'head -c {len(guest_bytes)} > /tmp/stream && chmod +x /tmp/stream && exec /tmp/stream serve 8000'
        p = spawn(*self.vm_command, '-i', '--cpus', self.o.cpus, '--memory', self.o.memory, '--publish', f'{port}:8000', '--', 'sh', '-c', cmd, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdin.write(guest_bytes)
        p.stdin.flush()
        if not select.select([p.stdout], [], [], 60)[0] or p.stdout.readline().decode().strip() != 'ready':
            sys.exit(f'no "ready" from {p.args[:8]}')
        return Port(self.name, 'publish', f'127.0.0.1:{port}', self.pids(p.pid))

    def machine(self, *a): return [*map(str, self.bx), *map(str, a)]

    def call(self, *a): return ['/usr/bin/env', f'HOME={self.home}', 'BOXCRANE_NO_AUTO_INIT=1', *self.machine('exec', self.ws, '--', *a)]

    def workspace(self):
        if self.up: return
        print(f'starting workspace {self.ws}', file=sys.stderr)
        sh(*self.machine('start', self.ws, '--cpus', self.o.cpus, '--memory', self.o.memory, '--no-docker'), env=self.env)
        self.up = True
        left.append(lambda: sh(*self.machine('stop', self.ws), env=self.env, check=False))
        with open(GUEST, 'rb') as f: subprocess.run(self.call('sh', '-c', 'cat > /tmp/stream.new && chmod +x /tmp/stream.new && mv /tmp/stream.new /tmp/stream'), stdin=f, check=True)
        self.host = int(sh('pgrep', '-f', f'^{re.escape(str(self.dir))}/boxcrane-vm --serve start {self.ws}').split()[0])

    def forwarded(self, guest_port, **k):
        port = free_port(); p = spawn(*self.machine('forward', self.ws, f'{port}:{guest_port}'), env=self.env, stdout=subprocess.DEVNULL)
        for _ in range(500):
            try: socket.create_connection(('127.0.0.1', port), 1).close(); break
            except OSError: time.sleep(.02)
            if p.poll() is not None: sys.exit(f'bx forward ended with {p.returncode}')
        return port, p

    def forward(self):
        self.workspace(); s = spawn(*self.call('/tmp/stream', 'serve', '8000'), stdout=subprocess.PIPE, text=True); wait_line(s, 'ready'); port, p = self.forwarded(8000)
        way = 'SSH' if sh('ps', '-o', 'comm=', '-p', p.pid).endswith('ssh') else 'direct'; print(f'{self.name}: bx forward uses {way}', file=sys.stderr)
        return Port(self.name, 'forward', f'127.0.0.1:{port}', {**self.pids(self.host), 'forward_command': p.pid})

    def exec(self): self.workspace(); return Command(self.name, self.call, self.pids(self.host))

    def scoreboard(self):
        """The rows of the old scoreboard, with its own commands: guest to here, 128 MiB of zeros, no check."""
        r = {}
        if 'publish' in self.o.paths:
            port = free_port()
            p = spawn(*self.vm_command, '--cpus', self.o.cpus, '--memory', self.o.memory, '--publish', f'{port}:8000', '--', 'sh', '-c', f"nc -lk -p 8000 -e /bin/sh -c 'dd if=/dev/zero bs=1M count=128 2>/dev/null' & until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; echo READY; wait", env=self.env, stdout=subprocess.PIPE, text=True)
            wait_line(p, 'READY'); r['publish'] = old_client(port); p.kill(); p.wait()
        if 'forward' in self.o.paths:
            self.workspace(); s = spawn(*self.call('python3', '-c', "import socket; s=socket.socket(); s.setsockopt(1,2,1); s.bind(('127.0.0.1',18923)); s.listen(8); print('SRV', flush=True)\nbuf=bytes(262144)\nwhile True:\n c,_=s.accept()\n try:\n  for _ in range(512): c.sendall(buf)\n except OSError: pass\n c.close()"), stdout=subprocess.PIPE, text=True)
            wait_line(s, 'SRV'); port, p = self.forwarded(18923); r['forward'] = old_client(port); p.kill(); p.wait(); s.kill(); s.wait()
        if 'exec' in self.o.paths:
            self.workspace(); v = []
            for i in range(self.o.runs + 1):
                t = time.perf_counter(); n = len(subprocess.run(self.call('dd', 'if=/dev/zero', 'bs=1M', 'count=128', 'status=none'), stdout=subprocess.PIPE, check=True).stdout); t = time.perf_counter() - t; assert n == MIB128; v += [128 / t] if i else []
            r['exec'] = v
        return r


def old_client(port):
    v = []
    for i in range(opt.runs + 1):
        t = time.perf_counter(); n = 0
        with socket.create_connection(('127.0.0.1', port), timeout=30) as s:
            while d := s.recv(262144): n += len(d)
        t = time.perf_counter() - t
        if n != MIB128: sys.exit(f'got {n} bytes instead of {MIB128}')
        if i: v.append(128 / t)
    return v


class Docker:
    def __init__(self, name): self.name, self.proxy = name, []

    def about(self):
        a = {'version': sh('docker', 'version', '--format', '{{.Server.Version}} on {{.Server.Os}}/{{.Server.Arch}}'), 'info': sh('docker', 'info', '--format', '{{.OperatingSystem}}, {{.NCPU}} CPUs, {{.MemTotal}} bytes, kernel {{.KernelVersion}}'), 'context': sh('docker', 'context', 'show', check=False)}
        if not MAC:
            f = Path('/etc/docker/daemon.json'); a['daemon.json'] = f.read_text() if f.exists() and os.access(f, os.R_OK) else 'none or not readable'
            for t in ('iptables', 'nft'):
                if shutil.which(t): a[t] = sh(*(['sudo', '-n'] if os.geteuid() else []), t, *(['-t', 'nat', '-S'] if t == 'iptables' else ['list', 'table', 'ip', 'docker-bridges']), check=False) or 'not readable without root'
        return a

    def start(self, *a):
        port = free_port(); c = sh('docker', 'run', '-d', '--rm', '-p', f'127.0.0.1:{port}:8000', *a); left.append(lambda: sh('docker', 'rm', '-f', c, check=False)); time.sleep(1); return port, c

    def publish(self):
        arch = sh('docker', 'version', '--format', '{{.Server.Arch}}'); sh('docker', 'build', '-q', '--build-arg', f'ARCH={arch}', '-t', IMAGE, '-f', HERE / 'Dockerfile', HERE)
        self.port, _ = self.start(IMAGE); self.proxy = [] if MAC else [int(p) for p in sh('pgrep', '-f', f'docker-proxy.*-host-port {self.port}( |$)', check=False).split()]
        return Port(self.name, 'publish', f'127.0.0.1:{self.port}', {f'docker_proxy_{i}': p for i, p in enumerate(self.proxy)})

    def path(self, rows):
        if MAC: return 'through the VM of this Docker product, not visible from here'
        if not self.proxy: return 'direct (iptables or nftables): no docker-proxy for this port'
        used = sum(v for r in rows for k, v in r['cpu'].items() if k.startswith('docker_proxy')); gb = sum(r['bytes'] for r in rows) / 1e9
        if used < 0: return 'docker-proxy exists, but its CPU time is not readable'
        return f'docker-proxy: it used {used:.2f} CPU s for {gb:.0f} GB' if used > .01 * gb else f'direct: docker-proxy exists but used only {used:.2f} CPU s for {gb:.0f} GB'

    def scoreboard(self):
        port, c = self.start('alpine:3.21', 'sh', '-c', "nc -lk -p 8000 -e /bin/sh -c 'dd if=/dev/zero bs=1M count=128 2>/dev/null'"); v = old_client(port); sh('docker', 'rm', '-f', c, check=False); return {'publish': v}


def spread(v, n):
    v = sorted(v); return {'median': statistics.median(v), 'min': v[0], 'max': v[-1], 'p95': v[max(0, int(len(v) * .05))], 'n': n}


def compare(path, ends, results, done):
    for i in range(opt.runs + 1):
        for d in opt.directions:
            for e in ends[i % len(ends):] + ends[:i % len(ends)]:
                r = e.run(d, opt.size if i else min(opt.size, 256 << 20))
                if 'error' in r or not r['intact']: print(f'BAD  {path} {d} {e.name}: {r.get("error", "the data was damaged")}', flush=True); done['bad'] += 1; continue
                if i: results[path, d, e.name].append(r)
    if isinstance(ends[0], Port):
        for _ in range(5):
            for e in ends:
                x = e.echo()
                if x: done['echo'][path, e.name].append(x)
                else: done['bad'] += 1; print(f'BAD  {path} round trips {e.name}', flush=True)


def report(path, ends, results, done):
    for d in opt.directions:
        rows = {e.name: results[path, d, e.name] for e in ends if results[path, d, e.name]}
        if not rows: continue
        own = statistics.median(r['MBps'] for r in rows.get(ends[0].name, [])) if ends[0].name in rows else 0; best = max((statistics.median(r['MBps'] for r in v), k) for k, v in rows.items() if k != ends[0].name) if len(rows) > 1 else (0, '')
        print(f'\n{path}, {"guest to here (down)" if d == "down" else "here to guest (up)"}, one stream of {opt.size / 1e9:.2f} GB, MB/s = 10^6 bytes per second')
        print(f'{"":<34}{"n":>3}{"median":>9}{"min":>9}{"max":>9}{"p95":>9}  {"of ceiling":>10}  {"CPU s/GB, whole machine":>24}  by process')
        for k, v in rows.items():
            s = spread([r['MBps'] for r in v], len(v)); gb = lambda f: statistics.median(f(r) / (r['bytes'] / 1e9) for r in v); parts = ', '.join(f'{p} {gb(lambda r: r["cpu"][p]):.2f}' for p in v[0]['cpu'])
            print(f'{k:<34}{s["n"]:>3}{s["median"]:>9.0f}{s["min"]:>9.0f}{s["max"]:>9.0f}{s["p95"]:>9.0f}  {s["median"] / own if own else 0:>10.0%}  {gb(lambda r: r["cpu_machine"]):>24.2f}  {parts}{"   <- fastest" if k == best[1] and len(rows) > 2 else ""}', flush=True)
            done['table'].append({'path': path, 'direction': d, 'name': k, 'MBps': s, 'bytes_per_run': opt.size, 'cpu_s_per_GB_machine': gb(lambda r: r['cpu_machine'])})
    if any(p == path for p, _ in done['echo']):
        ends = [e for e in ends if done['echo'][path, e.name]]
        print(f'\n{path}, round trip of 64 bytes, median of 5 sets of 2000: ' + ', '.join(f'{e.name} p50 {statistics.median(x["p50_us"] for x in done["echo"][path, e.name]):.0f} us, p95 {statistics.median(x["p95_us"] for x in done["echo"][path, e.name]):.0f} us' for e in ends))


def machine():
    a, t = machine_cpu()[0], time.time(); time.sleep(3); idle = (machine_cpu()[0] - a) / (time.time() - t)
    m = {'system': platform.platform(), 'idle_load_cpus': round(idle, 2), 'cpus': os.cpu_count(), 'load_before': os.getloadavg(), 'time': time.strftime('%Y-%m-%d %H:%M:%S %z')}
    if MAC: m.update(chip=sh('sysctl', '-n', 'machdep.cpu.brand_string'), macos=sh('sw_vers', '-productVersion'), power=sh('pmset', '-g', 'batt', check=False).splitlines()[0], network_buffers=re.findall(r'\d+ requests for memory denied', sh('netstat', '-m', check=False)))
    else: m['chip'] = next((l.split(':', 1)[1].strip() for l in Path('/proc/cpuinfo').read_text().splitlines() if l.startswith('model name')), platform.machine())
    return m


def selftest():
    data = bytearray(subprocess.run([STREAM, 'gen', '5000000'], capture_output=True, check=True).stdout); sink = lambda b: subprocess.run([STREAM, 'sink', '5000000'], input=bytes(b), capture_output=True).returncode
    assert sink(data) == 0; data[3141592] ^= 1; assert sink(data) == 1, 'one changed bit was not noticed'; data[3141592] ^= 1
    assert sink(data[:-1]) == 1 and sink(data + b'x') == 1 and sink(data[65536:131072] + data[:65536] + data[131072:]) == 1, 'loss or disorder was not noticed'


def main():
    global opt
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('subject', nargs='+', help='NAME=path/to/engine/out for Boxcrane, NAME=docker, or NAME=HOST:PORT with `stream serve` behind it')
    p.add_argument('--paths', default='publish,forward,exec', type=lambda s: s.split(',')); p.add_argument('--directions', default='down,up', type=lambda s: s.split(','))
    p.add_argument('--size', default='4G', type=number, help='bytes per run, for example 8G (default 4G)'); p.add_argument('--runs', default=10, type=int); p.add_argument('--cpus', default=4, type=int); p.add_argument('--memory', default=4096, type=int, help='MiB')
    p.add_argument('--no-scoreboard', action='store_true', help='leave out the old 128 MiB rows'); p.add_argument('--only-scoreboard', action='store_true'); p.add_argument('--home', default='~/.bx-port-forward-bench', help='HOME of the Boxcrane VMs'); p.add_argument('--json', default='', help='write everything there'); p.add_argument('--clean', action='store_true', help='delete the workspaces of these Boxcrane engines and end')
    opt = p.parse_args(); atexit.register(clean); signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if set(opt.paths) - {'publish', 'forward', 'exec'} or set(opt.directions) - {'down', 'up'}: p.error('unknown path or direction')
    if not os.path.exists(STREAM): sys.exit(f'{STREAM} is missing: run ./build.sh')
    subjects = []
    for s in opt.subject:
        name, _, what = s.partition('=')
        if not what: p.error(f'{s}: use NAME=...')
        subjects.append(Docker(name) if what == 'docker' else Port(name, 'publish', what) if re.fullmatch(r'[^/]*:\d+', what) else Boxcrane(name, what, opt))
    if opt.clean:
        for s in subjects:
            if isinstance(s, Boxcrane): sh(*s.machine('stop', s.ws), env=s.env, check=False); print(sh(*s.machine('rm', s.ws, '--yes'), env=s.env, check=False) or f'{s.ws} is deleted')
        return 0
    selftest(); out = {'machine': machine(), 'subjects': {s.name: s.about() for s in subjects if hasattr(s, 'about')}, 'options': {k: v for k, v in vars(opt).items()}}
    print(json.dumps(out['machine'])); [print(k, json.dumps(v)[:900]) for k, v in out['subjects'].items()]
    if out['machine']['idle_load_cpus'] > .5: print('NOTE: this machine is busy. Do not publish these numbers.')
    if opt.runs < 10 or opt.size < 4 << 30: print('NOTE: fewer than 10 runs or less than 4 GiB per run. Do not publish these numbers.')
    results = collections.defaultdict(list); done = {'bad': 0, 'echo': collections.defaultdict(list), 'table': [], 'scoreboard': {}}
    loop = None
    if not opt.only_scoreboard:
        for path in opt.paths:
            ends = [e() if callable(e) else s for s in subjects for e in [getattr(s, path, None)] if e or (isinstance(s, Port) and path == 'publish')]
            if not ends: continue
            if path == 'exec': ends.insert(0, Pipe())
            else:
                if not loop: port = free_port(); q = spawn(STREAM, 'serve', port, stdout=subprocess.PIPE, text=True); wait_line(q, 'ready'); loop = f'127.0.0.1:{port}'
                ends.insert(0, Port('this machine, no VM', path, loop))
            compare(path, ends, results, done); report(path, ends, results, done)
            for s in subjects:
                if isinstance(s, Docker) and path == 'publish': way = s.path([r for d in opt.directions for r in results[path, d, s.name]]); print(f'\n{s.name}: {way}'); done.setdefault('docker_path', {})[s.name] = way
    if not opt.no_scoreboard:
        print(f'\nThe old scoreboard row: guest to here (down), 128 MiB of zeros, MiB/s = 2^20 bytes per second, NOT checked.\nEach run is so short that starting `dd` in the guest counts. Median of {opt.runs} (min-max).')
        for s in subjects:
            if not hasattr(s, 'scoreboard'): continue
            done['scoreboard'][s.name] = r = s.scoreboard()
            for path, v in r.items(): print(f'{s.name:<34}{path:<9}{statistics.median(v):>7.0f} MiB/s ({min(v):.0f}-{max(v):.0f})', flush=True)
    out.update(bad=done['bad'], table=done['table'], scoreboard=done['scoreboard'], docker_path=done.get('docker_path'), echo={'/'.join(k): v for k, v in done['echo'].items()}, runs={'/'.join(k): v for k, v in results.items()}, load_after=os.getloadavg())
    if opt.json: Path(opt.json).write_text(json.dumps(out, indent=1, default=str))
    print(f'\nEvery byte of the {opt.size / 1e9:.2f} GB streams was compared, inside the timed part. ' + ('All data was intact.' if not done['bad'] else f'{done["bad"]} RUNS WERE BAD.')) if not opt.only_scoreboard else None
    return done['bad'] != 0


if __name__ == '__main__': sys.exit(main())
