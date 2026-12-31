# Boxcrane v0.10.0 Benchmarks (Apple M6)

Measured on **one quiet Apple M6 Mac mini** (12 cores, 24 GiB unified memory, macOS 27.2.1 `26B131`, AC power, `vmenet=0`, zero competing apps or VMs) on 31 December 2026.

Every CLI and cold-start timer uses `os.posix_spawn` + blocking `os.waitpid(pid, 0)` identically for **Boxcrane v0.10.0** (default native Blood container engine, zero `BOXCRANE_DOCKER` env var) and **Kiri 0.3.4** (`vz` and `hvf`), calling the exact same official Docker CLI (`29.10.2`) and `docker-buildx` (`v0.39.1`) binaries over each runtime's Unix `docker.sock`.

## Files

- [`kiri-vs-v010.json`](kiri-vs-v010.json) — exact-timer warm API & CLI (`n=40`, 2 mirrored blocks), paused (`0.25 s`), cold starts (`n=15` alternating rounds), 60 s idle `phys_footprint`, and legacy `POST /build` (`n=5`).
- [`buildx-vs-kiri.json`](buildx-vs-kiri.json) — real BuildKit (`docker buildx build --load`, `buildx v0.39.1`, `n=5`).
- [`ports-boxcrane-docker-p.json`](ports-boxcrane-docker-p.json), [`ports-hvf.json`](ports-hvf.json), [`ports-vz.json`](ports-vz.json) — 4.29 GB × 10 byte-verified TCP streams each way + 64-byte RTT (`5 × 2,000`). Note: all three runs recorded `idle_load_cpus` of `0.63–0.82` across 12 cores (`5–7%` host load, above `benchmarks/tput/bench.py`'s `0.5` warning print) with an identical in-run bare-loopback control ceiling (`12.5–12.7 GB/s`).
- [`gpu-bench.json`](gpu-bench.json) — `Qwen3-8B-Q4_K_M.gguf` and `llama-2-7b.Q4_0.gguf` (`-p 512 -n 128 -fa 1 -r 5`) across Boxcrane `docker run --rm --gpus all` (Vulkan Venus), CPU-only container (`-ngl 0`), native macOS Vulkan (same MoltenVK), and native macOS Metal (`MTL0`).
- [`harness.py`](harness.py), [`api.py`](api.py), [`bench_kiri_vs_v010.py`](bench_kiri_vs_v010.py), [`bench_ports_v010.py`](bench_ports_v010.py), [`bench_gpu_v010.py`](bench_gpu_v010.py) — self-contained measurement harness and scripts (`DOCKER_BIN`, `DOCKER_CLI_PLUGINS`, `BOXCRANE_OUT`, `KIRI_APP`, `MAC_LLAMA_BENCH`, `MAC_MVK_ICD`, `LINUX_LLAMA_DIR`, `MODELS_DIR` override tool paths).

## Why the earlier Kiri baseline inflated short CLI rows

`subprocess.run(..., timeout=180)` in Python polls `waitpid` with exponentially growing sleeps (`1, 3, 7, 15, 31, 63 ms…`), inflating 8–10 ms CLI runs to ~18 ms and 45–85 ms runs to ~88 ms for both runtimes. All rows in `kiri-vs-v010.json` re-measured both Kiri 0.3.4 and Boxcrane v0.10.0 with a blocking `waitpid` timer.
