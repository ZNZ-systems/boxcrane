# boxcrane in Blood

A rewrite of boxcrane in [Blood](https://github.com/anomalyco/blood). The goal is to run fully on Blood, and to be faster, lighter and better than the Go version. The Go version is the one people install until this one does everything it does.

```sh
cd blood
blood pkg fetch
blood check && blood test
blood build -o boxcrane && ./boxcrane --help
```

`package.blood` pins the compiler. Blood changes often, so raise the pin on purpose and in its own commit.

For the native VM preview on Apple silicon, run [engine/setup.sh](../engine/README.md) from the repository root. Use `engine/out/boxcrane vm` so the signed host and disk are next to the CLI.

## What works

| Part | State |
| --- | --- |
| [`machine`](../engine/workspaces.md) | persistent Ubuntu VMs, SSH, Codex, Git import and patch export, live disk forks, optional Docker in Linux |
| `vm` | native Alpine shell, persistent disks, clones, pipes, read-only shares, NAT and local TCP forwarding |
| `status`, `ps`, `logs`, `wait`, `diagnose`, `guide` | done |
| `sandbox` and all nine of its commands | done |
| MCP server, all 13 tools | done |
| Activity journal, clean-up of overdue sandboxes | done |
| Compose: `up` and `down` | done |
| Interface | live load, logs, actions and resource views |
| `events` | not started |
| Themes, configuration, command palette, search | implemented |
| The Yard, pictures in the terminal | not started |
| Demo in the browser | not started, and not yet known to work |

## Earlier measurements before the live interface

Measured on an M6 with macOS 27.2 and `container` 1.8.0, both versions taking turns, medians. Go is release 0.7.0.

| | Go | Blood |
| --- | --- | --- |
| Program size | 9.5 MB | 2.8 MB |
| MCP server's memory, idle | 5.4 MB | 1.2 MB |
| MCP server's memory after 60 calls | 9.5 MB | 1.9 MB |
| `ps --json` | 12.5 ms | 10.4 ms |
| `sandbox run -- true` | 649 ms | 603 ms |
| `up`, three services that wait for each other | 2.9 s | 2.5 s |

Not yet a fair comparison for size: the Go version also holds the whole interface. `up` gains by looking sooner whether a service is healthy. Starting services at the same time gains nothing, because Apple's service boots one VM after another. Of `ps`, 9 ms are Apple's own CLI. Of `sandbox run`, about 600 ms are: boot 470, run 55, delete 90. No language makes those shorter.

The scripts in `compare/` run both versions side by side on real containers. Use them after every change; they create and remove containers whose names start with `cmp`, `life`, `slow`, `files`, `other`, `shop`, `swap`, `mine`, `migrate` and `sick`. Published ports have to work for `compose.py`: macOS asks once whether `container-runtime-linux` may use the local network, and until someone allows it, no port answers.

```sh
compare/commands.sh                                  # about 100 commands, same output
python3 compare/mcp.py GO_BINARY ./boxcrane          # same messages, same answers
python3 compare/interrupt.py GO_BINARY ./boxcrane    # Ctrl-C and friends leave nothing behind
python3 compare/compose.py GO_BINARY ./boxcrane      # real projects, same containers
```

They still differ in the wording of a few mistakes, and in three places where Go is wrong: it takes `/dev/null` for a terminal, writes `-tail` for `--tail`, and cuts a value in `.env` at an escaped quote. A project started by one version is recognised by the other, and nothing gets replaced.

## How it is put together

- `container.blood` reaches Apple's CLI through the service `Cli`. Tests put a fake in its place, so `blood test` needs no containers.
- `sandbox.blood` and `fleet.blood` are the operations. `cli.blood` and `tools.blood` are thin layers over them, for people and for agents.
- `compose_node.blood` reads the YAML, `compose.blood` turns it into services and their commands, and `project.blood` starts and stops them.
- `Halt` tells a running operation that nobody waits for it any more: after Ctrl-C, or when an agent cancels a call. Clean-up sets `finish` and runs anyway.
- `main.blood` runs a command in a task and waits for signals next to it, without polling.
