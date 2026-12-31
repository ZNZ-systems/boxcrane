# Boxcrane benchmarks (v0.10.0)

Every Mac column below ran on **one quiet Apple M6 Mac mini** (12 cores, 24 GiB unified memory, macOS 27.2.1 `26B131`, Apple AP0512Z SSD checked at `6.44 GB/s` 1 GiB `F_FULLFSYNC`, AC power, `0` leaked `vmenet` interfaces, `0` failed runs, `0` bad bytes). Boxcrane v0.10.0 was measured with pure defaults (**pure-Blood HVF VMM**, **native Blood container engine & BuildKit**, **zero `BOXCRANE_DOCKER` or `BOXCRANE_VM` env vars**), using an exact blocking `waitpid` timer for every CLI and cold-start row. Bare-metal Ubuntu Docker on a 32-thread Ryzen AI Max+ 395 workstation and [`tonychang04/bloodbox`](https://github.com/tonychang04/bloodbox) (cloud KVM Firecracker) are included as labeled cross-hardware references.

All scripts and raw data are in this repository:
- [v0.10.0 Kiri 0.3.4 exact-timer head-to-head, BuildKit, `-p` ports & Apple Silicon GPU raw JSON](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/v0.10.0)
- [Five-way Apple M6 suite, `bloodbox` parity & raw JSON](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/mac-5way)
- [4.29 GB checksummed throughput harness](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/tput)
- [Cold/warm start harness (`n=30`)](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/start)
- [7-run `git clean + pnpm install` CSV & script](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/git-pnpm)

## 1. Native container engine: Boxcrane v0.10.0 vs Kiri 0.3.4 (exact `waitpid` timer)

Same quiet Apple M6 (4 vCPU / 4 GiB), same official Docker CLI (`29.10.2`) and `buildx` (`v0.39.1`), mirrored blocks (`n=40` API/CLI, `n=25–40` paused `0.25 s`, `n=15` cold rounds, `n=5` builds, `n=10` 4.29 GB streams, `60 s` idle `phys_footprint`). Both runtimes run through their Mac `docker.sock` with zero helper wrapper:

| Metric (Apple M6 · 4 vCPU / 4 GiB) | Boxcrane v0.10.0 (default) | Kiri 0.3.4 (`vz`) | Kiri 0.3.4 (`hvf`) | Boxcrane vs Kiri |
| --- | ---: | ---: | ---: | ---: |
| Docker API `run --network none` (b2b, p50 / p95) | **0.42 / 0.70 ms** | 1.15 / 1.38 ms | 1.16 / 1.29 ms | **2.7–2.8× faster** |
| Docker API `run` default bridge (b2b, p50 / p95) | **0.44 / 1.16 ms** | 44.15 / 60.33 ms | 43.63 / 63.62 ms | **99–100× faster** |
| Docker API `run` bridge (paused 0.25 s, p50 / p95) | **2.55 / 3.24 ms** | 10.76 / 11.59 ms | 10.71 / 11.61 ms | **4.2× faster** |
| Docker API `exec` (p50 / p95) | **0.26 / 0.37 ms** | 0.42 / 0.48 ms | 0.44 / 0.50 ms | **1.6–1.7× faster** |
| CLI `docker run --network none` (b2b) | **8.89 ms** | 10.02 ms | 9.95 ms | **1.12× faster** *(7 ms Go CLI floor)* |
| CLI `docker run` default bridge (b2b) | **8.93 ms** | 51.77 ms | 51.79 ms | **5.8× faster** |
| CLI `docker run` bridge (paused 0.25 s) | **34.01 ms** | 37.20 ms | 37.30 ms | **1.10× faster** *(30 ms cold Go CLI)* |
| CLI `docker exec` | **8.36 ms** | 8.37 ms | 8.38 ms | **at 7 ms Go CLI floor** |
| Cold start → first `docker run` (p50 / max) | **84.1 / 87.1 ms** | 320.1 / 329.0 ms *(asleep)* | 145.0 / 148.5 ms *(asleep)* | **1.7–3.8× faster** |
| Cold start from 0 daemons → first `docker run` | **84.1 ms** | 329.0 ms | 146.9 ms | **1.7–3.9× faster** |
| `docker buildx build` 1 `RUN` (`--no-cache`) | **67.4 ms** | 334.2 ms | 340.7 ms | **5.0–5.1× faster** |
| `docker buildx build` 20 `RUN` (`--no-cache`) | **82.2 ms** | 740.2 ms | 715.0 ms | **8.7–9.0× faster** |
| `docker buildx build` 20 `COPY` (`--no-cache`) | **70.5 ms** | 514.0 ms | 493.4 ms | **7.0–7.3× faster** |
| `docker buildx build` all cached | **65.4 ms** | 322.1 ms | 321.3 ms | **4.9× faster** |
| Legacy `POST /build`: 1 `RUN` / 20 `RUN` / 20 `COPY` / cached | **12.3 / 29.1 / 17.8 / 14.4 ms** | 278.6 / 645.6 / 426.4 / 250.7 ms | 265.4 / 602.9 / 420.0 / 265.5 ms | **17–24× faster** |
| Published `-p` port, Mac → container (4.29 GB × 10) | **12,660 MB/s** *(101% ceil)* | 7,630 MB/s *(60%)* | 2,056 MB/s *(16%)* | **1.7–6.2× faster** |
| Published `-p` port, container → Mac (4.29 GB × 10) | **11,847 MB/s** *(93% ceil)* | 9,269 MB/s *(73%)* | 3,113 MB/s *(23%)* | **1.3–3.8× faster** |
| Published `-p` 64-byte RTT (p50 / p95) | **19 / 26 µs** | 52 / 62 µs | 65 / 73 µs | **2.7–3.4× lower RTT** |
| Idle RAM: 0 VMs / stopped | **0.0 MB** *(0 procs)* | 12.0 MB | 35.0 MB | **true 0 MB** |
| Idle RAM: 1 idle Ubuntu container (60 s `phys_footprint`) | **119.0 MB** *(1 proc, 0 VZ)* | 193.0 MB *(2 procs)* | 214.0 MB *(1 proc)* | **74–95 MB leaner** |

*Note on CLI floor:* Standard macOS `docker --version` (opening no socket at all) takes ~7 ms warm and ~30 ms after a 0.25 s pause on cold cores; Boxcrane's native container engine adds `< 2 ms` warm and `~4 ms` paused on top. *Note on `mincore()` real pages:* On the same build (`v0.10.0`), 1 idle Ubuntu container uses `105–112 MB` resident guest+host pages (`mincore`) and `112–119 MB` `phys_footprint`, with `0 MB` when stopped.

## 2. Real Apple Silicon Vulkan GPU (`docker run --rm --gpus all`)

Measured on the same quiet Apple M6 (`12 vCPU / 12 GiB` `--gpu --docker` workspace, unmodified `ubuntu:24.04` containers, same `llama.cpp` commit `4a146316`, `-p 512 -n 128 -fa 1 -r 5`, `-r 3` for CPU-only):

| Model & phase | Boxcrane `docker run --gpus all` | Native macOS Vulkan *(same MoltenVK)* | % of host Vulkan | Native macOS Metal *(MTL4)* | Container CPU-only *(12c)* |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Qwen3-8B Q4_K_M** · prompt (`pp512`) | **280.58 tok/s** *(±0.48)* | 281.15 tok/s *(±0.35)* | **99.8%** | 859.15 tok/s | 115.26 tok/s *(2.43× slower)* |
| **Qwen3-8B Q4_K_M** · generation (`tg128`) | **27.42 tok/s** *(±0.13)* | 28.05 tok/s *(±0.06)* | **97.8%** *(91.5% Metal)* | 29.96 tok/s | 22.07 tok/s |
| **Llama-2-7B Q4_0** · prompt (`pp512`) | **348.47 tok/s** *(±0.51)* | 349.67 tok/s *(±0.15)* | **99.7%** | 1,015.98 tok/s | 158.60 tok/s *(2.20× slower)* |
| **Llama-2-7B Q4_0** · generation (`tg128`) | **34.53 tok/s** *(±0.07)* | 35.34 tok/s *(±0.09)* | **97.7%** *(96.6% Metal)* | 35.73 tok/s | 26.66 tok/s |

- **Correctness inside unmodified `ubuntu:24.04` containers:** **`29,184 / 29,184`** `llama.cpp` `test-backend-ops` passed (`0` failures) on both MoltenVK (with patch `0005` hiding `bufferDeviceAddress`) and KosmicKrisp (`Mesa 26.3.3`); `1,000,000` guest compute-shader rounds (`0` wrong); `34 / 34` sandbox escape attempts blocked with `EPERM`.
- **Vulkan device enumeration latency (`docker run --rm --gpus all ... --list-devices`, `n=5`):** **`28.8 ms`** p50 (`28.2–30.8 ms`). First logical device + Metal pipeline compile in a fresh worker takes ~252 ms (MoltenVK).
- **Honest gap vs native Metal 4:** Metal 4 exposes Apple M6's matrix tensor units (`MTLTensor` / `matmul2d`), making native Metal prompt prefill ~3× faster than Vulkan today (`859–1,016` vs `281–350 tok/s`). Neither macOS Vulkan driver exposes `VK_KHR_cooperative_matrix` yet. Token generation is memory-bandwidth-bound and reaches **91.5–96.6%** of native Metal.
- **Zero non-GPU regression:** Default `kernel` is bit-for-bit identical (`1e8fa019…`), zero GPU libraries load into `boxcrane-vm`, zero GPU processes run, and non-GPU `boxcrane vm` boot delta over 3,000 alternating boots is `+0.019 ms`.

## 3. Port-forward throughput & 64-byte RTT (4.29 GB × 10, every byte verified)

Single TCP stream through the path users touch (`vm --publish`, `docker run -p`, `bx forward`), checksummed inside the timed window. Bare M6 loopback ceiling (no VM) in the same rounds: **12.6–13.95 GB/s** (`0.18–0.23 CPU s/GB`, `9–14 µs` 64-byte RTT).

| Runtime (4 vCPU / 4 GiB, Apple M6) | Path | Mac → Guest (up) | Guest → Mac (down) | CPU s/GB (up / down) | 64B RTT p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane v0.10.0** *(HVF shared rings)* | `vm --publish` | **13,222 MB/s** *(104%)* | **12,785 MB/s** *(95%)* | **0.33 / 0.36** | **17 µs / 25 µs** |
| **Boxcrane v0.10.0** *(HVF shared rings)* | `docker run -p` | **12,660 MB/s** *(101%)* | **11,847 MB/s** *(93%)* | **0.35 / 0.37** | **19 µs / 26 µs** |
| **Boxcrane v0.9.0** *(HVF shared rings)* | `bx forward` | **12,737–12,852 MB/s** | **12,079–12,204 MB/s** | **0.31 / 0.33–0.34** | **18 µs / 23–24 µs** |
| OrbStack 2.3.2 | Docker `-p` | 11,825 MB/s *(93%)* | 10,955 MB/s *(85%)* | 0.32 / 0.35 | 38 µs / 45 µs |
| Kiri 0.3.4 (`vz`) | Docker `-p` | 7,630 MB/s *(60%)* | 9,269 MB/s *(73%)* | 0.54 / 0.44 | 52 µs / 62 µs |
| Apple `container` 1.8.0 | `-p` | 5,363 MB/s *(42%)* | 3,653 MB/s *(29%)* | 0.60 / 0.83 | 52 µs / 61 µs |
| Kiri 0.3.4 (`hvf`) | Docker `-p` | 2,056 MB/s *(16%)* | 3,113 MB/s *(23%)* | 1.49 / 0.90 | 65 µs / 73 µs |
| Colima 0.10.3 (VZ) | Docker `-p` | 636 MB/s *(5%)* | 766 MB/s *(6%)* | 8.15 / 7.02 | 141 µs / 154 µs |
| Docker Desktop 4.103.0 (VZ) | Docker `-p` | 469 MB/s *(4%)* | 431 MB/s *(3%)* | 10.64 / 13.85 | 118 µs / 151 µs |
| *Cross-hardware: Ryzen Ubuntu Docker 29.1.3* | *`docker-proxy` (8.59 GB)* | *12,824 MB/s* | *12,306 MB/s* | *0.26 / 0.26* | *13 µs / 15–28 µs* |

- **Up to 28–30× faster** and **30–42× less host CPU per GB** than Docker Desktop 4.103.0.
- **2× lower 64-byte RTT** than OrbStack 2.3.2 (**17–19 / 25–26 µs** vs **37–38 / 44–45 µs**) and **2.7–3.4× lower RTT** than Kiri 0.3.4 (**52–65 / 62–73 µs**).
- 0.2 s TCP download stalls with the release kernel (`tcp_add_backlog` fix): **`0 / 1,121`** (`12 / 1,222` unpatched).
- Shared rings require macOS 27+ and up to 16 concurrent streams per VM; additional streams and macOS 15–26 fall back to vsock. A build running beside a never-ending `≥6 GB/s` stream slows up to `18%` (`0%` beside finite downloads or `≤1 GB/s` streams).

## 4. `git clean + warm pnpm install` (35 framework projects, ~374k files)

Using [NullVoxPopuli's benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) with matched Node.js 22.11.0, pnpm 10.2.1, and Git 2.53.0 across 7 warm runs (`12 vCPU / 8 GiB` on Apple M6):

| System | Filesystem | Git clean | pnpm install | Full cycle | vs Boxcrane |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane** (HVF, unchanged kernel `1e8fa019`) | 16 KB Linux ext4 (`data=ordered,data_err=abort`) | **1.19 s** | **5.63 s** | **6.83 s** | **1.00×** |
| Colima 0.10.3 (VZ) | ext4 Docker volume | 2.46 s | 6.67 s | 9.11 s | 1.33× slower |
| Apple `container` 1.8.0 | 4 KB Kata ext4 | 2.07 s | 8.27 s | 10.34 s | 1.51× slower |
| Ubuntu · Ryzen AI Max+ 395 *(bare metal, 32-thr)* | ext4 on 990 PRO NVMe | 2.86 s | 8.25 s | 11.10 s | 1.63× slower |
| Docker Desktop 4.103.0 (VZ) | ext4 Docker volume | 1.75 s | 9.87 s | 11.63 s | 1.70× slower |
| OrbStack 2.3.2 (Docker volume / machine) | btrfs (`nodatasum,nodatacow`) | 2.24 s | 9.79 s | 12.00 s | 1.76× slower |
| OrbStack 2.3.2 (Docker overlayfs) | overlayfs | 3.02 s | 11.70 s | 14.72 s | 2.16× slower |
| Native macOS 27.2.1 · M6 | FileVault APFS | 25.15 s | 20.16 s | 45.21 s | 6.62× slower |

*CPU tradeoff:* Guest halt-poll tuning cuts `git+pnpm` from `7.27 s` to `6.83 s` at `+9%` host CPU during `git+pnpm` (up to `2.8×` on synthetic 20–50 µs inter-CPU wake loops). Disable with `haltpoll.guest_halt_poll_ns=0`.

## 5. Startup, stop, `exec`, fork, and 60-second idle memory (4 vCPU / 4 GiB)

| Metric | Boxcrane v0.10.0 (HVF) | Kiri 0.3.4 (`vz` / `hvf`) | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Ephemeral `alpine true` / `uname -m`** | **14.9 ms** *(p95 15.2, full VM)* | — | 52.2 ms *(ctr)* | 528.2 ms *(full VM)* | 113.8 ms *(ctr)* | 120.5 ms *(ctr)* |
| **Cold start (0 VMs → `exec true`)** | **73.3 ms** *(max 74.4)* | — | 419.8 ms | 745.7 ms | 7,445 ms | 1,561 ms |
| **Cold start w/ Docker → `docker run alpine`** | **84.1 ms** *(max 87.1)* | 320.1 / 145.0 ms | 490.8 ms | — | 7,445 ms | 1,561 ms |
| **`exec true` (running guest)** | **1.76 ms** *(`docker` API **0.26 ms**)* | `docker` API 0.42 / 0.44 ms | 10.26 ms *(dkr 11.43)* | 44.68 ms | 23.80 ms | 21.39 ms |
| **Full clean stop to 0 procs** | **79–88 ms** | — | 1,631 ms | 261.0 ms | 2,120 ms | 10,259 ms |
| **Live fork → `exec`** | **182.4 ms** *(`bx ws` **13.3 ms**)* | — | 185.2 ms *(stopped clone)* | — | — | — |
| **Idle RAM: 0 VMs running** | **0.0 MB** *(0 procs)* | 12.0 / 35.0 MB | 177–186 MB | 17.3 MB *(5 daemons)* | 0.0 MB *(stopped)* | 1,302 MB *(0 ctrs)* |
| **Idle RAM: 1 Ubuntu VM (60 s)** | **103 MB** *(no Docker)* | — | *(shared VM)* | 450 MB | — | — |
| **Idle RAM: Docker + 1 idle container (60 s)** | **119 MB** *(105–112 real, 1 proc)* | 193 / 214 MB | 273–278 *(fresh)* / 400–404 | — | 903 MB | 1,320 MB *(11 procs)* |

*Paused note:* `boxcrane vm -- true` runs in **14.9 ms** back-to-back (`p95 15.2 ms`, `max 15.35 ms`) and **45.95 ms** after a 0.25 s pause (macOS schedules cold launches onto Efficiency cores).

## 6. Safe disk save cost & durability (Apple M6, quiet)

A workspace on its own root disk, 4 CPUs, one save every `0.3 s`, p50 of 12 saves:

| Operation | Boxcrane HVF (`F_BARRIERFSYNC`) | Apple VZ safe (`#97`, `F_FULLFSYNC`) | Apple VZ before `#97` *(lost if macOS crashed)* |
| --- | ---: | ---: | ---: |
| Save a small file (`write`, `fsync`, `rename`, dir `fsync`) | **5.7 ms** | 17.9 ms | 2.7 ms |
| One SQLite row, default settings (`DELETE`) | **5.1 ms** | 16.4 ms | 2.7 ms |
| One SQLite row, WAL (`synchronous=FULL`) | **3.6 ms** | 10.0 ms | 1.9 ms |
| `docker build` (Moby safe mode) | **7.6 s** | 9.6 s | — |

Saving a small file in a workspace now and then takes about **5.7 ms** instead of 2.7 ms. In return, what was saved survives a crash of Linux, of Boxcrane, and of macOS. With Apple’s framework the same safety takes about **17.9 ms**. On our own HVF VM the last moments before a sudden power cut can be missing while older synced files stay intact; a stopped workspace and a finished named `boxcrane vm` survive both.

## 7. 10-Row `tonychang04/bloodbox` Parity Mirror & Micro-benchmarks

Exact 10-row mirror of `tonychang04/bloodbox/scripts/bench.py` (`2 vCPU / 512 MiB`, `n=20`, persistent ext4 `/home/agent/bbdata` with `1,000,000`-byte integrity check on forked copy) on Apple M6 HVF vs `bloodbox`’s published 30-round cloud KVM Firecracker numbers (4 vCPU Linux server, different hardware & OS):

| Operation | Boxcrane (M6 HVF, 2c / 512M) | `bloodbox` published (cloud KVM Firecracker) | Honest note |
| --- | ---: | ---: | --- |
| Create sandbox | **191.2 ms** *(p95 204.1)* | 1,000–1,200 ms *(ext4)* / 700–800 ms *(XFS)* | **3.7–6.3× faster** |
| `echo hi` | 6.6 ms *(CLI; `bx exec` 1.76 ms)* | **2–3 ms** *(persistent HTTP API)* | **`bloodbox` wins CLI** |
| `python3 -c 'print(6*7)'` | **13.1 ms** *(p95 13.9)* | 31–43 ms | **2.4–3.3× faster** |
| Write 1 MB file | 15.6 ms *(CLI + ext4 `sync`)* | **6–8 ms** *(HTTP PUT)* | **`bloodbox` wins** |
| Read 1 MB file | **3.6 ms** *(p95 3.9)* | — | Full read + stdout verify |
| Copy running sandbox (fork + boot + verify) | **156.9 ms** *(APFS fork 18.4 ms)* | 4,200–7,600 ms *(ext4)* / 1,500–2,200 ms *(XFS)* | **10–48× faster** |
| Delete sandbox | **91.3 ms** *(p95 93.1)* | — | Stop + disk removal |
| Stop vs Pause | **88.3 ms** *(clean ACPI shutdown)* | 1,400–2,900 ms *(RAM snapshot)* | Different semantic (no RAM snapshot) |
| Start vs Resume | 239.3 ms *(cold reboot)* / 44.3 ms *(warm)* | **80–190 ms** *(RAM+disk snapshot)* | **`bloodbox` wins** RAM-preserving resume |
| Idle 512 MiB sandbox RAM | **68.7 MB `phys` / 61.3 MB real + 0 MB server** | 61–69 MB PSS **+ 15–20 MB Rust / + 85–100 MB Blood server** | Zero server overhead |

- `boxcrane ps --json`: **< 4 ms** (vs `29.5 ms` bare-metal `docker ps --json`); `boxcrane status --json`: live `/proc` metrics with a 250 ms CPU% sampling window; `boxcrane mcp`: **3.41 MB** RSS, **855k** pings/s, **0.11 ms** quick lane; TUI & Yard: **17.8–25.1 µs** frame time.
- **Honest tradeoffs:** On macOS 27+, HVF virtio devices run in `boxcrane-vm` with user rights (`BOXCRANE_VM=vz` restores Apple’s XPC sandbox); GPU shaders reach Apple’s macOS graphics driver even through the sandboxed `boxcrane-gpu` worker; native container engine refuses `--pid`, `--ipc`, `--uts`, `--device`, `export`, `diff`, multi-platform builds, and `--push`/`--output` by name (`BOXCRANE_DOCKER=moby` restores full Moby); GPU memory is not counted in `docker run -m`.
