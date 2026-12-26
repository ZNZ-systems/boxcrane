<div align="center">

# boxcrane

**Linux development environments for Apple silicon Macs.**

[Website](https://pzep1.github.io/boxcrane/) · [Set up Ubuntu](engine/workspaces.md) · [Agent skills](engine/workspaces.md#install-agent-skills) · [Reproduce the benchmark](benchmarks/git-pnpm/README.md) · [Container dashboard](#install) · [Try the demo](https://pzep1.github.io/boxcrane/#dashboard)

</div>

## Git clean + pnpm install ran 6.4× faster on the same Mac

Cleaning and reinstalling dependencies across 35 framework projects took **45.21 seconds on macOS** and **7.10 seconds in Boxcrane**. We used the same M6 Mac and SSD for both tests, with a warm pnpm store.

[![Median time across seven runs. Boxcrane on M6 took 7.10 seconds, Ubuntu on Ryzen AI Max+ 395 took 11.10 seconds and macOS on M6 took 45.21 seconds. Lower is better.](benchmarks/git-pnpm/cycle.svg)](benchmarks/git-pnpm/README.md)

Most of the savings came from deleting files. `git clean` took **25.15 s on macOS** and **1.14 s in Boxcrane** (**22.1× faster**). The Ubuntu VM ran Boxcrane’s 16 KB-page Apple silicon Linux kernel and kept the checkout and pnpm store together on its ext4 disk.

<details>
<summary>See the timings and reproduce the test</summary>

| System | Git clean | Warm pnpm install | Full cycle |
| --- | ---: | ---: | ---: |
| Boxcrane · M6 · Ubuntu arm64 | 1.14 s | 5.96 s | **7.10 s** |
| Ryzen AI Max+ 395 · Ubuntu x86-64 | 2.86 s | 8.25 s | **11.10 s** |
| Native macOS · M6 · APFS | 25.15 s | 20.16 s | **45.21 s** |

These are the medians of seven runs of [NullVoxPopuli’s benchmark](https://github.com/NullVoxPopuli/disk-perf-git-and-pnpm/tree/076ac40da88dbdc37b3a5a8901934b5e7f67b223). We added the two phases within each run before taking the median. The Boxcrane VM used 12 vCPUs and 12 GiB of the Mac’s 24 GiB (matching macOS’s 12 cores; with 8 vCPUs it took **7.22 s**). The 6.4× result applies to this warm dependency workflow. VM startup and the first download are excluded.

[All 21 runs (CSV)](benchmarks/git-pnpm/results.csv) · [Hardware, method and reproduction script](benchmarks/git-pnpm/README.md)

</details>

## Run your project in Linux

Keep your editor on the Mac and give each agent an Ubuntu workspace. Fork a running workspace to try another approach, then review the changes as a Git patch.

**[Build the workspace preview from source](engine/workspaces.md)** to get the `bx` commands below. The Homebrew release below ships the container dashboard.

```sh
# From a Git checkout on the Mac, after starting dev in the setup guide
bx import dev .       # Copy the committed snapshot into Linux
bx agent dev          # Start Codex, then detach with Ctrl-B, D
bx diff dev           # Review the patch on the Mac
```

### Use Claude Code or Codex on your Mac

Run `engine/install-skills.sh` from this repository to [install the Boxcrane skill](engine/workspaces.md#install-agent-skills) for both clients. Open a new session in your project and start with `/boxcrane` in Claude Code or `$boxcrane` in Codex.

> Run this repo’s tests in a fresh Ubuntu workspace. Fix the failure there and show me the patch. Leave my Mac checkout untouched.

Boxcrane boots Linux through Apple’s Virtualization framework. You can also [open a disposable Alpine shell](engine/README.md).

## Install

The released terminal app for Apple's [`container`](https://github.com/apple/container) shows live containers, runs [Docker Compose files](#run-your-compose-files) and gives [coding agents](#give-your-agent-a-computer) throwaway sandboxes.

[![CI](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml/badge.svg)](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/pzep1/boxcrane?color=3fb950)](https://github.com/pzep1/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

```sh
brew install pzep1/tap/boxcrane
```

Without Homebrew:

```sh
curl -fsSL https://raw.githubusercontent.com/pzep1/boxcrane/main/install.sh | sh
```

**To look around first, [try it in your browser](https://pzep1.github.io/boxcrane/#dashboard)** or run `boxcrane --demo`. Both use made-up containers, so you can press anything.

For real containers you need an Apple silicon Mac and Apple's `container`, which Homebrew installs along with boxcrane. Start its services once with `container system start`, then run `boxcrane`.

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

**The Yard** is your fleet as a container port. Each container is a stack in its own colour. A chip is a fixed amount of memory, white chips are CPU at work, and the chips passing underneath are network traffic. In terminals that can show images, such as Ghostty and Kitty, the chips are pictures. Other terminals get a version made of characters.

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

Issues and pull requests are welcome. `go run ./cmd/boxcrane --demo` is all you need to start, and [CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the app by [lazydocker](https://github.com/jesseduffield/lazydocker). Licensed under the [MIT License](LICENSE). The bundled font, JetBrains Mono, has [its own license](internal/raster/fonts/OFL.txt).
