# Git clean and warm pnpm install

On 26 December 2026 we ran [NullVoxPopuli’s disk-perf-git-and-pnpm](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) directly on an Apple M6 Mac, inside Boxcrane on that Mac, and on a separate Ryzen Linux machine. The benchmark deletes and recreates dependencies for 35 JavaScript framework projects.

## Results

| System | Git clean | pnpm install | Full cycle | Fastest to slowest cycle |
| --- | ---: | ---: | ---: | ---: |
| Boxcrane on M6 | 1.14 s | 5.96 s | **7.10 s** | 7.08–7.27 s |
| Ryzen Linux | 2.86 s | 8.25 s | **11.10 s** | 10.98–11.53 s |
| Native macOS on M6 | 25.15 s | 20.16 s | **45.21 s** | 44.40–46.06 s |

[All 21 measurements in seconds](results.csv) · [Benchmark script](run.sh)

Each timing is the median of seven runs. For the full cycle, add the clean and install times **within each run**, then take the median. The two phase medians can come from different runs.

On the same Mac, the ratio of the full-cycle medians was 45.213 / 7.101 = **6.37×**. That saved 38.11 seconds per cycle, or 84.3% of the elapsed time. `git clean` alone ran **22.1× faster** (1.14 s vs 25.15 s). The slowest Boxcrane run finished in 7.27 seconds. The fastest native macOS run took 44.40 seconds.

With the VM capped at 8 vCPUs (matching our earlier 4 KB Kata-kernel baseline of 8.37 s), the 16 KB Apple silicon kernel and tuned host/guest path completed the seven-run median in **7.22 s** (1.13 s clean, 6.09 s install, **6.26×** faster than macOS). Without `--docker`, the 12-vCPU warm median dropped to **6.95 s** (1.09 s clean, 5.86 s install, **6.51×** faster than macOS).

## Including VM startup and cold guest cache

The warm medians above measure a running workspace, just as native macOS and Ryzen Linux are already booted with warm OS caches. When VM startup is included on the same M6 (12 vCPU, 12 GiB):

- **Restarting a stopped VM** (`bx start` through first SSH probe, 3–5 run medians): **0.57 s** (`--no-docker`) or **0.65 s** (`--docker`). Adding that plus an SSH exec hop (`0.21 s`) to a warm cycle gives **~7.7–7.9 s** (**5.8×** faster than macOS).
- **True cold-boot first cycle** (stop VM → `bx start` → immediately run `git clean` + `pnpm install` with an **empty Linux page cache**, median of 3 cold starts): **10.17 s** end-to-end (`0.62 s` VM boot + `3.21 s` cold clean + `6.06 s` cold install + SSH overhead) — still **4.45×** faster than warm native macOS (`45.21 s`) and faster than warm Ryzen Linux (`11.10 s`).

## Boxcrane vs Apple `container` 1.8.0 (speed, host RAM, and CPU load)

We ran the exact same `ubuntu:24.04` workload on the same M6 Mac inside Apple’s official `container` 1.8.0 runtime (12 vCPUs, 12 GiB RAM, `container-apiserver` + `container-runtime-linux`, which boots the 4 KB-page Kata Linux 6.18.56 kernel with default `ext4 (rw,relatime)`), measuring host physical memory (`phys_footprint`) and host CPU via XNU `proc_pid_rusage`:

| Metric (M6 · Ubuntu 24.04 · 374,215 files) | Boxcrane (16 KB) | Apple `container` 1.8.0 | Difference |
| --- | ---: | ---: | --- |
| Always-on daemons (0 VMs running) | **0 procs · 0 MB · 0.00% CPU** | 5 procs · 29–36 MB · 0.015% CPU | Zero idle overhead |
| Idle host RAM (4 vCPU / 4 GiB) | **201 MB** | 469 MB *(433 VM + 36 daemons)* | **2.33× less RAM** |
| Idle host RAM (12 vCPU / 12 GiB) | **279 MB** *(783 MB w/ Docker)* | 641 MB *(605 VM + 36 daemons)* | **2.30× less RAM** |
| Idle host CPU (15 s window, 12 vCPU) | **0.14%** *(0.35% w/ Docker)* | 0.35% | **2.5× lower idle CPU** |
| Cold VM restart (12 vCPU) | 0.57 s *(0.65 s w/ Docker)* | **0.53 s** | ~40 ms diff |
| Cold-boot 1st cycle (boot + empty cache) | **10.17 s** | 11.51 s | **1.13× faster** |
| Cold-boot host CPU / peak RAM | **22.7 CPU-s · 3.57 GB** | 41.4 CPU-s · 4.31 GB | **1.82× less CPU · 740 MB less RAM** |
| Warm 7-run median (`clean` + `install`) | **6.95 s** *(1.09 + 5.86)* | 10.09 s *(1.99 + 8.12)* | **1.45× faster** |
| Host CPU across 7 warm runs | **129.6 CPU-s** *(264% avg)* | 262.7 CPU-s *(371% avg)* | **2.03× less host CPU** |
| Peak / post-run host RAM (7 warm runs) | **3.93 GB** | 4.81 GB *(4.77 VM + 36 daemons)* | **880 MB less RAM** |

Apple `container` 1.8.0 burned more than **twice the host CPU** (262.7 vs 129.6 CPU-seconds) and **880 MB more host RAM** for the same 7 runs, largely because its 4 KB Kata kernel incurs ~12× more minor page faults (425k vs 36k), 4-level nested page walks, `CONTEXT_TRACKING_USER` / audit / SELinux syscall overhead, and `F_FULLFSYNC` journal stalls.

## What ran where

- **Native macOS** ran on a 12-core M6 with 24 GiB of memory, macOS 27.2.1 and an Apple AP0512Z SSD. The checkout and pnpm store were on FileVault-protected APFS.
- **Boxcrane** ran Ubuntu 24.04.5 arm64 on Boxcrane’s 16 KB-page Linux 6.18.71 kernel (`ARM64_16K_PAGES`, 3-level `VA_BITS=47`, `ARM64_TLB_RANGE`, multi-size Transparent Huge Pages, `SLUB_CPU_PARTIAL`, Clang ThinLTO `-mcpu=apple-m1`), 12 vCPUs (matching the host’s 12 cores), 12 GiB of memory and Docker enabled. The checkout and pnpm store lived inside the guest on a 64 GiB ext4 disk image (`noatime,commit=60,data=writeback,noauto_da_alloc`, host `VZDiskImageSynchronizationModeFsync` with barriers enabled) backed by the same APFS volume. No shared Mac directory was involved.
- **Ryzen Linux** ran Ubuntu 26.04.1 x86-64 on an AMD Ryzen AI Max+ 395 with 32 logical CPUs and 61 GiB of visible memory. Both directories were on ext4, backed by LVM on an encrypted Samsung 990 PRO 1 TB NVMe drive.

All three used Node.js 22.11.0, pnpm 10.2.1 and Git 2.53.0. Native packages vary by platform. The installed trees contained 374,243 regular files on macOS, 374,215 in Boxcrane and 374,219 on Ryzen Linux.

### Where the remaining 7.10 seconds go

Diagnostic runs on an in-memory `tmpfs` inside the same 16 KB VM finished in **6.38 s** (0.76 s clean, 5.63 s install — a **7.09×** zero-disk ceiling). Profiling the Node.js main thread showed ~4.0 s spent in single-threaded V8 JavaScript, GC and C++ internals executing at **100.2%** of bare-metal macOS M6 speed (`522.8 ms` in Boxcrane vs `523.9 ms` on native macOS across `JSON.parse`, `URL`, allocation/GC and SHA-512), ~1.4 s in synchronous VFS calls (`open`, `read`, `close`, `mkdir`, `fstat`, `readdir`, `symlink`), and only ~0.7 s separating persistent crash-safe ext4 from pure RAM.

## Repeat it

Run the Mac and its guest **one at a time**. They compete for the same CPU and SSD. Use an ordinary user account with at least 5 GiB free on the home volume. The [runner](run.sh) downloads the pinned tools and runs third-party installation scripts. It creates a temporary checkout, home and package store, then removes them on exit. Only the temporary checkout is cleaned.

On Apple silicon with Xcode Command Line Tools installed, run this from the Boxcrane repository root.

```sh
bash benchmarks/git-pnpm/run.sh
```

For the same test in a fresh [Boxcrane Ubuntu workspace](../../engine/workspaces.md), run these commands on the Mac. The script travels over stdin and creates all test files inside Linux.

```sh
bx start bench --cpus 12 --memory 12288 --docker
bx exec bench -- bash -s < benchmarks/git-pnpm/run.sh
bx stop bench
```

For arm64 or x86-64 Linux, run `bash benchmarks/git-pnpm/run.sh` with Bash, Git, GCC, Make, curl, OpenSSL, tar, xz and standard Ubuntu utilities installed.

The runner primes the package store with `pnpm install`. The [upstream script](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/blob/076ac40da88dbdc37b3a5a8901934b5e7f67b223/bench.sh) then runs one untimed clean and reinstall before timing seven cycles. Each cycle times `git clean -Xfd` and `git clean -fd` together, then times `pnpm install` separately. Tool setup, VM boot, SSH connection time and the initial download are excluded.

The only change to the upstream script is the timer display precision. Bash 5.3.9 on the Ryzen system printed `7.:` for one install at the default precision. We discarded both initial Linux series and repeated them with `TIMEFORMAT=%6R` in place of `%1R`. We used that setting from the start on macOS and on the updated Boxcrane runs. Bash 3.2 on macOS and 5.2 in Boxcrane reported milliseconds. Bash 5.3 on Ryzen reported microseconds.
