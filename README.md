<div align="center">

# boxcrane

**Linux workspaces and container tools for Apple silicon Macs, written 100% in [Blood](https://github.com/anomalyco/blood).**

[Website](https://pzep1.github.io/boxcrane/) · [Set up Ubuntu](engine/workspaces.md) · [Agent skills](engine/workspaces.md#install-agent-skills) · [Benchmarks](benchmarks/git-pnpm/README.md) · [Install](#install)

</div>

## Git clean + pnpm install ran 6.4× faster on the same Mac

Cleaning and reinstalling dependencies across 35 framework projects took **45.21 seconds on macOS** and **7.10 seconds in Boxcrane** (6.95 s without Docker). Even booting a stopped VM from scratch with an empty Linux page cache (`bx start` + `bx exec` + clean + install) finished in **10.17 seconds** (**4.45×** faster than warm macOS).

[![Median time across seven runs. Boxcrane on M6 took 7.10 seconds, Ubuntu on Ryzen AI Max+ 395 took 11.10 seconds and macOS on M6 took 45.21 seconds. Lower is better.](benchmarks/git-pnpm/cycle.svg)](benchmarks/git-pnpm/README.md)

Most of the savings came from deleting files. `git clean` took **25.15 s on macOS** and **1.14 s in Boxcrane** (**22.1× faster**). Against Apple’s `container` 1.8.0 on the same Mac (12 vCPU, 12 GiB, Ubuntu 24.04), Boxcrane ran **1.45× faster** (6.95 s vs 10.09 s warm), used **2.3× less idle RAM** (279 MB vs 641 MB), **880 MB less peak RAM** (3.93 GB vs 4.81 GB), and burned **half the host CPU** across 7 runs (129.6 vs 262.7 CPU-seconds).

<details>
<summary>See the timings, cold-boot numbers, Apple container comparison and reproduction script</summary>

| System | Git clean | Warm pnpm install | Full cycle | Cold-boot 1st cycle | Idle RAM / CPU | Peak RAM | 7-run host CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Boxcrane · M6 (no Docker) | 1.09 s | 5.86 s | **6.95 s** | **10.17 s** *(0.62 s boot)* | **279 MB · 0.14%** | **3.93 GB** | **129.6 s** |
| Boxcrane · M6 (`--docker`) | 1.14 s | 5.96 s | **7.10 s** | — *(0.65 s boot)* | 783 MB · 0.35% | — | — |
| Apple `container` 1.8.0 · M6 | 1.99 s | 8.12 s | **10.09 s** | **11.51 s** *(0.54 s boot)* | 641 MB · 0.35% | 4.81 GB | 262.7 s |
| Ryzen AI Max+ 395 · Ubuntu | 2.86 s | 8.25 s | **11.10 s** | — | — | — | — |
| Native macOS · M6 · APFS | 25.15 s | 20.16 s | **45.21 s** | — | — | — | — |

Warm timings are medians of seven runs of [NullVoxPopuli’s benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223) (12 vCPUs, 12 GiB RAM; with 8 vCPUs Boxcrane took **7.22 s**). Cold-boot 1st cycle is the median of three full stop → start → clean → install runs with an empty Linux page cache. Apple `container` RAM includes its 5 always-on background daemons (36 MB); Boxcrane runs 0 daemons when stopped.

[All 21 runs (CSV)](benchmarks/git-pnpm/results.csv) · [Hardware, method, Apple container comparison and reproduction script](benchmarks/git-pnpm/README.md)

</details>

## Run your project in Linux

Keep your editor on the Mac and give each agent an Ubuntu workspace. Fork a running workspace to try another approach, then review the changes as a Git patch.

Run the [setup guide](engine/workspaces.md) once to build the signed Blood VM host, 16 KB Linux kernel, and 64 GiB sparse Ubuntu disk and install `bx` (`boxcrane machine`):

```sh
# From a Git checkout on the Mac, after starting dev in the setup guide
bx import dev .       # Copy the committed snapshot into Linux
bx agent dev          # Start Codex, then detach with Ctrl-B, D
bx diff dev           # Review the patch on the Mac
```

### Use Claude Code or Codex on your Mac

Run `engine/install-skills.sh` from this repository to [install the Boxcrane skill](engine/workspaces.md#install-agent-skills) for both clients. Open a new session in your project and start with `/boxcrane` in Claude Code or `$boxcrane` in Codex.

> Run this repo’s tests in a fresh Ubuntu workspace. Fix the failure there and show me the patch. Leave my Mac checkout untouched.

Boxcrane boots Linux directly through Apple’s Virtualization framework with a Blood host (`boxcrane-vm`) and Blood Linux PID 1 (`ramdisk`), with zero background daemons when stopped. You can also [open a disposable Alpine shell](engine/README.md) with `boxcrane vm`.

## 100% Blood

Everything in this repository — the CLI, live TUI, the Yard, Compose runner, MCP server, Virtualization host, Linux PID 1 init, and static site generator — is written in [Blood](https://github.com/anomalyco/blood).

Measured head-to-head on an M6 against the previous Go `0.7.0` release:

| Metric | Go 0.7.0 | Blood 0.8.0 | Change |
| --- | ---: | ---: | ---: |
| Binary size | 9.46 MB | **3.51 MB** | **2.7× smaller** |
| CLI cold start (`--version` / `--help`, 25-run median) | 3.25 ms | **1.63–1.65 ms** | **2.0× faster** |
| MCP server RSS (idle → after 60 calls) | 12.61 → 15.02 MB | **2.97 → 3.27 MB** | **4.2–4.6× less RAM** |
| MCP 60 JSON-RPC calls (`ping` + `tools/list`) | 2.25 ms | **0.79 ms** | **2.8× faster** |
| Live TUI `--demo` RSS (120×36 PTY) | 15.47 MB | **6.75 MB** | **2.3× less RAM** |
| The Yard `yard --demo` RSS (12 fps) | 20.11 MB | **7.22 MB** | **2.8× less RAM** |

## Install

The same Blood binary runs `machine` (Ubuntu workspaces), `vm` (Alpine VMs), and the terminal app for Apple's [`container`](https://github.com/apple/container) — live containers, [Docker Compose](#run-your-compose-files), `events`, and [throwaway agent sandboxes](#give-your-agent-a-computer).

[![CI](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml/badge.svg)](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/pzep1/boxcrane?color=3fb950)](https://github.com/pzep1/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Build from `main` on Apple silicon with [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23):

```sh
git clone https://github.com/pzep1/boxcrane.git && cd boxcrane
blood pkg fetch && blood build --release -o boxcrane
```

For Ubuntu workspaces (`bx`), follow [engine/workspaces.md](engine/workspaces.md) (`engine/agents.sh && engine/install-agents.sh`).

Or install the latest tagged release via Homebrew (`v0.7.0` is the prior Go release; `v0.8.0` switches Homebrew and GitHub Releases to the Blood binary + signed `boxcrane-vm`):

```sh
brew install pzep1/tap/boxcrane
```

Without Homebrew:

```sh
curl -fsSL https://raw.githubusercontent.com/pzep1/boxcrane/main/install.sh | sh
```

**To look around first, run `boxcrane --demo`** (or `blood run -- --demo` from source). It uses made-up containers, so you can press anything.

The container dashboard, Compose, and `sandbox` commands use Apple's `container`, which Homebrew installs alongside boxcrane (`container system start` once, then `boxcrane`). `boxcrane vm` and `boxcrane machine` (`bx`) do not need Apple's `container` or Docker Desktop.

<details>
<summary>Coming from lazycontainer?</summary>

boxcrane is the new name, since version 0.7.0. Homebrew needs to be told once:

```sh
brew update
brew trust --formula pzep1/tap/boxcrane
brew migrate lazycontainer
brew upgrade boxcrane
```

Your settings, theme and Compose containers carry over. If an agent uses the MCP server, add it again under the new name.

</details>

## See everything

<img src="docs/media/overview.png" alt="Containers with live load on the left, the selected one on the right" width="100%">

Containers, services, images, volumes, networks and machines are on the left with live load. The selected one is on the right: how to reach it, what it runs, its logs, stats, processes and environment.

| Key | |
| --- | --- |
| `ctrl+p` | find any action, container or theme by a few letters |
| `l` `e` | logs, shell |
| `s` `x` `ctrl+r` | start, stop, restart |
| `R` `a` `b` | run an image, pull, build |
| `ctrl+f` | search logs and output |
| `y` | the Yard |
| `?` | every key |

Values that look like secrets stay hidden until you press `v`, so screenshots are safe to share.

<img src="docs/media/yard.gif" alt="The Yard: every container is a stack of chips in its own colour" width="100%">

**The Yard** is your fleet as a container port. Each container is a stack in its own colour. A chip is a fixed amount of memory, white chips are CPU at work, and the chips passing underneath are network traffic.

## Give your agent a computer

Every Apple container is its own lightweight VM. That makes your Mac a good place to let an agent run things you would rather not run on the Mac itself.

<img src="docs/media/sandbox.png" alt="A sandbox with the agent that made it, its purpose, and every command it ran" width="100%">

Add it to Claude Code, or any agent that speaks MCP:

```sh
claude mcp add boxcrane -- boxcrane mcp
```

`boxcrane mcp --sandbox-only` keeps the agent to sandboxes, and `--read-only` lets it look but not change anything.

Or use it from a shell:

```sh
# a new VM, one command, gone
boxcrane sandbox run -- uname -a
boxcrane sandbox run --mount . --image python:3.13-slim -- python test.py

# or one that stays for several commands
boxcrane sandbox create --mount . --purpose "fix flaky test"
boxcrane sandbox exec NAME -- 'make && make test'
boxcrane sandbox snapshot NAME    # start others from this point
```

- **Quick.** A new VM, one command and cleaning up take about 0.7 seconds on an M6 once the image is there.
- **Tidy.** Sandboxes delete themselves when their time is up.
- **Careful.** Sandbox commands refuse to touch containers you made, and refuse to mount your home folder.
- **Visible.** You see which agent made a sandbox, why, and every command it ran.

`--offline` cuts off all networking. Without it, code in a sandbox can reach the internet and services on your Mac.

There is more for agents: `wait` for a port, a URL or a log line instead of sleeping, `diagnose` a failing container, and JSON from every command. See [the agent guide](docs/agent-guide.md).

## Run your Compose files

```sh
cd my-project && boxcrane up
```

Services find each other by name, dependencies are waited for until healthy, and running it again changes only what changed. No `sudo`, no extra tools. See [what is supported](docs/compose.md).

## Make it yours

Nine themes, your own commands, and a few settings. Pick a theme with `ctrl+p`, and see [configuration](docs/configuration.md) for the rest.

## Contributing

boxcrane is written 100% in [Blood](https://github.com/anomalyco/blood). Issues and pull requests are welcome. `blood run -- --demo` is all you need to start, and [CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the app by [lazydocker](https://github.com/jesseduffield/lazydocker). Licensed under the [MIT License](LICENSE).
