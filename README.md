<div align="center">

# boxcrane

[![BloodPkg](https://bloodpkg.org/badge/znz-systems/boxcrane.svg)](https://bloodpkg.org/pkg/znz-systems/boxcrane/)

**Native Linux workspaces and VMs for Apple silicon Macs, written 100% in [Blood](https://github.com/anomalyco/blood).**

Zero external container CLI · Zero Docker Desktop · Zero background daemons

[Website](https://znz-systems.github.io/boxcrane/) · [Quick start](#install) · [Workspaces guide](engine/workspaces.md) · [Benchmarks](benchmarks/git-pnpm/README.md) · [Agent guide](docs/agent-guide.md)

[![CI](https://img.shields.io/github/check-runs/ZNZ-systems/boxcrane/main?nameFilter=CI%20%2F%20test&label=CI)](https://github.com/ZNZ-systems/boxcrane/commits/main)
[![Release](https://img.shields.io/github/v/release/ZNZ-systems/boxcrane?color=3fb950)](https://github.com/ZNZ-systems/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

## Git clean + pnpm install ran 6.5× faster on the same Mac

Cleaning and reinstalling dependencies across 35 framework projects took **45.21 seconds on macOS** and **6.95 seconds in Boxcrane** (7.10 s with `--docker`). Even booting a stopped VM from scratch with an empty Linux page cache (`bx start` + `bx exec` + clean + install) finished in **10.17 seconds** (**4.45×** faster than warm macOS).

[![Median time across seven runs. Boxcrane on M6 took 7.10 seconds, Ubuntu on Ryzen AI Max+ 395 took 11.10 seconds and macOS on M6 took 45.21 seconds. Lower is better.](benchmarks/git-pnpm/cycle.svg)](benchmarks/git-pnpm/README.md)

Most of the savings came from deleting files: `git clean` took **25.15 s on macOS** and **1.09–1.14 s in Boxcrane** (**22.1× faster**). Against Apple’s `container` 1.8.0 on the same Mac (12 vCPU, 12 GiB, Ubuntu 24.04), Boxcrane ran **1.45× faster** (6.95 s vs 10.09 s warm), used **2.3× less idle RAM** (279 MB vs 641 MB), **880 MB less peak RAM** (3.93 GB vs 4.81 GB), and burned **half the host CPU** across 7 runs (129.6 vs 262.7 CPU-seconds).

<details>
<summary>Full timings, cold-boot numbers, Apple container 1.8.0 comparison, and reproduction script</summary>

| System | Git clean | Warm pnpm install | Full cycle | Cold-boot 1st cycle | Idle RAM / CPU | Peak RAM | 7-run host CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Boxcrane · M6 (no Docker) | 1.09 s | 5.86 s | **6.95 s** | **10.17 s** *(0.62 s boot)* | **279 MB · 0.14%** | **3.93 GB** | **129.6 s** |
| Boxcrane · M6 (`--docker`) | 1.14 s | 5.96 s | **7.10 s** | — *(0.65 s boot)* | 783 MB · 0.35% | — | — |
| Apple `container` 1.8.0 · M6 | 1.99 s | 8.12 s | **10.09 s** | **11.51 s** *(0.54 s boot)* | 641 MB · 0.35% | 4.81 GB | 262.7 s |
| Ryzen AI Max+ 395 · Ubuntu | 2.86 s | 8.25 s | **11.10 s** | — | — | — | — |
| Native macOS · M6 · APFS | 25.15 s | 20.16 s | **45.21 s** | — | — | — | — |

Warm timings are medians of seven runs of [NullVoxPopuli’s benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) (12 vCPUs, 12 GiB RAM; with 8 vCPUs Boxcrane took **7.22 s**). Cold-boot 1st cycle is the median of three full stop → start → clean → install runs with an empty Linux page cache. Apple `container` RAM includes its 5 always-on background daemons (36 MB); Boxcrane runs 0 daemons when stopped.

[All 21 runs (CSV)](benchmarks/git-pnpm/results.csv) · [Hardware, method, and reproduction script](benchmarks/git-pnpm/README.md)

</details>

## Install

Requires an Apple silicon Mac (macOS). No Apple `container` CLI, Docker Desktop, or always-on daemon required.

### Homebrew (recommended)

```sh
brew install pzep1/tap/boxcrane
bx init
bx start dev --docker
```

`bx init` downloads and SHA-256 verifies the prebuilt 16 KB-page Linux 6.18.71 kernel and Ubuntu 24.04 ARM64 base image, configures `~/.ssh/config.d/boxcrane` (`Host bx-*`), and installs skills for **Claude Code** (`/boxcrane`) and **Codex** (`$boxcrane`).

### Without Homebrew

```sh
curl -fsSL https://raw.githubusercontent.com/ZNZ-systems/boxcrane/main/install.sh | sh
bx init && bx start dev --docker
```

### From source

Build on Apple silicon with [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23):

```sh
git clone https://github.com/ZNZ-systems/boxcrane.git && cd boxcrane
brew install lld e2fsprogs
engine/agents.sh && engine/install-agents.sh && engine/install-skills.sh
```

To preview the live dashboard without booting a VM, run **`boxcrane --demo`**.

<details>
<summary>Upgrading from lazycontainer?</summary>

boxcrane is the new name since v0.7.0:

```sh
brew update
brew trust --formula pzep1/tap/boxcrane
brew migrate lazycontainer
brew upgrade boxcrane
```

</details>

## Persistent Ubuntu workspaces (`bx`)

Keep your editor and model logins on the Mac; run installs, builds, Docker Engine, and tests on a Linux ext4 disk.

```sh
bx import dev .            # Copy committed HEAD into ~/project
bx run dev -- npm test     # Run commands inside Ubuntu (7 ms multiplexed SSH)
bx shell dev               # Persistent tmux shell
bx agent dev               # Start or reattach Codex inside Linux
bx diff dev                # Export a Git patch against the snapshot
bx fork dev alternate      # Instant APFS copy-on-write VM clone
bx forward dev 8080:3000   # Tunnel localhost:8080 -> guest :3000
```

### Shared-VM multi-agent workspaces (`bx ws`)

Run multiple coding agents in parallel sharing one kernel, one Linux page cache, one pnpm/cargo store, and one Docker daemon—at **0 MB extra VM RAM**:

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b
bx ws exec dev agent-a -- npm test
bx ws exec dev agent-b --isolated -- make   # hides the other workspaces and their processes
bx ws diff dev agent-b | git apply --check
```

Each workspace has its own folder, Git repo and temp folder. All agents are the same Linux user, so use `--isolated` to keep them from changing each other's files or stopping each other's processes by accident. It is not a security boundary. [What it hides and what stays shared](docs/workspaces.md#what---isolated-does).

### Always-on Mac mini / Studio (`bx remote`)

Drive a remote Apple silicon Mac over SSH or Tailscale from your MacBook:

```sh
bx remote add mini user@mac-mini.ts.net
bx remote default mini
bx start dev --cpus 8 --memory 16384 --docker
bx import dev . && bx run dev -- npm test
```

### Claude Code & Codex skills

`bx init` installs `/boxcrane` (Claude Code) and `$boxcrane` (Codex) automatically. Open a session in any Mac Git checkout:

> `/boxcrane` Run this repo’s tests in a fresh Ubuntu workspace, fix the failure in Linux, and show me the patch. Leave my Mac checkout untouched.

You can also boot disposable Alpine VMs in ~180 ms with `boxcrane vm` (see [engine/README.md](engine/README.md)).

## Written 100% in Blood

Everything in this repository — the CLI, native VM backend, the host for Apple's Hypervisor.framework and Virtualization.framework (`boxcrane-vm`), arm64 Linux PID 1 (`ramdisk`), wire/vsock relay, live TUI, the Yard, Compose runner, MCP server, and static site builder — is written in [Blood](https://github.com/anomalyco/blood).

On an Apple M6:
- **4.3 MB** CLI (`1.2 MB` signed VM host, `402 KB` Linux PID 1 ramdisk) and **0** background daemons when stopped.
- **11.8 ms** `boxcrane ps --json` (zero external binaries), **7.1 ms** `bx exec`, **827 MB/s** vsock port-forward relay, and **0.29 ms** stderr wake.
- **Automatic APFS TRIM** on VM exit (100% of deleted guest disk blocks reclaimed to macOS) and **396 ms** guest panic/reboot detection.
- **3.4 MB** MCP server RSS at **855k JSON-RPC pings/sec**, with **0.11 ms** non-blocking quick-lane responses while slow probes run.
- **18–25 µs** TUI & Yard frame times across 200 workspaces / 20K log lines.

## Live TUI, the Yard & MCP

<img src="docs/media/overview.png" alt="Workspaces with live load on the left, the selected one on the right" width="100%">

Live Linux `/proc` CPU, memory, network, disk, and process telemetry on the left; logs, shells, stats, and details on the right. Press `ctrl+p` to search everything, `y` for the Yard, `?` for every key. Values that look like secrets stay masked until you press `v`.

<img src="docs/media/yard.gif" alt="The Yard: every workspace is a stack of chips in its own colour" width="100%">

### MCP server & throwaway sandboxes

```sh
claude mcp add boxcrane -- boxcrane mcp
```

`boxcrane mcp --sandbox-only` restricts tools to throwaway sandboxes; `--read-only` restricts to inspection. Or use sandboxes directly from the shell (`boxcrane sandbox run -- uname -a`, `boxcrane diagnose NAME --json`, `boxcrane wait NAME --port 5432`). See [docs/agent-guide.md](docs/agent-guide.md), [docs/compose.md](docs/compose.md), and [docs/configuration.md](docs/configuration.md).

## Contributing

boxcrane is written 100% in [Blood](https://github.com/anomalyco/blood). `blood run -- --demo` works without booting any VM; see [CONTRIBUTING.md](CONTRIBUTING.md).

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the TUI by [lazydocker](https://github.com/jesseduffield/lazydocker). Licensed under the [MIT License](LICENSE).
