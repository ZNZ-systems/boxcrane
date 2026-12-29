<div align="center">

<img src="docs/media/icon.png" alt="" width="88">

# boxcrane

### Give every coding agent its own Linux workspace. On your Mac.

Agents work on a copy. You review a patch. Your checkout stays untouched.

**87 ms** to a running Ubuntu VM · **7.5 ms** to fork a workspace · **0 MB** when nothing runs

[![CI](https://img.shields.io/github/check-runs/ZNZ-systems/boxcrane/main?nameFilter=CI%20%2F%20test&label=CI)](https://github.com/ZNZ-systems/boxcrane/commits/main)
[![Release](https://img.shields.io/github/v/release/ZNZ-systems/boxcrane?color=3fb950)](https://github.com/ZNZ-systems/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Website](https://znz-systems.github.io/boxcrane/) · [Get started](#get-started) · [Benchmarks](#how-fast-is-it) · [Workspaces guide](engine/workspaces.md) · [Agent guide](docs/agent-guide.md)

<img src="docs/media/yard.gif" alt="The Yard, a live view in the terminal: a crane stacks coloured chips, and every stack is a workspace" width="100%">

<sub>The Yard, with demo data. Every stack is a workspace, and every chip is 16 MB of its memory. Try it with <code>boxcrane --demo</code>, no VM needed.</sub>

</div>

## Get started

You need a Mac with Apple silicon and macOS 15 or later.

```sh
brew install pzep1/tap/boxcrane
bx init                      # downloads Linux and installs the agent skill, once
bx start dev                 # with --docker if you need Docker
```

Then, in any Git checkout:

```sh
bx import dev .              # copies your last commit into Linux
bx run dev -- npm test       # runs there, not on your Mac
bx diff dev                  # shows what changed, as a patch
```

Or let your agent do it. `bx init` teaches Claude Code, Codex, Cursor and Gemini CLI how to use boxcrane:

> `/boxcrane` Run this repo's tests in a fresh Ubuntu workspace, fix the failure there, and show me the patch. Leave my checkout untouched.

## How it works

```text
  your Mac                              Linux

  ~/code/app  ─────  bx import  ─────▶  a copy for agent A
  (untouched)                           a copy for agent B
                                              │
  you review  ◀────  bx diff  ──────────  a patch from each
```

Your editor, your logins and your Git history stay on the Mac. Installs, builds, tests and Docker run in Ubuntu 24.04.

## Why boxcrane

- **Run many agents at once.** `bx ws fork` gives the next agent its own copy in 7.5 ms. They share one VM, so another agent needs no extra VM memory.
- **Installs that fly.** `git clean` and `pnpm install` for 35 projects take 6.83 s in boxcrane and 45.21 s in macOS, on the same Mac.
- **Docker without Docker Desktop.** `bx start dev --docker` gives a workspace Docker Engine, Buildx and Compose.
- **Nothing runs behind your back.** There is no daemon. Stop your workspaces, and boxcrane uses no memory at all.
- **Its own hypervisor.** No QEMU, no Lima, no wrapper around another tool. The command line tool is 4.2 MB.

## What do you want to do?

| I want to | Run |
| --- | --- |
| Try a second idea in a copy of the VM | `bx fork dev idea-2` and `bx start idea-2` |
| Give several agents one VM | `bx ws import dev agent-a .` and `bx ws fork dev agent-a agent-b` |
| Open a server from Linux on my Mac | `bx forward dev 8080:3000` |
| Run the `compose.yaml` in this folder, with its ports on my Mac | `boxcrane up` ([more](docs/compose.md)) |
| Use Docker Compose, in a workspace started with `--docker` | `bx run dev -- docker compose up -d` |
| Run one command in a throwaway VM, without a network | `boxcrane vm -- uname -a` |
| See everything live | `boxcrane`, then `y` for the Yard |
| Use the Mac mini in the corner | `bx remote add mini user@mac-mini` and `bx --host mini start dev` |
| Connect an agent over MCP | `claude mcp add boxcrane -- boxcrane mcp` |
| Move agents to AWS when the Mac is full | [an EC2 server](examples/remote-ec2/README.md) or [Lambda MicroVMs](examples/lambda-microvm/README.md) |

## How fast is it?

Five Linux runtimes on one Apple M6 Mac mini. The chart also shows macOS itself and a Linux PC:

[![Median time of git clean and pnpm install. Boxcrane 6.83 s, Colima 9.11 s, Apple container 10.34 s, a Ryzen Linux PC 11.10 s, Docker Desktop 11.63 s, OrbStack 12.00 s, macOS itself 45.21 s. Lower is better.](benchmarks/git-pnpm/cycle.svg)](benchmarks/git-pnpm/README.md)

| | Boxcrane 0.9.0 | OrbStack 2.3.2 | Apple `container` 1.8 | Colima 0.10.3 | Docker Desktop 4.103 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Start from nothing, run a command | **87 ms** | 420 ms | 746 ms | 7,445 ms | 1,561 ms |
| Run a command in a running VM | **2.9 ms** | 10.3 ms | 44.7 ms | 23.8 ms | 21.4 ms |
| Throwaway Alpine | **19 ms** | 52 ms | 528 ms | 114 ms | 121 ms |
| Forward a port, Mac to Linux | **13.3 GB/s** | 11.8 GB/s | 5.4 GB/s | 0.6 GB/s | 0.5 GB/s |
| Memory without a VM or container | **0 MB** | 177 MB | 17 MB | **0 MB** | 1,302 MB |
| Memory with Docker and one container | **231 MB** | 273 MB | not measured | 903 MB | 1,320 MB |

We measured this ourselves. Times are medians, and memory is the lower end of the range. Docker Desktop uses its 1,302 MB while it is open without a container, and nothing once you quit it. [The scripts, the method and all numbers](benchmarks/mac-5way/README.md) are in the repo, also those where others win. Run them on your Mac, and open an issue if you get something else.

## And when the Mac is full?

The same steps, import, run and diff, also work on AWS. These are examples and not part of `bx`, and the machines are AWS's.

| | Your Mac | [Lambda MicroVM](examples/lambda-microvm/README.md) | [EC2 server](examples/remote-ec2/README.md) |
| --- | --- | --- | --- |
| Good for | everyday work | short tasks, many at once | a machine that stays on |
| Each agent gets | a VM, or a workspace in a shared one | a VM of its own | a Linux user of its own |
| Runs `linux/amd64` | no | yes | no, the example is arm64 |
| Lasts | as long as you like | up to 8 hours | until you delete it |
| Can pause with programs running | no | yes | no |
| Price | your Mac | $0.16 per hour, 1 vCPU | from $0.04 per hour, 2 vCPUs |

Choose by what you need, not by speed. Both take longer than a new Mac, and the reasons have little to do with boxcrane:

- **CPU.** Our test, `git clean` and `pnpm install`, keeps about two CPUs busy. On Lambda, four times the CPUs and memory made it only 18% faster.
- **Disk.** That of a Mac is built in. That of an EC2 server is on the network and has a limit. A faster one halved the time of our build.
- **Distance.** Each command travels to AWS and back.

What we measured: [Lambda](benchmarks/lambda-microvm/README.md), [EC2](benchmarks/remote-ec2/README.md).

## Good to know

- **It copies, it does not mount.** That is why it is fast, and why an agent in a workspace cannot touch your checkout. `bx import` takes your last commit, so commit first. It also takes any secrets that are committed.
- **arm64 only.** Boxcrane runs no x86 programs. For `linux/amd64` use [the Lambda example](examples/lambda-microvm/README.md).
- **Agents in one VM are kept from accidents, not from attacks.** `bx ws exec --isolated` hides the other workspaces, but it is [not a security boundary](docs/workspaces.md#what---isolated-does). Give code that you do not trust a VM of its own, and start that with `BOXCRANE_VM=vz`.
- **After a power cut**, the last moments of a running workspace can be missing on macOS 27 and later. Files that were synced before are safe.

<details>
<summary><b>Other ways to install, and upgrades</b></summary>

Without Homebrew:

```sh
curl -fsSL https://raw.githubusercontent.com/ZNZ-systems/boxcrane/main/install.sh | sh
bx init
```

From source, with [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23) on Apple silicon:

```sh
git clone https://github.com/ZNZ-systems/boxcrane.git && cd boxcrane
brew install lld e2fsprogs
engine/agents.sh && engine/install-agents.sh && engine/install-skills.sh
```

From v0.8, for the new kernel: `brew upgrade boxcrane && bx init --force`

From lazycontainer, the name before v0.7:

```sh
brew update
brew trust --formula pzep1/tap/boxcrane
brew migrate lazycontainer
brew upgrade boxcrane
```

</details>

<details>
<summary><b>The agent skill, for each agent</b></summary>

`bx init` installs [the skill](skills/boxcrane/SKILL.md) for Claude Code and Codex, and for Cursor and Gemini CLI if you have them.

```sh
bx init --skills-only --force          # only refreshes the skill
npx skills add ZNZ-systems/boxcrane    # for OpenCode, Windsurf, Cline and others
boxcrane guide --skill                 # prints it, for an agent of your own
```

Over MCP, `boxcrane mcp --sandbox-only` offers only throwaway sandboxes, and `--read-only` only tools that change nothing.

</details>

<details>
<summary><b>Under the hood</b></summary>

- On macOS 27 and later, boxcrane runs its own virtual machine monitor on Hypervisor.framework. On macOS 15 to 26 it uses Apple's Virtualization.framework. `BOXCRANE_VM=vz` chooses Apple's on any version, and its devices then run in Apple's sandbox.
- The command line tool, the hypervisor, the first process in Linux, the terminal UI, the MCP server and the website generator are written in [Blood](https://github.com/anomalyco/blood). Two declarations for the linker are C.
- The kernel is Linux 6.18.71 with 16 KB pages, tuned for Apple silicon.
- On macOS 27 and later, forwarded ports go through memory that the Mac and Linux share.
- A stopped workspace gives the space of deleted files back to macOS.

[How the engine works](engine/README.md) · [Workspaces in depth](engine/workspaces.md) · [Settings](docs/configuration.md)

</details>

## Contributing

You can work on most of boxcrane without starting a VM. `blood run -- --demo` opens the interface with made-up data. [CONTRIBUTING.md](CONTRIBUTING.md) shows the way around. Bug reports and benchmarks from other Macs help too.

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the terminal UI by [lazydocker](https://github.com/jesseduffield/lazydocker). [MIT License](LICENSE).
