#!/usr/bin/env python3
"""Solo quiet M6 GPU benchmark: Boxcrane v0.10.0 `docker run --rm --gpus all` (Vulkan Venus)
vs Boxcrane CPU-only container vs native macOS Vulkan (same MoltenVK) vs native macOS Metal."""
import json, os, re, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BOX_OUT = Path(os.environ.get('BOXCRANE_OUT', str(REPO / 'engine/out')))
DOCKER = os.environ.get('DOCKER_BIN') or shutil.which('docker') or 'docker'
MAC_LLAMA = Path(os.environ.get('MAC_LLAMA_BENCH', shutil.which('llama-bench') or 'llama-bench'))
MAC_MVK_ICD = Path(os.environ.get('MAC_MVK_ICD', '/opt/homebrew/share/vulkan/icd.d/MoltenVK_icd.json'))
LINUX_LLAMA_DIR = Path(os.environ.get('LINUX_LLAMA_DIR', '/tmp/v010-bench/linux-llama'))
MODELS = Path(os.environ.get('MODELS_DIR', '/tmp/v010-bench/models'))
WORK = Path(os.environ.get('BENCH_WORK', '/tmp/v010-bench/gpu-work'))
OUT = Path(os.environ.get('BENCH_OUT', '/tmp/v010-bench/results/gpu-bench.json'))
OUT.parent.mkdir(parents=True, exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(HERE))
import harness as K


def parse_bench_json(text):
    start = text.find('[')
    if start < 0:
        raise RuntimeError(f'No JSON array in llama-bench output:\n{text[-1000:]}')
    rows = json.loads(text[start:])
    return [{
        'model': r.get('model_type'),
        'backend': r.get('backends'),
        'ngl': r.get('n_gpu_layers'),
        'fa': r.get('flash_attn'),
        'n_prompt': r.get('n_prompt'),
        'n_gen': r.get('n_gen'),
        'avg_ts': round(r.get('avg_ts', 0.0), 2),
        'stddev_ts': round(r.get('stddev_ts', 0.0), 2),
        'samples_ts': [round(x, 2) for x in r.get('samples_ts', [])],
    } for r in rows]


def main():
    res = {'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'models': {}}
    model_files = [
        ('qwen3-8b-q4_k_m', MODELS / 'Qwen3-8B-Q4_K_M.gguf'),
        ('llama2-7b-q4_0', MODELS / 'llama-2-7b.Q4_0.gguf'),
    ]

    # 1. Start a single v0.10.0 --gpu --docker workspace (12 CPUs, 12 GiB RAM for 8B model + file cache)
    home = WORK / 'bx-gpu'; home.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, 'HOME': str(home), 'BOXCRANE_NO_AUTO_INIT': '1'}
    env.pop('BOXCRANE_DOCKER', None); env.pop('BOXCRANE_VM', None)
    sock = str(home / 'Library/Application Support/boxcrane/machines/gpuws/docker.sock')
    cli = {'HOME': str(WORK / 'cli-gpu'), 'PATH': '/usr/bin:/bin', 'DOCKER_HOST': f'unix://{sock}'}
    (WORK / 'cli-gpu').mkdir(parents=True, exist_ok=True)

    # Copy v0.10.0 GPU pack into home so bx finds it locally
    rt_gpu = home / 'Library/Application Support/boxcrane/runtime/gpu'
    if not rt_gpu.exists():
        rt_gpu.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['cp', '-Rc', str(BOX_OUT / 'gpu'), str(rt_gpu)], check=True)

    bx_cmd = K.boxcrane_cmd(BOX_OUT)
    print('Starting v0.10.0 --gpu --docker workspace (default native engine, NO BOXCRANE_DOCKER)...', flush=True)
    ws_ok = False
    try:
        K.quiet(*bx_cmd, 'start', 'gpuws', '--cpus', '12', '--memory', '12288', '--docker', '--gpu', env=env)
        if not K.sh(DOCKER, 'images', '-q', 'ubuntu:24.04', env=cli).strip():
            K.sh(DOCKER, 'pull', '-q', 'ubuntu:24.04', env=cli)

        # Copy arm64 Linux llama-bench + libvulkan.so.1 + GGUF models onto the 64 GiB ext4 disk (not tmpfs /tmp)
        K.sh(*bx_cmd, 'exec', 'gpuws', '--', 'sh', '-c', 'mkdir -p /home/agent/llama /home/agent/models', env=env)
        for fname in ('llama-bench', 'libvulkan.so.1'):
            with open(LINUX_LLAMA_DIR / fname, 'rb') as f:
                subprocess.run([*map(str, bx_cmd), 'exec', 'gpuws', '--', 'sh', '-c', f'cat > /home/agent/llama/{fname} && chmod +x /home/agent/llama/{fname}'],
                               input=f.read(), env=env, check=True)
        for _, mpath in model_files:
            print(f'Copying {mpath.name} into workspace ext4 disk...', flush=True)
            with open(mpath, 'rb') as f:
                subprocess.run([*map(str, bx_cmd), 'exec', 'gpuws', '--', 'sh', '-c', f'cat > /home/agent/models/{mpath.name}'],
                               input=f.read(), env=env, check=True)

        # Verify --gpus all sees Apple M6 Venus inside ubuntu:24.04 container
        devs = K.sh(DOCKER, 'run', '--rm', '--gpus', 'all', '-v', '/home/agent/llama:/llama:ro', '-e', 'LD_LIBRARY_PATH=/llama',
                    'ubuntu:24.04', '/llama/llama-bench', '--list-devices', env=cli)
        print('Container --gpus all devices:\n' + devs, flush=True)
        res['container_devices'] = devs.strip()

        # Measure cold docker run --rm --gpus all --list-devices startup (n=5, blocking waitpid)
        startup = [
            K.timed(lambda: K.exact(
                DOCKER, 'run', '--rm', '--gpus', 'all', '-v', '/home/agent/llama:/llama:ro', '-e', 'LD_LIBRARY_PATH=/llama',
                'ubuntu:24.04', '/llama/llama-bench', '--list-devices', env=cli,
            ))
            for _ in range(5)
        ]
        res['cold_gpu_container_init_ms'] = K.summary(startup)

        for label, mpath in model_files:
            mres = {'busy_before': K.gate(1.0)}
            # (1) Boxcrane container GPU (Vulkan Venus)
            print(f'[{label}] 1/4 Container GPU (--gpus all, -ngl 99 -fa 1 -p 512 -n 128 -r 5)...', flush=True)
            out1 = K.sh(DOCKER, 'run', '--rm', '--gpus', 'all', '-v', '/home/agent/llama:/llama:ro', '-v', '/home/agent/models:/models:ro',
                        '-e', 'LD_LIBRARY_PATH=/llama', 'ubuntu:24.04', '/llama/llama-bench',
                        '-m', f'/models/{mpath.name}', '-ngl', '99', '-fa', '1', '-p', '512', '-n', '128', '-r', '5', '-o', 'json',
                        env=cli, timeout=600)
            mres['container_gpu_vulkan'] = parse_bench_json(out1)
            print('  ->', mres['container_gpu_vulkan'], flush=True)

            # (2) Boxcrane container CPU-only (NO --gpus, -ngl 0, -t 12, -r 3 to keep runtime crisp)
            print(f'[{label}] 2/4 Container CPU-only (no --gpus, -ngl 0 -t 12 -p 512 -n 128 -r 3)...', flush=True)
            out2 = K.sh(DOCKER, 'run', '--rm', '-v', '/home/agent/llama:/llama:ro', '-v', '/home/agent/models:/models:ro',
                        '-e', 'LD_LIBRARY_PATH=/llama', 'ubuntu:24.04', '/llama/llama-bench',
                        '-m', f'/models/{mpath.name}', '-ngl', '0', '-t', '12', '-fa', '1', '-p', '512', '-n', '128', '-r', '3', '-o', 'json',
                        env=cli, timeout=600)
            mres['container_cpu_only'] = parse_bench_json(out2)
            print('  ->', mres['container_cpu_only'], flush=True)

            res['models'][label] = mres
            OUT.write_text(json.dumps(res, indent=2) + '\n')
        ws_ok = True
    finally:
        if ws_ok:
            K.quiet(*bx_cmd, 'stop', 'gpuws', env=env)
        else:
            K.sh(*bx_cmd, 'stop', 'gpuws', env=env, check=False)

    # (3) Native macOS Vulkan (same MoltenVK) & (4) Native macOS Metal — VM is stopped so 100% quiet M6!
    vk_env = {**os.environ, 'VK_DRIVER_FILES': str(MAC_MVK_ICD)}
    for label, mpath in model_files:
        K.gate(1.0)
        print(f'[{label}] 3/4 Native macOS Vulkan (MoltenVK, -dev Vulkan0 -ngl 99 -fa 1 -p 512 -n 128 -r 5)...', flush=True)
        out3 = K.sh(MAC_LLAMA, '-m', str(mpath), '-dev', 'Vulkan0', '-ngl', '99', '-fa', '1', '-p', '512', '-n', '128', '-r', '5', '-o', 'json',
                    env=vk_env, timeout=600)
        res['models'][label]['macos_vulkan_moltenvk'] = parse_bench_json(out3)
        print('  ->', res['models'][label]['macos_vulkan_moltenvk'], flush=True)

        K.gate(1.0)
        print(f'[{label}] 4/4 Native macOS Metal (-dev MTL0 -ngl 99 -fa 1 -p 512 -n 128 -r 5)...', flush=True)
        out4 = K.sh(MAC_LLAMA, '-m', str(mpath), '-dev', 'MTL0', '-ngl', '99', '-fa', '1', '-p', '512', '-n', '128', '-r', '5', '-o', 'json',
                    timeout=600)
        res['models'][label]['macos_metal'] = parse_bench_json(out4)
        print('  ->', res['models'][label]['macos_metal'], flush=True)
        OUT.write_text(json.dumps(res, indent=2) + '\n')

    print('=== GPU BENCHMARK COMPLETE ===', flush=True)


if __name__ == '__main__':
    main()
