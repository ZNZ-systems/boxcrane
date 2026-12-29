# Five-Way Apple Silicon Benchmark Suite (v0.9.0)

Same-hardware comparison of **Boxcrane v0.9.0** (`5ea729d0878ef66250d4917b20d8079d8ff1ae76`, pure-Blood `Hypervisor.framework` VMM), **OrbStack 2.3.2**, **Apple `container` 1.8.0**, **Colima 0.10.3 (VZ)**, and **Docker Desktop 4.103.0** on one quiet Apple M6 Mac mini—plus labeled cross-hardware references against **bare-metal Ryzen Ubuntu Docker 29.1.3** and **[`tonychang04/bloodbox`](https://github.com/tonychang04/bloodbox)** (cloud KVM Firecracker microVMs).

- **5-way Mac harness:** [bench_5way_mac.py](bench_5way_mac.py) (drives [../tput/bench.py](../tput/bench.py) and [../git-pnpm/run.sh](../git-pnpm/run.sh))
- **10-row `bloodbox` parity mirror:** [bench_bloodbox_mirror.py](bench_bloodbox_mirror.py)
- **Raw measurements:** [results.json](results.json)

## Hardware & Measurement Conditions

| Field | Value |
| --- | --- |
| Mac | Apple M6, 12 cores, 24 GiB unified memory, macOS 27.2.1 (`26B131`), Apple AP0512Z SSD (`6.44 GB/s` 1 GiB `F_FULLFSYNC` pre-run check), AC power |
| Quiet gate | No other VMs or background apps; idle load `0.11–0.40` CPUs; `0.0 MB` swap delta; `0` leaked `vmenet` interfaces; `0` failed runs; `0` corrupted bytes |
| VM sizing | `4 vCPU / 4096 MiB` for lifecycle, throughput, and idle memory; `12 vCPU / 8192 MiB` for 7-run `git+pnpm`; `2 vCPU / 512 MiB` for the 10-row `bloodbox` parity mirror |
| Boxcrane v0.9.0 | Commit `5ea729d0878ef66250d4917b20d8079d8ff1ae76` (tree `3f52ca55…`), pure-Blood `Hypervisor.framework` (`hv/`) default on macOS 27+, 16 KB Linux `6.18.71` (`kernel` SHA-256 `1e8fa0191a190399…`, `ubuntu.img.zst` `f726d11304099785…`) |
| Competitors | OrbStack `2.3.2` (`ca8ac8b6`), Apple `container 1.8.0` (4 KB Kata), Colima `0.10.3` (VZ), Docker Desktop `4.103.0` (`29.10.2`, `7.0.14-linuxkit`) |
| VMM / XPC check | PID-diff confirmed `0` `com.apple.Virtualization.VirtualMachine` XPC processes for Boxcrane v0.9.0 (macOS 27+ HVF default) and OrbStack `2.3.2`; Apple `container`, Colima, Docker Desktop, and `BOXCRANE_VM=vz` use Apple’s XPC VMM. |

## 1. Port-Forward Throughput & 64-Byte RTT (4.29 GB × 10, every byte checked)

Measured with [../tput/bench.py](../tput/bench.py) over the path users touch (`vm --publish` with zero `--share`, `bx forward`, `docker -p`), checksummed inside the timed window. Bare M6 loopback ceiling (no VM) in the same rounds: **12.7–13.95 GB/s** (`0.18–0.21 CPU s/GB`, `9–14 µs` 64-byte RTT).

| Runtime (Apple M6 · 4 vCPU / 4 GiB) | Path | Mac → Guest (up) | Guest → Mac (down) | CPU s/GB (up / down) | 64B RTT p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane v0.9.0** *(HVF shared rings)* | `vm --publish` | **13,287 MB/s** *(13,218–13,315; 95–98%)* | **13,017–13,115 MB/s** *(94–96%)* | **0.30–0.31 / 0.32–0.33** | **17–18 µs / 22–25 µs** |
| **Boxcrane v0.9.0** *(HVF shared rings)* | `bx forward` | **12,737–12,852 MB/s** *(100–101%)* | **12,079–12,204 MB/s** *(94–95%)* | **0.31 / 0.33–0.34** | **18 µs / 23–24 µs** |
| OrbStack 2.3.2 | Docker `-p` | 11,825 MB/s *(93%)* | 10,955 MB/s *(85%)* | 0.32 / 0.35 | 38 µs / 45 µs |
| OrbStack 2.3.2 | Linux machine | 11,256 MB/s *(88%)* | 11,188 MB/s *(87%)* | 0.36 / 0.35 | 37 µs / 44 µs |
| Apple `container` 1.8.0 | `-p` | 5,363 MB/s *(42%)* | 3,653 MB/s *(29%)* | 0.60 / 0.83 | 52 µs / 61 µs |
| Colima 0.10.3 (VZ) | Docker `-p` | 636 MB/s *(5%)* | 766 MB/s *(6%)* | 8.15 / 7.02 | 141 µs / 154 µs |
| Docker Desktop 4.103.0 (VZ) | Docker `-p` | 469 MB/s *(4%)* | 431 MB/s *(3%)* | 10.64 / 13.85 | 118 µs / 151 µs |
| *Cross-hardware: Ryzen Ubuntu Docker 29.1.3* | *`docker-proxy` (8.59 GB)* | *12,824 MB/s* | *12,306 MB/s* | *0.26 / 0.26* | *13 µs / 15–28 µs* |

- `bx exec` streaming (4.29 GB × 10, M6 pipe ceiling `10.7 GB/s`): **4,842–4,853 MB/s up / 4,732–4,778 MB/s down**.
- 0.2 s TCP download stalls with the release kernel (`tcp_add_backlog` fix): **`0 / 1,121`** (`12 / 1,222` unpatched).
- Shared rings require macOS 27+ and support up to 16 concurrent streams per VM (`2 MB` pinned guest memory per stream); additional streams and macOS 15–26 fall back cleanly to vsock. A build running concurrently beside a never-ending `≥6 GB/s` stream slows up to `18%` (`0%` beside finite downloads or `≤1 GB/s` streams).

## 2. Lifecycle Latency (Apple M6, quiet, 4 vCPU / 4 GiB)

| Metric | Boxcrane v0.9.0 (HVF) | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Ephemeral `alpine uname -m`** *(n=30)* | **19.16 / 19.49 ms** *(full VM!)* | 52.2 / 66.7 ms *(container)* | 528.2 / 625.6 ms *(full VM)* | 113.8 / 125.4 ms *(container)* | 120.5 / 131.9 ms *(container)* |
| **Cold start from 0 VMs → `exec true`** *(p50 / p95)* | **86.91 / 95.48 ms** *(A/A 84.5; n=30)* | 419.8 / 443.6 ms *(n=30)* | 745.7 / 802.2 ms *(n=30)* | 7,445 ms *(n=10)* | 1,561 ms *(n=5)* |
| **Cold start w/ Docker → `docker run alpine`** | **272.81 / 340.29 ms** *(n=30)* | 490.8 / 537.8 ms *(n=30)* | — | 7,445 ms *(n=10)* | 1,561 ms *(n=5)* |
| **Full clean stop to 0 processes** | **87.97 ms** *(settled 3 s; Docker **78.81 ms**)* | 1,631 / 1,831 ms | 261.0 / 392.4 ms | 2,120 ms *(n=10)* | 10,259 ms *(n=5)* |
| **Warm start existing → `exec true`** *(n=30)* | **44.25 / 50.17 ms** *(full VM!)* | 139.1 ms *(mach)* / 54.2 ms *(dkr ctr)* | 538.6 / 638.5 ms *(full VM)* | 102.0 / 111.8 ms *(ctr)* | 124.5 / 136.7 ms *(ctr)* |
| **Warm stop** *(n=30)* | 43.93 ms *(A/A 42.31 ms, full VM)* | 132.5 ms *(mach)* / **42.1 ms** *(dkr ctr)* | 92.0 / 3,211 ms | 76.0 / 126.1 ms | 79.1 / 84.5 ms |
| **`exec true` inside running guest** *(n=30)* | **2.86 ms** *(min 2.33)* | 10.26 ms *(dkr 11.43)* | 44.68 ms | 23.80 ms | 21.39 ms |
| **Live fork / clone → `exec true`** *(n=10)* | **182.4 ms** *(live VM; stopped 168.2; `bx ws` **13.3 ms**)* | 185.2 ms *(stopped clone only)* | — | — | — |
| **Status / stats CLI** *(n=30)* | **3.27 ms** (`status --json`) | 5.65 ms (`curl` API) / **0.46 ms** (raw sock) | — | — | 1.17 ms (raw sock) |

*Honest stop note:* Stopping a lone Boxcrane VM **milliseconds after cold start** waits `93.0–98.7 ms` so macOS finishes `vmnet` interface setup without leaking a `vmenet` (`87.97 ms` once settled 3 s; `42.3–43.9 ms` when another VM holds the bridge; `78.81 ms` with Docker). OrbStack's warm Docker **container-only** stop (`42.1 ms` inside a still-running VM) edges Boxcrane's warm **full-VM** stop (`42.3–43.9 ms`) by ~1.8 ms.

## 3. 60-Second Idle Host Memory (`phys_footprint` AND Real Resident Pages)

Because Boxcrane v0.9.0 unmaps guest RAM from `boxcrane-vm`’s own page table (`vm_remap`) once steady so macOS does not double-count disk pages, `phys_footprint` alone can under-report unused file cache on synthetic read-ahead tests. We therefore report **both `phys_footprint` (macOS `footprint`, same tool used for all competitors) AND real resident guest+host pages (`mincore`)** side by side:

| State (Apple M6 · 4 vCPU / 4 GiB · 60 s idle) | Boxcrane v0.9.0 (`phys_footprint` / **real pages**) | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **0 VMs / stopped** | **0.0 MB / 0.0 MB** *(0 procs)* | 176.6–185.6 MB *(2 procs)* | 17.2–17.3 MB *(5 daemons)* | 0.0 MB *(stopped)* | 0.0 MB *(stopped)* / 1,302 MB *(0 ctrs)* |
| **1 idle Ubuntu VM** | **96–98 MB / 97 MB real** *(lazy `--docker`: 99 MB)* | *(shared VM; see below)* | 449.4–450.4 MB *(7 procs)* | — | — |
| **Active Docker + 1 idle Ubuntu container** | **231–233 MB / 229 MB real** *(1 proc)* | 272.6–277.7 MB *(fresh)* / 400.3–403.6 MB *(warm)* | — | 902.0–903.0 MB | 1,320.0 MB *(11 procs; 2,265 MB RSS)* |

*Note:* After 40 seconds of Docker inactivity, Boxcrane trims `dockerd`/`containerd` program pages (at most once every 5 minutes). The first Docker command after trim adds `10–14 ms`; subsequent commands add `0 ms`.

## 4. Safe Disk Save Cost & Durability (Apple M6, quiet)

A workspace on its own root disk, 4 CPUs, one save every `0.3 s`, p50 of 12 saves:

| Operation | Boxcrane v0.9.0 (HVF, `F_BARRIERFSYNC`) | Apple VZ safe (`#97`, `F_FULLFSYNC`) | Apple VZ before `#97` *(lost if macOS crashed)* |
| --- | ---: | ---: | ---: |
| Save a small file (`write` + `fsync` + `rename` + dir `fsync`) | **5.7 ms** | 17.9 ms | 2.7 ms |
| One SQLite row, default settings (`DELETE`) | **5.1 ms** | 16.4 ms | 2.7 ms |
| One SQLite row, WAL (`synchronous=FULL`) | **3.6 ms** | 10.0 ms | 1.9 ms |
| `docker build` (safe mode) | **7.6 s** | 9.6 s | — |

Files synced inside Linux survive a crash of Linux, Boxcrane, and macOS. On HVF the last moments before a sudden power cut can be missing while older synced files stay intact; a stopped workspace and a finished named `boxcrane vm` survive both.

## 5. 10-Row `tonychang04/bloodbox` Parity Mirror (Cross-Hardware Reference)

Using [bench_bloodbox_mirror.py](bench_bloodbox_mirror.py) (exact 10-row mirror of `tonychang04/bloodbox/scripts/bench.py`: 2 vCPU / 512 MiB Ubuntu VM, `n=20`, persistent ext4 `/home/agent/bbdata` with `wc -c == 1000000` assertion on the forked copy, plus 3× 512 MiB idle memory measured with both `phys_footprint` and `mincore()` real pages) vs `bloodbox`’s published 30-round cloud KVM Firecracker figures (4 vCPU Linux server — **different hardware & OS**):

| Operation | Boxcrane v0.9.0 (Apple M6 HVF, 2c / 512M, n=20) | `bloodbox` published (cloud KVM Firecracker, 4c / 512M) | Honest note |
| --- | ---: | ---: | --- |
| Create sandbox | **191.2 ms** *(p95 204.1)* | 1,000–1,200 ms *(ext4)* / 700–800 ms *(XFS)* | **3.7–6.3× faster** |
| `echo hi` | 6.6 ms *(CLI; `bx exec true` 2.86 ms)* | **2–3 ms** *(persistent HTTP API)* | **`bloodbox` wins** (HTTP daemon vs CLI spawn) |
| `python3 -c 'print(6*7)'` | **13.1 ms** *(p95 13.9)* | 31–43 ms | **2.4–3.3× faster** |
| Write 1 MB file | 15.6 ms *(CLI + ext4 `sync`)* | **6–8 ms** *(HTTP PUT)* | **`bloodbox` wins** (HTTP PUT vs CLI + `sync`) |
| Read 1 MB file | **3.6 ms** *(p95 3.9)* | — | Full read + stdout verify |
| Copy running sandbox (fork + boot + verify 1 MB) | **156.9 ms** *(APFS fork 18.4 ms)* | 4,200–7,600 ms *(ext4)* / 1,500–2,200 ms *(XFS)* | **10–48× faster** |
| Delete sandbox | **91.3 ms** *(p95 93.1)* | — | Clean stop + disk removal |
| Stop vs Pause | **88.3 ms** *(clean ACPI shutdown)* | 1,400–2,900 ms *(RAM snapshot)* | Different semantic: Boxcrane stops cleanly, does not snapshot RAM |
| Start vs Resume | 239.3 ms *(cold reboot)* / 44.3 ms *(warm bridge)* | **80–190 ms** *(RAM+disk snapshot)* | **`bloodbox` wins** RAM-preserving resume |
| Idle 512 MiB sandbox memory | **68.7 MB `phys` / 61.3 MB real + 0 MB server** *(60 s)* | 61–69 MB Firecracker PSS **+ 15–20 MB Rust / + 85–100 MB Blood server** | Zero server daemon overhead (`81.3` phys / `61.3` real at 5 s) |

## Reproduce on your Mac

```sh
python3 benchmarks/mac-5way/bench_5way_mac.py \
  --boxcrane-out /path/to/engine/out \
  --repo . \
  --boxcrane-commit "$(git rev-parse HEAD)" \
  --engines boxcrane,orbstack,container,colima,docker-desktop \
  --sections all \
  --out mac-5way.json

python3 benchmarks/mac-5way/bench_bloodbox_mirror.py \
  --boxcrane-out /path/to/engine/out \
  --rounds 20 \
  --out bloodbox-mirror.json
```
