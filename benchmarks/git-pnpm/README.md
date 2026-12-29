# Git clean and warm pnpm install

We ran [NullVoxPopuli’s disk-perf-git-and-pnpm](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) across all five Apple silicon Linux runtimes on the same quiet Apple M6 Mac mini (`12 vCPU / 8 GiB`, macOS 27.2.1), natively on that Mac’s APFS volume, and on a separate 32-thread AMD Ryzen AI Max+ 395 Ubuntu Linux workstation. The benchmark deletes and recreates dependencies for 35 JavaScript framework projects (~374,000 files).

## Results (median of 7 warm runs)

| System | Filesystem | Git clean | pnpm install | Full cycle | Fastest to slowest |
| --- | --- | ---: | ---: | ---: | ---: |
| **Boxcrane v0.9.0 · M6** (`5ea729d`, HVF) | 16 KB Linux ext4 (`data=ordered,data_err=abort`) | **1.19 s** | **5.63 s** | **6.83 s** | 6.81–6.96 s |
| Colima 0.10.3 · M6 (VZ) | ext4 Docker volume | 2.46 s | 6.67 s | **9.11 s** | 9.05–9.16 s |
| Apple `container` 1.8.0 · M6 | 4 KB Kata ext4 | 2.07 s | 8.27 s | **10.34 s** | 10.24–10.40 s |
| Ubuntu · Ryzen AI Max+ 395 *(bare metal, 32-thr)* | ext4 on 990 PRO NVMe | 2.86 s | 8.25 s | **11.10 s** | 10.98–11.53 s |
| Docker Desktop 4.103.0 · M6 (VZ) | ext4 Docker volume | 1.75 s | 9.87 s | **11.63 s** | 11.54–11.81 s |
| OrbStack 2.3.2 · M6 | btrfs Docker volume (`nodatasum,nodatacow`) | 2.24 s | 9.79 s | **12.00 s** | 11.84–12.26 s |
| Native macOS 27.2.1 · M6 | FileVault APFS | 25.15 s | 20.16 s | **45.21 s** | 44.40–46.06 s |

[All 49 measurements in seconds](results.csv) · [Benchmark script](run.sh) · [Full 5-way suite & JSON](../mac-5way/README.md)

Each timing is the median of seven runs. For the full cycle, add the clean and install times **within each run**, then take the median. The two phase medians can come from different runs.

On the same Mac, Boxcrane v0.9.0 finished **6.62× faster than native macOS** (`45.213 / 6.83`), **1.76× faster than OrbStack** (`12.00 s`; OrbStack overlayfs took `14.72 s`), **1.70× faster than Docker Desktop** (`11.63 s`), **1.51× faster than Apple `container`** (`10.34 s`), **1.33× faster than Colima** (`9.11 s`), and **1.63× faster than a 32-thread bare-metal Ryzen Linux workstation** (`11.10 s`). Across 28 mirrored Boxcrane runs (two blocks plus A/A twin), block medians were `6.83 s`, `6.82 s`, `6.81 s`, and `6.84 s`, with the slowest single run at `6.96 s`.

### Durability and CPU tradeoffs

- **Crash-safe ext4:** Boxcrane v0.9.0 mounts Ubuntu workspaces with `data=ordered,data_err=abort` (not `data=writeback`) and issues ordered barriers (`F_BARRIERFSYNC` on HVF; `F_FULLFSYNC` on Apple VZ). Synced files survive a crash of Linux, Boxcrane, and macOS; on HVF the last moments before a sudden power cut can be missing while older synced files stay intact.
- **Poll-idle CPU cost:** Boxcrane’s v0.9.0 16 KB Linux 6.18.71 kernel keeps vCPUs polling briefly before halting so `git+pnpm` drops below 7 seconds (`6.83 s` vs `7.27 s` before). That uses about **+9% more host CPU** during `git+pnpm` (and up to `2.8×` on synthetic 20–50 µs inter-CPU wake loops). You can disable guest halt-polling with `haltpoll.guest_halt_poll_ns=0`.

## What ran where

- **Apple M6 Mac mini:** 12 cores, 24 GiB unified memory, macOS 27.2.1 (`26B131`), Apple AP0512Z SSD, AC power, `0.0 MB` swap delta.
- **Boxcrane v0.9.0 (`5ea729d`):** Pure-Blood Hypervisor.framework VMM (`hv/`), custom 16 KB-page Linux 6.18.71 kernel (`ARM64_16K_PAGES`, 3-level `VA_BITS=47`, `ARM64_TLB_RANGE`, mTHP, `SLUB_CPU_PARTIAL`, Clang 18.1.3 ThinLTO), Ubuntu 24.04.5 arm64 on a 64 GiB sparse ext4 disk (`noatime,nodioread_nolock,commit=60,data=ordered,data_err=abort`). No shared Mac directory was involved.
- **Ryzen Linux:** Ubuntu 26.04.1 x86-64 on an AMD Ryzen AI Max+ 395 (32 logical CPUs, 61 GiB visible memory), ext4 on LVM over an encrypted Samsung 990 PRO 1 TB NVMe.

All systems ran Node.js 22.11.0, pnpm 10.2.1, and Git 2.53.0. Installed trees contained ~374,215–374,243 regular files.

## Repeat it

Run the Mac and its guest **one at a time**. Use an ordinary user account with at least 5 GiB free on the home volume:

```sh
# Native macOS
bash benchmarks/git-pnpm/run.sh

# Boxcrane Ubuntu workspace (12 vCPU / 8 GiB, matching the 5-way table)
bx start bench --cpus 12 --memory 8192
bx exec bench -- bash -s < benchmarks/git-pnpm/run.sh
bx stop bench
```

`benchmarks/git-pnpm/check-site.py` runs in CI to verify that every bar on the website matches the exact 7-run medians in `results.csv`.
