<div align="center">

# lazycontainer

**Apple containers, for you and your agents.**

A fast terminal app for Apple's [`container`](https://github.com/apple/container), with working Compose and throwaway Linux VMs for coding agents.

<img src="docs/media/yard.gif" alt="The Yard: every container is a stack of chips in its own colour" width="100%">

[![CI](https://github.com/pzep1/lazycontainer/actions/workflows/ci.yml/badge.svg)](https://github.com/pzep1/lazycontainer/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/pzep1/lazycontainer?color=3fb950)](https://github.com/pzep1/lazycontainer/releases)
[![License: GPL v3](https://img.shields.io/badge/license-GPLv3-blue)](LICENSE)

</div>

## Install

```sh
brew install pzep1/lazycont/lazycontainer
```

Use the full name. Plain `brew install lazycontainer` is a different project.

Without Homebrew:

```sh
curl -fsSL https://raw.githubusercontent.com/pzep1/lazycontainer/main/install.sh | sh
```

It needs an Apple silicon Mac and Apple's `container`. **To look around first, run `lazycontainer --demo`.** That uses made-up containers and needs nothing else installed.

## See everything

<img src="docs/media/overview.png" alt="Containers with live load on the left, the selected one on the right" width="100%">

Run `lazycontainer`. Containers, services, images, volumes, networks and machines are on the left with live load. The selected one is on the right: how to reach it, what it runs, its logs, stats, processes and environment.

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

**The Yard** is your fleet as a container port. Each container is a stack in its own colour. A chip is a fixed amount of memory, white chips are CPU at work, and the chips passing underneath are network traffic. In terminals that can show images, such as Ghostty and Kitty, the chips are pictures. Other terminals get a version made of characters.

## Give your agent a computer

Every Apple container is its own lightweight VM. That makes your Mac a good place to let an agent run things you would rather not run on the Mac itself.

<img src="docs/media/sandbox.png" alt="A sandbox with the agent that made it, its purpose, and every command it ran" width="100%">

Add it to Claude Code, or any agent that speaks MCP:

```sh
claude mcp add lazycontainer -- lazycontainer mcp
```

Or use it from a shell:

```sh
lazycontainer sandbox run -- uname -a                        # new VM, one command, gone
lazycontainer sandbox run --mount . --image python:3.13-slim -- python test.py
lazycontainer sandbox create --mount . --purpose "fix flaky test"
lazycontainer sandbox snapshot NAME                          # start others from this point
```

- **Quick.** A new VM, one command and cleaning up take about 0.6 seconds on an M6 once the image is there.
- **Tidy.** Sandboxes delete themselves when their time is up.
- **Careful.** Sandbox commands refuse to touch containers you made, and refuse to mount your home folder.
- **Visible.** You see which agent made a sandbox, why, and every command it ran.

`--offline` cuts off all networking. Without it, code in a sandbox can reach the internet and services on your Mac.

There is more for agents: `wait` for a port, a URL or a log line instead of sleeping, `diagnose` a failing container, and JSON from every command. See [the agent guide](docs/agents.md).

## Run your Compose files

```sh
cd my-project && lazycontainer up
```

Services find each other by name, dependencies are waited for until healthy, and running it again changes only what changed. No `sudo`, no extra tools. See [what is supported](docs/compose.md).

## Make it yours

Nine themes, your own commands, and a few settings. Pick a theme with `ctrl+p`, and see [configuration](docs/configuration.md) for the rest.

## Contributing

Issues and pull requests are welcome. `go run ./cmd/lazycontainer --demo` is all you need to start, and [CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

The Yard was inspired by [terminal-activity](https://github.com/govijr/terminal-activity), and the app by [lazydocker](https://github.com/jesseduffield/lazydocker). Licensed under the [GPL v3 or later](LICENSE).
