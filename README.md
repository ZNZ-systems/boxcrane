<div align="center">

# boxcrane

**Turn your Mac into a container port.**

A terminal app for Apple's [`container`](https://github.com/apple/container), in the spirit of lazydocker. See your containers live, run your Docker Compose files, and give coding agents throwaway Linux VMs to work in.

**[Try it in your browser](https://pzep1.github.io/boxcrane)** · [Install](#install) · [For agents](#give-your-agent-a-computer) · [Compose](#run-your-compose-files) · [Configuration](docs/configuration.md)

<img src="docs/media/yard.gif" alt="The Yard: every container is a stack of chips in its own colour" width="100%">

[![CI](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml/badge.svg)](https://github.com/pzep1/boxcrane/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/pzep1/boxcrane?color=3fb950)](https://github.com/pzep1/boxcrane/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

**[Run coding agents in Ubuntu on your Mac](engine/workspaces.md)** · Source preview for Apple silicon

Give each agent a Linux working tree, run Docker Compose and fork a running workspace for a second approach. Review the result as a Git patch. The Blood engine runs independently of Apple's container service. The Homebrew release below still uses it.

```sh
# After the one-time setup, from a Git checkout
bx start dev --docker
bx import dev .
bx agent dev
# Back on the Mac after detaching with Ctrl-B, D
bx diff dev
```

For a disposable Alpine shell, see [the lightweight VM guide](engine/README.md).

## Install

```sh
brew install pzep1/tap/boxcrane
```

Without Homebrew:

```sh
curl -fsSL https://raw.githubusercontent.com/pzep1/boxcrane/main/install.sh | sh
```

**To look around first, [try it in your browser](https://pzep1.github.io/boxcrane)** or run `boxcrane --demo`. Both use made-up containers, so you can press anything.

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
