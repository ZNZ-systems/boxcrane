# Git clean and warm pnpm install

On 26 December 2026 we ran [NullVoxPopuli’s disk-perf-git-and-pnpm](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) directly on an Apple M6 Mac, inside [Boxcrane](https://github.com/pzep1/boxcrane/tree/587490505a3545991ecddba2f18ba8191bbb606e) on that Mac, and on a separate Ryzen Linux machine. The benchmark deletes and recreates dependencies for 35 JavaScript framework projects.

## Results

| System | Git clean | pnpm install | Full cycle | Fastest to slowest cycle |
| --- | ---: | ---: | ---: | ---: |
| Boxcrane on M6 | 1.37 s | 7.01 s | **8.37 s** | 8.28–8.45 s |
| Ryzen Linux | 2.86 s | 8.25 s | **11.10 s** | 10.98–11.53 s |
| Native macOS on M6 | 25.15 s | 20.16 s | **45.21 s** | 44.40–46.06 s |

[All 21 measurements in seconds](results.csv) · [Benchmark script](run.sh)

Each timing is the median of seven runs. For the full cycle, add the clean and install times **within each run**, then take the median. The two phase medians can come from different runs.

On the same Mac, the ratio of the full-cycle medians was 45.213 / 8.374 = **5.40×**. That saved 36.84 seconds per cycle, or 81.5% of the elapsed time. The slowest Boxcrane run finished in 8.45 seconds. The fastest native macOS run took 44.40 seconds.

## What ran where

- **Native macOS** ran on a 12-core M6 with 24 GiB of memory, macOS 27.2.1 and an Apple AP0512Z SSD. The checkout and pnpm store were on FileVault-protected APFS. The Boxcrane VM stayed running in the background.
- **Boxcrane** ran Ubuntu 24.04.5 arm64 with 8 vCPUs, 12 GiB of memory and Docker enabled. The checkout and pnpm store were both inside the guest on a 64 GiB ext4 disk image backed by the same APFS volume. No shared Mac directory was involved.
- **Ryzen Linux** ran Ubuntu 26.04.1 x86-64 on an AMD Ryzen AI Max+ 395 with 32 logical CPUs and 61 GiB of visible memory. Both directories were on ext4, backed by LVM on an encrypted Samsung 990 PRO 1 TB NVMe drive.

All three used Node.js 22.11.0, pnpm 10.2.1 and Git 2.53.0. Native packages vary by platform. The installed trees contained 374,243 regular files on macOS, 374,215 in Boxcrane and 374,219 on Ryzen Linux.

The two Linux systems ran concurrently. We ran macOS afterwards and left background workloads and OS caches alone. This comparison measures the whole workflow. It cannot separate filesystem effects from differences in OS behaviour, indexing, caching or platform packages. It says little about compilation or model inference.

## Repeat it

Run the Mac and its guest **one at a time**. They compete for the same CPU and SSD. Use an ordinary user account with at least 5 GiB free on the home volume. The [runner](run.sh) downloads the pinned tools and runs third-party installation scripts. It creates a temporary checkout, home and package store, then removes them on exit. Only the temporary checkout is cleaned.

On Apple silicon with Xcode Command Line Tools installed, run this from the Boxcrane repository root.

```sh
bash benchmarks/git-pnpm/run.sh
```

For the same test in a fresh [Boxcrane Ubuntu workspace](../../engine/workspaces.md), run these commands on the Mac. The script travels over stdin and creates all test files inside Linux.

```sh
bx start bench --cpus 8 --memory 12288 --docker
bx exec bench -- bash -s < benchmarks/git-pnpm/run.sh
bx stop bench
```

For arm64 or x86-64 Linux, run `bash benchmarks/git-pnpm/run.sh` with Bash, Git, GCC, Make, curl, OpenSSL, tar, xz and standard Ubuntu utilities installed.

The runner primes the package store with `pnpm install`. The [upstream script](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/blob/076ac40da88dbdc37b3a5a8901934b5e7f67b223/bench.sh) then runs one untimed clean and reinstall before timing seven cycles. Each cycle times `git clean -Xfd` and `git clean -fd` together, then times `pnpm install` separately. Tool setup, VM boot, SSH connection time and the initial download are excluded.

The only change to the upstream script is the timer display precision. Bash 5.3.9 on the Ryzen system printed `7.:` for one install at the default precision. We discarded both initial Linux series and repeated them with `TIMEFORMAT=%6R` in place of `%1R`. We used that setting from the start on macOS. Bash 3.2 on macOS and 5.2 in Boxcrane reported milliseconds. Bash 5.3 on Ryzen reported microseconds.
