<div align="center">

# boxcrane

**19 ms Linux VMs, 13.3 GB/s port forwarding, and 6.83 s `git+pnpm` builds on Apple silicon Macs.**

Pure-Blood Hypervisor.framework VMM · 16 KB Linux 6.18.71 · Zero external container CLI · Zero background daemons

[Website](https://znz-systems.github.io/boxcrane/) · [Quick start](#install) · [Workspaces guide](engine/workspaces.md) · [5-Way Benchmarks](benchmarks/mac-5way/README.md) · [Agent guide](docs/agent-guide.md)

[![CI](https://img.shields.io/github/check-runs/ZNZ-systems/boxcrane/main?nameFilter=CI%20%2F%20test&label=CI)](https://github.com/ZNZ-systems/boxcrane/commits/main)
[![Release](https://img.shields.io/github/v/release/ZNZ-systems/boxcrane?color=3fb950)](https://github.com/ZNZ-systems/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

## Five Linux runtimes measured head-to-head on one Apple M6

On one quiet Apple M6 Mac mini (`macOS 27.2.1`, `0.0 MB` swap delta, `0` leaked `vmenet`), **Boxcrane v0.9.0** (`5ea729d`, pure-Blood `Hypervisor.framework` VMM) beat OrbStack `2.3.2`, Apple `container 1.8.0`, Colima `0.10.3`, and Docker Desktop `4.103.0` on port throughput, 64-byte RTT (p50 and p95), cold and warm start, `exec`, ephemeral Alpine, `git+pnpm`, and idle memory (both `phys_footprint` and `mincore()` real resident pages):

[![Median git clean + pnpm install across 5 Mac runtimes, bare-metal Ryzen Linux, and native macOS. Boxcrane v0.9.0 took 6.83 s vs 9.11 s Colima, 10.34 s Apple container, 11.10 s Ryzen Linux, 11.63 s Docker Desktop, 12.00 s OrbStack, and 45.21 s native macOS. Lower is better.](benchmarks/git-pnpm/cycle.svg)](benchmarks/git-pnpm/README.md)

| Metric (Apple M6 · 4 vCPU / 4 GiB, except `git+pnpm` 12c / 8G) | Boxcrane v0.9.0 (HVF) | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4.29 GB port forward up / down *(n=10, verified)* | **13.29 / 13.02–13.12 GB/s** | 11.83 / 11.19 GB/s | 5.36 / 3.65 GB/s | 0.64 / 0.77 GB/s | 0.47 / 0.43 GB/s |
| 64-byte TCP RTT p50 / p95 *(5 × 2,000)* | **17–18 / 22–25 µs** | 37–38 / 44–45 µs | 52 / 61 µs | 141 / 154 µs | 118 / 151 µs |
| Ephemeral `alpine uname -m` *(n=30)* | **19.2 ms** *(full VM)* | 52.2 ms *(container)* | 528.2 ms *(full VM)* | 113.8 ms *(container)* | 120.5 ms *(container)* |
| Cold start from 0 VMs → `exec true` *(p50 / p95)* | **86.9 / 95.5 ms** | 419.8 / 443.6 ms | 745.7 / 802.2 ms | 7,445 ms | 1,561 ms |
| Warm start existing → `exec true` *(n=30)* | **44.3 ms** *(full VM)* | 139.1 ms *(mach)* / 54.2 ms *(ctr)* | 538.6 ms *(full VM)* | 102.0 ms *(ctr)* | 124.5 ms *(ctr)* |
| Full clean stop to 0 processes | **88.0 ms** *(settled; dkr 78.8)* | 1,631 ms | 261.0 ms | 2,120 ms | 10,259 ms |
| `exec true` inside running guest *(n=30)* | **2.86 ms** | 10.26 ms *(dkr 11.43)* | 44.68 ms | 23.80 ms | 21.39 ms |
| Idle RAM: 0 VMs running | **0.0 MB** *(0 procs)* | 177–186 MB | 17.3 MB *(5 daemons)* | 0.0 MB | 1,302 MB *(0 ctrs)* |
| Idle RAM: 1 Ubuntu VM *(60 s)* | **96–98 MB `phys` / 97 MB real** | *(shared VM)* | 450 MB | — | — |
| Idle RAM: Docker + 1 container *(60 s)* | **231–233 MB `phys` / 229 MB real** | 273–278 MB *(fresh)* / 400–404 *(warm)* | — | 903 MB | 1,320 MB *(11 procs)* |
| 7-run `git clean + pnpm install` *(374k files)* | **6.83 s** *(6.6× macOS)* | 12.00 s *(overlay 14.7 s)* | 10.34 s | 9.11 s | 11.63 s |

- **Cross-hardware references:** Bare-metal 32-thread Ryzen AI Max+ 395 Ubuntu Docker `29.1.3` measured `12.82 / 12.31 GB/s`, `13.1 / 20.8 µs` RTT, `28.1 ms` `docker exec`, and `11.10 s` `git+pnpm`. Native macOS `27.2.1` APFS on the same M6 took `45.21 s`.
- **Safe saves without 18 ms stalls:** Saving a small file in a workspace now and then takes **5.7 ms** on Boxcrane’s HVF VMM vs **17.9 ms** on Apple’s Virtualization.framework at the same macOS-crash safety (`docker build`: **7.6 s** vs **9.6 s**).
- **Honest tradeoffs:** On macOS 27+, HVF virtio devices run inside `boxcrane-vm` with your user rights rather than Apple’s XPC sandbox (`BOXCRANE_VM=vz` brings Apple’s sandbox back); after a sudden power cut the last moments of a running HVF workspace can be missing while older synced files stay intact; OrbStack’s warm Docker container-only stop (`42.1 ms`) edges Boxcrane’s warm full-VM stop (`42.3–43.9 ms`) by ~1.8 ms; and the new kernel’s poll-idle tuning costs `+9%` host CPU on `git+pnpm` (disable with `haltpoll.guest_halt_poll_ns=0`).

[Full 5-way methodology, raw JSON, and 10-row `bloodbox` Firecracker parity](benchmarks/mac-5way/README.md) · [All 49 `git+pnpm` runs (CSV)](benchmarks/git-pnpm/results.csv) · [Throughput harness](benchmarks/tput/README.md)

## Install

Requires an Apple silicon Mac (macOS 27+ uses Boxcrane’s Hypervisor.framework VMM by default; macOS 15–26 uses Apple’s Virtualization.framework automatically). Zero Apple `container` CLI, Docker Desktop, or always-on background daemon required.

### Homebrew (recommended)

```sh
brew install pzep1/tap/boxcrane
bx init
bx start dev --docker
```

Upgrading from `v0.8.x`? Run `brew upgrade boxcrane && bx init --force` to fetch the `v0.9.0` 16 KB kernel.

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

Keep your editor and model logins on the Mac; run installs, builds, Docker Engine, and tests on a crash-safe Linux ext4 disk (`data=ordered,data_err=abort`).

```sh
bx import dev .            # Copy committed HEAD into ~/project
bx run dev -- npm test     # Run commands inside Ubuntu (2.86 ms direct guest channel)
bx shell dev               # Persistent tmux shell
bx agent dev               # Start or reattach Codex inside Linux
bx diff dev                # Export a Git patch against the snapshot
bx fork dev alternate      # 38 ms live APFS copy-on-write VM clone (182 ms to exec)
bx forward dev 8080:3000   # 12.8 GB/s shared-ring tunnel localhost:8080 -> guest :3000
```

### Shared-VM multi-agent workspaces (`bx ws`)

Run multiple coding agents in parallel sharing one kernel, one Linux page cache, one pnpm/cargo store, and one Docker daemon—at **0 MB extra VM RAM**:

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b              # 7.5 ms fork (13.3 ms to exec), 0 MB extra VM RAM
bx ws exec dev agent-a -- npm test
bx ws exec dev agent-b --isolated -- make   # hides the other workspaces and their processes
bx ws diff dev agent-b | git apply --check
```

Each workspace has its own folder, Git repo and temp folder. All agents are the same Linux user, so use `--isolated` to keep them from changing each other’s files or stopping each other’s processes by accident. It is not a security boundary. [What it hides and what stays shared](docs/workspaces.md#what---isolated-does).

### Always-on Mac mini / Studio (`bx remote`)

Drive a remote Apple silicon Mac over SSH or Tailscale from your MacBook:

```sh
bx remote add mini user@mac-mini.ts.net
bx remote default mini
bx start dev --cpus 8 --memory 16384 --docker
bx import dev . && bx run dev -- npm test
```

### Examples: agent workspaces on AWS

Two examples take the import, run and diff of `bx` to AWS, for when your Mac is full. They are not part of `bx`, and the machines are AWS's.

- [An EC2 server for `bx --host`](examples/remote-ec2/README.md): an arm64 Linux server that stays on, for several agents.
- [Lambda MicroVMs](examples/lambda-microvm/README.md): a VM for each task, paid by the second, also for `linux/amd64`.

| Measured in `eu-central-1` | Lambda MicroVM | Boxcrane on an M6 |
| --- | ---: | ---: |
| Start to first command | 1.41 s | **86.9 ms** |
| Command in a running VM | 19.6 ms, of which 19.0 ms network | **2.86 ms** |
| Resume with processes intact | **0.25 s** | not supported |
| `git clean + pnpm install` | 16.8 to 27.5 s | **6.83 s** |

[Method, limits, prices and raw data](benchmarks/lambda-microvm/README.md)

### Agent skill (Claude Code, Codex, Cursor, Gemini CLI, OpenCode & MCP)

Boxcrane ships a full agent skill at [`skills/boxcrane/SKILL.md`](skills/boxcrane/SKILL.md) covering `boxcrane vm`, persistent `bx` workspaces, parallel `bx ws --isolated`, `boxcrane sandbox`, `BOXCRANE_VM=vz` untrusted-code isolation, `bx forward`, `bx diff` patch review, and `boxcrane mcp`.

```sh
# Automatic during setup (installs to ~/.claude/skills, ~/.agents/skills, plus ~/.cursor & ~/.gemini when present)
bx init

# Refresh just the agent skills anytime
bx init --skills-only --force

# Or install via the open Agent Skills CLI (Claude Code, Codex, Cursor, Gemini, OpenCode, Windsurf, Cline)
npx skills add ZNZ-systems/boxcrane

# Or print a standalone SKILL.md for any custom agent
boxcrane guide --skill
```

Open a session in any Mac Git checkout:

> `/boxcrane` Run this repo’s tests in a fresh Ubuntu workspace, fix the failure in Linux, and show me the patch. Leave my Mac checkout untouched.

You can also boot disposable Alpine Linux VMs in **19.2 ms** (`p95 19.5 ms`) with `boxcrane vm` (see [engine/README.md](engine/README.md)).

## Written in Blood

The CLI, native Hypervisor.framework VMM (`hv/`), Virtualization.framework fallback (`boxcrane-vm`), arm64 Linux PID 1 (`ramdisk`), shared-ring port transport, live TUI, the Yard, Compose runner, MCP server, and static site builder are written in [Blood](https://github.com/anomalyco/blood) (with two one-line C linker declarations in `libboxcrane.dylib` for Mach-O `socketpair` interposition when using the `BOXCRANE_VM=vz` fallback).

On an Apple M6:
- **4.2 MB** CLI (`1.4 MB` signed `boxcrane-vm`, `506 KB` Linux PID 1 `ramdisk`, `13.8 MB` 16 KB Linux 6.18.71 kernel) and **0** background daemons when stopped.
- **3.27 ms** `boxcrane status --json`, **2.86 ms** `bx exec`, **13.3 GB/s** shared-ring port forwarding at `17–18 µs` RTT, and **0 / 1,121** 0.2 s TCP download stalls.
- **Automatic APFS TRIM** on VM exit, **0** leaked `vmenet` interfaces, and immediate guest panic/reboot detection.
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

boxcrane is written in [Blood](https://github.com/anomalyco/blood). `blood run -- --demo` works without booting any VM; see [CONTRIBUTING.md](CONTRIBUTING.md).

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the TUI by [lazydocker](https://github.com/jesseduffield/lazydocker). Licensed under the [MIT License](LICENSE).
