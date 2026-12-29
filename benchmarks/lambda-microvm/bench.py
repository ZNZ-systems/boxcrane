#!/usr/bin/env python3
"""Measures examples/lambda-microvm/mvm.py. Each part takes about a minute, but `gitpnpm` 5 to 15. Prints a summary and writes results/PART.json.

  bench.py lifecycle arm64-2048 [N]   start, suspend and resume, one MicroVM after another
  bench.py exec arm64-2048 [N]        one command in a running MicroVM, against the network alone
  bench.py flow arm64-2048 [N]        start, import, run, diff and remove
  bench.py docker arm64-2048 [N]
  bench.py fanout arm64-2048 [N]      10 MicroVMs at once
  bench.py transfer arm64-2048 [N]    run this one alone
  bench.py wake arm64-2048 [N]        a command for a suspended MicroVM, which wakes it
  bench.py resume arm64-2048 [N]      the same, with a call to resume it first
  bench.py gitpnpm arm64-8192 [RUN]   ../git-pnpm/run.sh, 7 runs. RUN only names the file
  bench.py limits arm64-2048          a silent command of 330 s, and a client that goes away
"""
import concurrent.futures, datetime, hashlib, json, math, os, pathlib, platform, re, socket, statistics, subprocess, sys, time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'examples/lambda-microvm'))
import mvm

ARCH = {'arm64': 'aarch64', 'x86_64': 'x86_64'}
now = time.monotonic


def ms(since): return round((now() - since) * 1e3, 2)


def spread(v):
    s = sorted(v)
    return {'n': len(s), 'median': round(statistics.median(s), 2), 'p95': s[math.ceil(.95 * len(s)) - 1], 'min': s[0], 'max': s[-1]}


def expect(vm, argv, want, **more):
    code, out, err = vm.exec(argv, **more)
    if code or out.decode().strip() != want: raise AssertionError(f'{argv}: {code} {out[:200]!r} {err[:200]!r}')


def lifecycle(key, n=20):
    image, arch, rows = mvm.load()['images'][key], ARCH[key.split('-')[0]], []
    for _ in range(n):
        r, t = {}, now()
        vm = mvm.VM.start(image, 600); r['run_microvm_call'] = ms(t)
        try:
            a = now(); vm.auth(); r['token_call'] = ms(a)
            r['retries'] = len(vm.ready()); r['start_to_exec'] = ms(t)
            expect(vm, ['uname', '-m'], arch)
            vm.exec(['bash', '-c', 'echo kept >/dev/shm/ram; nohup sleep 9999 >/dev/null 2>&1 </dev/null &'])
            t = now(); vm.suspend(); vm.wait('SUSPENDED'); r['suspend'] = ms(t); vm.drop()
            t = now(); vm.resume(); vm.ready(); r['resume_to_exec'] = ms(t)
            expect(vm, ['sh', '-c', 'cat /dev/shm/ram; pgrep -c sleep'], 'kept\n1')
        finally: vm.rm()
        rows.append(r)
    return rows, {k: spread([r[k] for r in rows]) for k in rows[0]}


def exec_(key, n=150):
    vm, rows = mvm.VM.start(mvm.load()['images'][key], 600), []
    try:
        vm.ready()
        for _ in range(n):
            r = {}
            t = now(); s = socket.create_connection((vm.endpoint, 443)); r['tcp_connect'] = ms(t); s.close()
            t = now(); vm.line.request('GET', '/', headers={'X-aws-proxy-auth': vm.auth()}); ok = vm.line.getresponse().read(); r['http_no_command'] = ms(t); time.sleep(.12)
            if ok != b'ok': raise AssertionError(ok)
            t = now(); expect(vm, ['echo', 'hi'], 'hi'); r['exec'] = ms(t); time.sleep(.12)  # the endpoint answers 429 to a client in a hurry
            rows.append(r)
        inside = vm.exec(['python3', '-c', 'import subprocess,time\nv=[]\nfor _ in range(200):\n t=time.monotonic(); subprocess.run(["echo","hi"],stdout=-1); v.append(time.monotonic()-t)\nprint(sorted(v)[100]*1e3)'])[1]
    finally: vm.rm()
    return rows, {k: spread([r[k] for r in rows]) for k in rows[0]} | {'spawn_inside_the_vm_median': round(float(inside), 2)}


def flow(key, n=15):
    repo, rows = str(HERE.parents[1]), []
    for _ in range(n):
        r, whole = {}, now()
        vm = mvm.VM.start(mvm.load()['images'][key], 600)
        try:
            vm.ready(); r['start'] = ms(whole)
            t = now(); size = vm.push(repo); r['import'] = ms(t)
            t = now(); expect(vm, ['sh', '-c', 'echo changed >>README.md; git status --short'], 'M README.md', cwd='/home/agent/project'); r['run'] = ms(t)
            t = now(); patch = vm.diff(); r['diff'] = ms(t)
            subprocess.run(['git', '-C', repo, 'apply', '--check', '--cached'], input=patch, check=True)
        finally: t = now(); vm.rm(); r['remove'] = ms(t)
        r['whole'] = ms(whole); rows.append(r)
    return rows, {k: spread([r[k] for r in rows]) for k in rows[0]} | {'import_bytes': size}


def docker(key, n=5):
    alpine, arch, rows, warm = 'public.ecr.aws/docker/library/alpine:3.22', key.split('-')[0], [], []
    for _ in range(n):
        r, t = {}, now()
        vm = mvm.VM.start(mvm.load()['images'][key], 600)
        try:
            vm.ready(); code, _, err = vm.exec(['docker', 'info']); r['start_to_docker_answers'] = ms(t)
            if code: raise AssertionError(err)
            t = now(); code, out, err = vm.exec(['docker', 'run', '--rm', alpine, 'uname', '-m']); r['first_run_with_pull'] = ms(t)
            if code or out.decode().strip() != ARCH[arch]: raise AssertionError((code, out, err))
            for _ in range(6): t = now(); expect(vm, ['docker', 'run', '--rm', alpine, 'echo', 'hi'], 'hi'); warm.append(ms(t))
            file = f'FROM {alpine}\nRUN apk add --no-cache build-base && printf "int main(){{return 0;}}" >a.c && cc -static -o /a a.c\nCMD ["/a"]\n'
            t = now(); code, out, err = vm.exec(['docker', 'build', '-q', '-t', 'a', '-'], file.encode()); r['build_with_apk_and_cc'] = ms(t)
            if code: raise AssertionError(err)
            expect(vm, ['docker', 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', 'a'], 'linux/' + {'arm64': 'arm64', 'x86_64': 'amd64'}[arch])
            expect(vm, ['sh', '-c', 'docker run --rm a; echo $?'], '0')
        finally: vm.rm()
        rows.append(r)
    return {'vms': rows, 'warm_run': warm}, {k: spread([r[k] for r in rows]) for k in rows[0]} | {'warm_run': spread(warm)}


def fanout(key, n=10, many=10):
    image, arch, rows = mvm.load()['images'][key], ARCH[key.split('-')[0]], []
    with concurrent.futures.ThreadPoolExecutor(many) as pool:
        for _ in range(n):
            t = now()
            def one(_):
                """Each thread removes its own MicroVM, because Ctrl-C interrupts only the main thread."""
                vm = mvm.VM.start(image, 600)
                try: vm.ready(); expect(vm, ['uname', '-m'], arch); return ms(t)
                finally: vm.rm()
            starts = [pool.submit(one, i) for i in range(many)]
            concurrent.futures.wait(starts)  # Before any result, so that a failure leaves no thread behind.
            done = sorted(s.result() for s in starts)
            rows.append({'first': done[0], 'all': done[-1]}); time.sleep(2)
    return rows, {k: spread([r[k] for r in rows]) for k in rows[0]} | {'vms_at_once': many}


def transfer(key, n=3):
    vm, rows = mvm.VM.start(mvm.load()['images'][key], 900), []
    size = 100_000_000; data = os.urandom(size); digest = hashlib.sha256(data).hexdigest()
    try:
        vm.ready()
        for _ in range(n):
            t = now(); expect(vm, ['sh', '-c', 'tee /home/agent/f | sha256sum | cut -c-64'], digest, stdin=data); up = ms(t)
            t = now(); got = vm.exec(['cat', '/home/agent/f'])[1]; down = ms(t)
            if hashlib.sha256(got).hexdigest() != digest: raise AssertionError('damaged')
            rows.append({'up_MBps': round(size / up / 1e3, 1), 'down_MBps': round(size / down / 1e3, 1)})
    finally: vm.rm()
    return rows, {k: spread([r[k] for r in rows]) for k in rows[0]} | {'bytes': size}


def gitpnpm(key, run=1):
    vm = mvm.VM.start(mvm.load()['images'][key], 3600)
    try:
        vm.ready()
        script = (HERE.parent / 'git-pnpm/run.sh').read_bytes()
        t = now()
        code, _, err = vm.exec(['bash', '-c', 'cat >run.sh; (nohup bash run.sh >log 2>&1 </dev/null; echo $? >code) >/dev/null 2>&1 </dev/null &'], script)
        load = []
        while vm.exec(['test', '-e', 'code'])[0]:
            load.append(vm.exec(['sh', '-c', 'cat /proc/uptime; head -1 /proc/stat; grep " vdc " /proc/diskstats; tail -1 log'])[1].decode()); time.sleep(5)
        whole, log = ms(t), vm.exec(['cat', 'log'])[1].decode()
        about = vm.exec(['sh', '-c', 'uname -srm; nproc; free -m | sed -n 2p; lscpu | grep -E "Model name|Vendor"; mount | grep " / "'])[1].decode()
        code = vm.exec(['cat', 'code'])[1].decode().strip()
    finally: vm.rm()
    if code != '0' or log.count('Clean (s):') != 7: raise AssertionError(f'exit {code}: {log[-1500:]}')
    return {'log': log, 'load': load, 'about': about}, {'exit': code, 'whole_ms': whole, 'about': about, 'tail': log[-1500:]}


def resume(key, n=14, many=3):
    """The same as `wake`, but with a call to resume the MicroVM first."""
    return wake(key, n, many, True)


def wake(key, n=14, many=3, call=False):
    """A command for a suspended MicroVM, without a call to resume it."""
    with concurrent.futures.ThreadPoolExecutor(many) as pool: rows = [r for v in pool.map(lambda _: wake_one(key, n, call), range(many)) for r in v]
    return rows, {k: spread([r[k] for r in rows]) for k in ('wake_to_exec', 'retries')} | {'vms': many, 'over_2_s': sum(r['wake_to_exec'] > 2000 for r in rows)}


def wake_one(key, n, call):
    vm, rows = mvm.VM.start(mvm.load()['images'][key], 900, idlePolicy={'autoResumeEnabled': True, 'maxIdleDurationSeconds': 600, 'suspendedDurationSeconds': 600}), []
    try:
        vm.ready(); vm.exec(['bash', '-c', 'nohup sleep 9999 >/dev/null 2>&1 </dev/null &'])
        for _ in range(n):
            vm.suspend(); vm.wait('SUSPENDED'); vm.drop(); time.sleep(1)
            t = now(); call and vm.resume(); before = vm.ready(); r = {'wake_to_exec': ms(t), 'retries': len(before), 'answers': sorted(set(before))}
            expect(vm, ['pgrep', '-c', 'sleep'], '1'); rows.append(r)
    finally: vm.rm()
    return rows


def limits(key):
    vm = mvm.VM.start(mvm.load()['images'][key], 900)
    try:
        vm.ready()
        gone = mvm.VM(vm.id, vm.endpoint); gone.token, gone.until = vm.auth(), vm.until
        head = json.dumps({'argv': ['sleep', '4242']}).encode()
        gone.connect().request('POST', '/exec', len(head).to_bytes(4, 'big') + head, {'X-aws-proxy-auth': gone.auth()})
        time.sleep(1); before = vm.exec(['pgrep', '-fc', '^sleep 4242'])[1]; gone.drop(); t = now()
        if before.strip() != b'1': raise AssertionError(f'the command did not run: {before!r}')
        while (code := vm.exec(['pgrep', '-f', '^sleep 4242'])[0]) == 0 and now() - t < 60: time.sleep(.25)
        if code != 1: raise AssertionError(f'after 60 s without a client the command still runs (pgrep: {code})')
        ended = ms(t)
        t = now(); code, out, _ = vm.exec(['sh', '-c', 'sleep 330; echo done; exit 5'])
        return [], {'ran_before': before.decode().strip(), 'client_gone_to_command_ended_ms': ended, 'silent_330_s': [code, out.decode(), ms(t)]}
    finally: vm.rm()


if __name__ == '__main__':
    if len(sys.argv) < 3: sys.exit(__doc__)
    part, key, more = sys.argv[1], sys.argv[2], [int(a) for a in sys.argv[3:]]
    began = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    rows, summary = {'exec': exec_}.get(part, globals().get(part))(key, *more)
    folder = HERE / 'results'; folder.mkdir(exist_ok=True)
    (folder / (f'{part}-{key}' + (f'-{more[0]}' if part == 'gitpnpm' and more else '') + '.json')).write_text(json.dumps({'part': part, 'image': key, 'region': mvm.REGION, 'began': began, 'load_of_client': os.getloadavg()[0], 'summary': summary, 'rows': rows}, indent=1) + '\n')
    print(f'== {part} {key}')
    for k, v in summary.items(): print(f'{k:<28}', v if not isinstance(v, dict) else '  '.join(f'{a} {b}' for a, b in v.items()))
