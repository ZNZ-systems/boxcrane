# boxcrane in Blood

A rewrite of boxcrane in [Blood](https://github.com/anomalyco/blood). The Go version in the rest of this repository is the one people install, until this one does everything it does.

```sh
cd blood
blood test
blood build -o boxcrane && ./boxcrane --demo
```

`package.blood` pins the compiler. Blood changes often, so raise the pin on purpose and in its own commit.

| Part | State |
| --- | --- |
| `ps`, `sandbox list`, with `--json` | done, prints exactly what the Go version prints |
| `sandbox run` | works; `--mount`, `--env`, `--cpus` and `--memory` are missing |
| Interface | first screen, from one look at the containers; no live load, logs or actions |
| `sandbox create`, `exec`, `shell`, `write`, `read`, `snapshot`, `rm` | not started |
| Sandboxes past their time are removed from outside | not started |
| Activity journal | not started |
| `status`, `logs`, `wait`, `diagnose`, `events` | not started |
| MCP server | not started |
| Compose | not started |
| Themes, configuration, command palette, search | not started |
| The Yard, pictures in the terminal | not started |
| Demo in the browser | not started, and not yet known to work |

`ops.blood` reaches Apple's `container` only through the service `Cli`. Tests put a fake in its place, so `blood test` needs no Mac with containers.

To compare with the Go version on real containers:

```sh
diff <(boxcrane ps --json) <(./boxcrane ps --json)
```
