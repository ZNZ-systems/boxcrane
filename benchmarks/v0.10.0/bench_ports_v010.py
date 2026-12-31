#!/usr/bin/env python3
"""Solo quiet M6 published-port throughput & 64B RTT: Boxcrane v0.10.0 docker -p + vm --publish vs Kiri 0.3.4."""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TPUT = REPO / 'benchmarks/tput'
BOX_OUT = Path(os.environ.get('BOXCRANE_OUT', str(REPO / 'engine/out')))
DOCKER = os.environ.get('DOCKER_BIN') or shutil.which('docker') or 'docker'
KIRI_APP = Path(os.environ.get('KIRI_APP', '/tmp/v010-bench/kiri/Kiri.app'))
WORK = Path(os.environ.get('BENCH_WORK', '/tmp/v010-bench/ports-work'))
OUT = Path(os.environ.get('BENCH_OUT', '/tmp/v010-bench/results'))
OUT.mkdir(parents=True, exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(HERE))
import harness as K


def run_tput(extra_args, json_out):
    child_env = {**os.environ}
    child_env.pop('BOXCRANE_VM', None)
    child_env.pop('BOXCRANE_DOCKER', None)
    cmd = [sys.executable, str(TPUT / 'bench.py'), *extra_args, '--paths', 'publish', '--no-scoreboard',
           '--home', str(WORK / 'bxt'), '--cpus', '4', '--memory', '4096', '--json', str(json_out),
           '--size', '4G', '--runs', '10']
    subprocess.run(cmd, env=child_env, check=True)


def main():
    # 1. Boxcrane v0.10.0 default native `docker run -p` (AND vm --publish) vs bare loopback ceiling
    bx_home = WORK / 'bx-ports'; bx_home.mkdir(parents=True, exist_ok=True)
    bx_env = {**os.environ, 'HOME': str(bx_home), 'BOXCRANE_NO_AUTO_INIT': '1'}
    bx_env.pop('BOXCRANE_DOCKER', None); bx_env.pop('BOXCRANE_VM', None)
    sock = str(bx_home / 'Library/Application Support/boxcrane/machines/pdkr/docker.sock')
    cli_env = {'HOME': str(WORK / 'cli-bx'), 'PATH': '/usr/bin:/bin', 'DOCKER_HOST': f'unix://{sock}'}
    (WORK / 'cli-bx').mkdir(parents=True, exist_ok=True)

    bx_cmd = K.boxcrane_cmd(BOX_OUT)
    print('Gate before Boxcrane docker -p + vm --publish:', K.gate(1.0), flush=True)
    ws_ok = False
    try:
        K.quiet(*bx_cmd, 'start', 'pdkr', '--cpus', '4', '--memory', '4096', '--docker', env=bx_env)
        if not K.sh(DOCKER, 'images', '-q', K.IMAGE, env=cli_env).strip():
            K.sh(DOCKER, 'pull', '-q', K.IMAGE, env=cli_env)
        # Copy stream-linux-arm64 into workspace so container bind-mounts it cleanly
        with open(TPUT / 'bin/stream-linux-arm64', 'rb') as f:
            subprocess.run([*map(str, bx_cmd), 'exec', 'pdkr', '--', 'sh', '-c', 'mkdir -p /tmp/b && cat > /tmp/b/stream && chmod +x /tmp/b/stream'],
                           input=f.read(), env=bx_env, check=True)
        c = K.sh(DOCKER, 'run', '-d', '--rm', '-p', '127.0.0.1::8000', '-v', '/tmp/b:/b:ro', K.IMAGE, '/b/stream', 'serve', '0.0.0.0:8000', env=cli_env).strip()
        port = K.sh(DOCKER, 'port', c, '8000', env=cli_env).strip().splitlines()[0].split()[-1]
        print('Boxcrane docker -p listening on', port, flush=True)
        run_tput([f'boxcrane_docker_p={port}'], OUT / 'ports-boxcrane-docker-p.json')
        K.sh(DOCKER, 'kill', c, env=cli_env)
        ws_ok = True
    finally:
        if ws_ok:
            K.quiet(*bx_cmd, 'stop', 'pdkr', env=bx_env)
        else:
            K.sh(*bx_cmd, 'stop', 'pdkr', env=bx_env, check=False)

    # 2. Boxcrane v0.10.0 vm --publish vs Kiri hvf, and Kiri vz alone
    class Opt:
        kiri_app = str(KIRI_APP)
        work = str(WORK)
        cpus = 4
        memory = 4096

    for vmm, others in (('hvf', [f'boxcrane_vm={BOX_OUT}']), ('vz', [])):
        k = K.Kiri(Opt, vmm)
        try:
            k.start()
            c = K.sh(DOCKER, 'run', '-d', '--rm', '-p', '127.0.0.1::8000', '-v', f'{TPUT}/bin:/b:ro', K.IMAGE, '/b/stream-linux-arm64', 'serve', '0.0.0.0:8000', env=k.env).strip()
            port = K.sh(DOCKER, 'port', c, '8000', env=k.env).strip().splitlines()[0].split()[-1]
            print(f'Gate before {k.name}:', K.gate(1.0), flush=True)
            run_tput([*others, f'{k.name}={port}'], OUT / f'ports-{vmm}.json')
        finally:
            k.stop()
    print('=== PORTS BENCHMARK COMPLETE ===', flush=True)


if __name__ == '__main__':
    main()
