# Boxcrane benchmarks

Every number below was measured directly on an Apple M6 Mac (12 CPU cores, 24 GiB RAM, macOS 27.2.1, Apple AP0512Z SSD) and a dedicated Linux workstation (AMD Ryzen AI Max+ 395, 32 logical CPUs, 61 GiB RAM, Samsung 990 PRO NVMe, Ubuntu 26.04.1).

## Git clean + warm pnpm install (35 framework projects, ~374k files)

Using [NullVoxPopuli's benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) with matched Node.js 22.11.0, pnpm 10.2.1, and Git 2.53.0 across 7 measured repetitions (cold-boot is median of 3 stop → start → clean → install runs with an empty Linux page cache):

| System | Git clean | Warm pnpm install | Warm cycle | Cold-boot 1st | Idle RAM / CPU | Peak RAM | 7-run host CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Boxcrane · M6 (16 KB, no Docker) | 1.09 s | 5.86 s | 6.95 s | 10.17 s | 279 MB · 0.14% | 3.93 GB | 129.6 s |
| Boxcrane · M6 (16 KB, `--docker`) | 1.14 s | 5.96 s | 7.10 s | — | 783 MB · 0.35% | — | — |
| Apple `container` 1.8.0 · M6 (4 KB Kata) | 1.99 s | 8.12 s | 10.09 s | 11.51 s | 641 MB · 0.35% | 4.81 GB | 262.7 s |
| Ryzen AI Max+ 395 · Ubuntu | 2.86 s | 8.25 s | 11.10 s | — | — | — | — |
| Native macOS · M6 · APFS | 25.15 s | 20.16 s | 45.21 s | — | — | — | — |

- **6.51× faster** than native macOS on the exact same Mac and SSD (`22.1×` faster `git clean`).
- **4.45× faster** than warm native macOS even including cold VM boot (`0.62 s`) and an empty Linux page cache (`10.17 s`).
- **1.45× faster**, **2.30× less idle RAM**, **880 MB less peak RAM**, and **2.03× less host CPU** than Apple `container` 1.8.0 (whose 4 KB Kata kernel incurs ~12× more minor page faults—425k vs 36k—and keeps 5 always-on background daemons running at 29–36 MB; Boxcrane runs 0 daemons when stopped).

Raw CSV data and reproduction script: [benchmarks/git-pnpm](https://github.com/ZNZ-systems/boxcrane/tree/main/benchmarks/git-pnpm).

## Engine, wire, CLI, TUI & MCP benchmarks (v0.8.0)

| Operation | Before / Baseline | Boxcrane v0.8.0 | Speedup |
| --- | ---: | ---: | ---: |
| VM stderr wake after 750 ms idle | 558.6 ms | 0.29 ms | 1,957× |
| `bx exec -- true` (15-run median) | 218.5 ms | 7.08 ms | 30.9× |
| `bx run -- git status` (15-run median) | 220.2 ms | 7.48 ms | 29.4× |
| `bx diff` (10-run median) | 235.7 ms | 9.60 ms | 24.5× |
| `bx stop` (5-run median) | 575.8 ms | 32.6 ms | 17.7× |
| `bx exec` 128 MiB bulk SSH | 90.9 MB/s | 680.8 MB/s | 7.5× |
| `bx forward` 128 MiB guest→host TCP | 103.5 MB/s | 724.3 MB/s | 7.0× |
| `vm --publish` 128 MiB vsock relay | 137.8 MB/s | 826.8 MB/s | 6.0× |
| `bx ws fork` full repo (0 MB extra RAM) | 588 ms (VM fork+boot) | 58.4 ms (+8.5 ms guest) | 10.1× |
| Automatic APFS TRIM (64 MiB deleted) | 0 MB reclaimed | 64.0 / 64.0 MiB freed | 100% |
| Guest reboot/panic detection | ∞ hang | 396 ms (exit 125) | Instant |
| Native `boxcrane ps --json` (`PATH=/nonexistent`) | External CLI daemon | 11.8 ms (0 daemons) | Zero dep |
| MCP ping while live `fleet_status` runs | 218.2 ms HOL block | 0.11 ms (`QUICK` lane) | 1,984× |
| MCP 30,000 pipelined pings | 5.55 MB RSS | 855k/s · 3.41 MB RSS | -39% RSS |
| TUI 5K–20K log/inspect scroll & search | 895–2,046 µs | 17.8–19.1 µs | 50–110× |
| The Yard (200 workspaces, 12 fps frame) | 307.4 µs | 25.1 µs | 12.2× |

## Footprint

- `boxcrane` CLI + TUI + MCP: **4.3 MB**
- `boxcrane-vm` signed Virtualization.framework host: **798 KB**
- `ramdisk` arm64 Linux PID 1: **402 KB**
- Always-on background daemons when stopped: **0**
