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

With the VM capped at 8 vCPUs (matching our earlier 4 KB Kata-kernel baseline of 8.37 s), the 16 KB Apple silicon kernel and tuned host/guest path completed the seven-run median in **7.22 s** (1.13 s clean, 6.09 s install, **6.26×** faster than macOS).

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
