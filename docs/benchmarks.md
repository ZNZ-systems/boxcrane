# Boxcrane benchmarks (v0.9.0)

Every Mac column below ran on **one quiet Apple M6 Mac mini** (12 cores, 24 GiB unified memory, macOS 27.2.1 `26B131`, Apple AP0512Z SSD checked at `6.44 GB/s` 1 GiB `F_FULLFSYNC`, AC power, `0.0 MB` swap delta, idle load `0.11–0.40` CPUs, `0` leaked `vmenet` interfaces, `0` failed runs, `0` bad bytes) on merged commit `5ea729d0` (`v0.9.0`, pure-Blood `Hypervisor.framework` VMM), with mirrored blocks and an A/A Boxcrane twin. Bare-metal Ubuntu Docker on a 32-thread Ryzen AI Max+ 395 workstation and [`tonychang04/bloodbox`](https://github.com/tonychang04/bloodbox) (cloud KVM Firecracker) are included as labeled cross-hardware references.

All scripts and raw data are in this repository:
- [Five-way Apple M6 suite, `bloodbox` parity & raw JSON](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/mac-5way)
- [4.29 GB checksummed throughput harness](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/tput)
- [Cold/warm start harness (`n=30`)](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/start)
- [7-run `git clean + pnpm install` CSV & script](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/git-pnpm)

## 1. Port-forward throughput & 64-byte RTT (4.29 GB × 10, every byte verified)

Single TCP stream through the path users touch (`vm --publish` with zero `--share`, `bx forward`, `docker -p`), checksummed inside the timed window. Bare M6 loopback ceiling (no VM) in the same rounds: **12.7–13.95 GB/s** (`0.18–0.21 CPU s/GB`, `9–14 µs` 64-byte RTT).

| Runtime (4 vCPU / 4 GiB, Apple M6) | Path | Mac → Guest (up) | Guest → Mac (down) | CPU s/GB (up / down) | 64B RTT p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane v0.9.0** *(HVF shared rings)* | `vm --publish` | **13,287 MB/s** *(13,218–13,315; 95–98%)* | **13,017–13,115 MB/s** *(94–96%)* | **0.30–0.31 / 0.32–0.33** | **17–18 µs / 22–25 µs** |
| **Boxcrane v0.9.0** *(HVF shared rings)* | `bx forward` | **12,737–12,852 MB/s** *(100–101%)* | **12,079–12,204 MB/s** *(94–95%)* | **0.31 / 0.33–0.34** | **18 µs / 23–24 µs** |
| OrbStack 2.3.2 | Docker `-p` | 11,825 MB/s *(93%)* | 10,955 MB/s *(85%)* | 0.32 / 0.35 | 38 µs / 45 µs |
| OrbStack 2.3.2 | Linux machine | 11,256 MB/s *(88%)* | 11,188 MB/s *(87%)* | 0.36 / 0.35 | 37 µs / 44 µs |
| Apple `container` 1.8.0 | `-p` | 5,363 MB/s *(42%)* | 3,653 MB/s *(29%)* | 0.60 / 0.83 | 52 µs / 61 µs |
| Colima 0.10.3 (VZ) | Docker `-p` | 636 MB/s *(5%)* | 766 MB/s *(6%)* | 8.15 / 7.02 | 141 µs / 154 µs |
| Docker Desktop 4.103.0 (VZ) | Docker `-p` | 469 MB/s *(4%)* | 431 MB/s *(3%)* | 10.64 / 13.85 | 118 µs / 151 µs |
| *Cross-hardware: Ryzen Ubuntu Docker 29.1.3* | *`docker-proxy` (8.59 GB)* | *12,824 MB/s* | *12,306 MB/s* | *0.26 / 0.26* | *13 µs / 15–28 µs* |

- **Up to 30.4× faster** and **42× less host CPU per GB** than Docker Desktop 4.103.0 (`13.12 GB/s` at `0.32 CPU s/GB` vs `0.43 GB/s` at `13.85 CPU s/GB`).
- **2× lower 64-byte RTT** than OrbStack 2.3.2 at both p50 and p95 (**17–18 / 22–25 µs** vs **37–38 / 44–45 µs**), and **+12–20% higher** verified bulk throughput in both directions.
- `bx exec` streaming (4.29 GB × 10): **4,842–4,853 MB/s up / 4,732–4,778 MB/s down**.
- 0.2 s TCP download stalls with the release kernel (`tcp_add_backlog` fix): **`0 / 1,121`** (`12 / 1,222` unpatched).
- Shared rings require macOS 27+ and up to 16 concurrent streams per VM; additional streams and macOS 15–26 fall back to vsock. A build running beside a never-ending `≥6 GB/s` stream slows up to `18%` (`0%` beside finite downloads or `≤1 GB/s` streams).

## 2. `git clean + warm pnpm install` (35 framework projects, ~374k files)

Using [NullVoxPopuli's benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) with matched Node.js 22.11.0, pnpm 10.2.1, and Git 2.53.0 across 7 warm runs (`12 vCPU / 8 GiB` on Apple M6):

| System | Filesystem | Git clean | pnpm install | Full cycle | vs Boxcrane |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane v0.9.0** (`5ea729d`, HVF) | 16 KB Linux ext4 (`data=ordered,data_err=abort`) | **1.19 s** | **5.63 s** | **6.83 s** | **1.00×** |
| Colima 0.10.3 (VZ) | ext4 Docker volume | 2.46 s | 6.67 s | 9.11 s | 1.33× slower |
| Apple `container` 1.8.0 | 4 KB Kata ext4 | 2.07 s | 8.27 s | 10.34 s | 1.51× slower |
| Ubuntu · Ryzen AI Max+ 395 *(bare metal, 32-thr)* | ext4 on 990 PRO NVMe | 2.86 s | 8.25 s | 11.10 s | 1.63× slower |
| Docker Desktop 4.103.0 (VZ) | ext4 Docker volume | 1.75 s | 9.87 s | 11.63 s | 1.70× slower |
| OrbStack 2.3.2 (Docker volume / machine) | btrfs (`nodatasum,nodatacow`) | 2.24 s | 9.79 s | 12.00 s | 1.76× slower |
| OrbStack 2.3.2 (Docker overlayfs) | overlayfs | 3.02 s | 11.70 s | 14.72 s | 2.16× slower |
| Native macOS 27.2.1 · M6 | FileVault APFS | 25.15 s | 20.16 s | 45.21 s | 6.62× slower |

*CPU tradeoff:* The v0.9.0 kernel’s guest halt-poll tuning cuts `git+pnpm` from `7.27 s` to `6.83 s` at `+9%` host CPU during `git+pnpm` (up to `2.8×` on synthetic 20–50 µs inter-CPU wake loops). Disable with `haltpoll.guest_halt_poll_ns=0`.

## 3. Startup, stop, `exec`, fork, and 60-second idle memory (4 vCPU / 4 GiB)

Because Boxcrane v0.9.0 unmaps guest RAM from `boxcrane-vm`’s page table once steady (`vm_remap`) so macOS does not double-count disk pages, we publish **both `phys_footprint` (macOS `footprint`, same method used for every competitor) AND real resident guest+host pages (`mincore`)** side by side:

| Metric | Boxcrane v0.9.0 (HVF) | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Ephemeral `alpine uname -m`** *(n=30)* | **19.16 / 19.49 ms** *(full VM)* | 52.2 / 66.7 ms *(container)* | 528.2 / 625.6 ms *(full VM)* | 113.8 ms *(ctr)* | 120.5 ms *(ctr)* |
| **Cold start (0 VMs → `exec true`)** | **86.91 / 95.48 ms** *(A/A 84.5)* | 419.8 / 443.6 ms | 745.7 / 802.2 ms | 7,445 ms | 1,561 ms |
| **Cold start w/ Docker → `docker run alpine`** | **272.81 / 340.29 ms** | 490.8 / 537.8 ms | — | 7,445 ms | 1,561 ms |
| **Full clean stop to 0 procs** | **87.97 ms** *(settled; dkr **78.81**)* | 1,631 ms | 261.0 ms | 2,120 ms | 10,259 ms |
| **Warm start existing → `exec`** | **44.25 / 50.17 ms** *(full VM)* | 139.1 ms *(mach)* / 54.2 *(ctr)* | 538.6 ms *(full VM)* | 102.0 ms *(ctr)* | 124.5 ms *(ctr)* |
| **Warm stop** | 43.93 ms *(A/A 42.31, full VM)* | 132.5 ms *(mach)* / **42.1 ms** *(ctr)* | 92.0 ms *(p95 3.2 s)* | 76.0 ms *(ctr)* | 79.1 ms *(ctr)* |
| **`exec true` (running guest, n=30)** | **2.86 ms** *(min 2.33)* | 10.26 ms *(dkr 11.43)* | 44.68 ms | 23.80 ms | 21.39 ms |
| **Live fork → `exec`** | **182.4 ms** *(`bx ws` **13.3 ms**)* | 185.2 ms *(stopped clone)* | — | — | — |
| **Idle RAM: 0 VMs running** | **0.0 MB / 0.0 MB real** *(0 procs)* | 177–186 MB | 17.3 MB *(5 daemons)* | 0.0 MB *(stopped)* | 1,302 MB *(0 ctrs)* |
| **Idle RAM: 1 Ubuntu VM (60 s)** | **96–98 MB `phys` / 97 MB real** *(lazy dkr 99)* | *(shared VM)* | 450 MB | — | — |
| **Idle RAM: active Docker + 1 container (60 s)** | **231–233 MB `phys` / 229 MB real** *(1 proc)* | 273–278 MB *(fresh)* / 400–404 *(warm)* | — | 903 MB | 1,320 MB *(11 procs)* |

## 4. Safe disk save cost & durability (Apple M6, quiet)

A workspace on its own root disk, 4 CPUs, one save every `0.3 s`, p50 of 12 saves:

| Operation | Boxcrane v0.9.0 (HVF, `F_BARRIERFSYNC`) | Apple VZ safe (`#97`, `F_FULLFSYNC`) | Apple VZ before `#97` *(lost if macOS crashed)* |
| --- | ---: | ---: | ---: |
| Save a small file (`write`, `fsync`, `rename`, dir `fsync`) | **5.7 ms** | 17.9 ms | 2.7 ms |
| One SQLite row, default settings (`DELETE`) | **5.1 ms** | 16.4 ms | 2.7 ms |
| One SQLite row, WAL (`synchronous=FULL`) | **3.6 ms** | 10.0 ms | 1.9 ms |
| `docker build` (safe mode) | **7.6 s** | 9.6 s | — |

Saving a small file in a workspace now and then takes about **5.7 ms** instead of 2.7 ms. In return, what was saved survives a crash of Linux, of Boxcrane, and of macOS. With Apple’s framework the same safety takes about **17.9 ms**. On our own HVF VM the last moments before a sudden power cut can be missing while older synced files stay intact; a stopped workspace and a finished named `boxcrane vm` survive both.

## 5. 10-Row `tonychang04/bloodbox` Parity Mirror (Cross-Hardware Reference)

Exact 10-row mirror of `tonychang04/bloodbox/scripts/bench.py` (`2 vCPU / 512 MiB`, `n=20`, persistent ext4 `/home/agent/bbdata` with `1,000,000`-byte integrity check on forked copy) on Apple M6 HVF vs `bloodbox`’s published 30-round cloud KVM Firecracker numbers (4 vCPU Linux server, different hardware & OS):

| Operation | Boxcrane v0.9.0 (M6 HVF, 2c / 512M) | `bloodbox` published (cloud KVM Firecracker) | Honest note |
| --- | ---: | ---: | --- |
| Create sandbox | **191.2 ms** *(p95 204.1)* | 1,000–1,200 ms *(ext4)* / 700–800 ms *(XFS)* | **3.7–6.3× faster** |
| `echo hi` | 6.6 ms *(CLI; `exec true` 2.86 ms)* | **2–3 ms** *(persistent HTTP API)* | **`bloodbox` wins** |
| `python3 -c 'print(6*7)'` | **13.1 ms** *(p95 13.9)* | 31–43 ms | **2.4–3.3× faster** |
| Write 1 MB file | 15.6 ms *(CLI + ext4 `sync`)* | **6–8 ms** *(HTTP PUT)* | **`bloodbox` wins** |
| Read 1 MB file | **3.6 ms** *(p95 3.9)* | — | Full read + stdout verify |
| Copy running sandbox (fork + boot + verify) | **156.9 ms** *(APFS fork 18.4 ms)* | 4,200–7,600 ms *(ext4)* / 1,500–2,200 ms *(XFS)* | **10–48× faster** |
| Delete sandbox | **91.3 ms** *(p95 93.1)* | — | Stop + disk removal |
| Stop vs Pause | **88.3 ms** *(clean ACPI shutdown)* | 1,400–2,900 ms *(RAM snapshot)* | Different semantic (no RAM snapshot) |
| Start vs Resume | 239.3 ms *(cold reboot)* / 44.3 ms *(warm)* | **80–190 ms** *(RAM+disk snapshot)* | **`bloodbox` wins** RAM-preserving resume |
| Idle 512 MiB sandbox RAM | **68.7 MB `phys` / 61.3 MB real + 0 MB server** | 61–69 MB PSS **+ 15–20 MB Rust / + 85–100 MB Blood server** | Zero server overhead |

## 6. CLI, TUI, Yard & MCP micro-benchmarks & honest tradeoffs

- `boxcrane status --json` (live Linux `/proc` telemetry): **3.27 ms** (vs `29.5 ms` bare-metal `docker ps --json`).
- `boxcrane mcp`: **3.41 MB** peak RSS, **855k** pipelined JSON-RPC pings/s, **0.11 ms** quick-lane ping while slow probes run concurrently.
- Live TUI & the Yard: **17.8–25.1 µs** frame time across 200 workspaces / 20K log lines.
- Binary sizes: `boxcrane`/`bx` **4.2 MB** (hardlinked), `boxcrane-vm` **1.4 MB** signed Mach-O, `ramdisk` **506 KB** arm64 Linux PID 1, `kernel` **13.8 MB** 16 KB Linux 6.18.71. **0** background daemons when stopped.
- **Honest tradeoffs:** On macOS 27+, HVF virtio devices run in `boxcrane-vm` with user rights rather than Apple’s XPC sandbox (`BOXCRANE_VM=vz` restores Apple’s sandbox); stopping a lone VM milliseconds after cold start waits ~98 ms for macOS `vmnet` teardown so zero interfaces leak (`88 ms` settled); first Docker command after 40 s idle trim adds `10–14 ms`; OrbStack’s warm Docker container-only stop (`42.1 ms`) edges Boxcrane’s warm full-VM stop (`42.3–43.9 ms`) by ~1.8 ms.
