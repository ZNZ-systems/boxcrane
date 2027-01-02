---
name: boxcrane
description: Run, build, test, debug, and isolate Linux workloads on Apple silicon Macs using Boxcrane (`bx`, `boxcrane vm`, `boxcrane sandbox`, `bx ws`, `bx remote`, and `boxcrane mcp`). Use when the user mentions Boxcrane or `bx`, asks to run code, builds, tests, or Docker in a Linux VM or sandbox on macOS, wants parallel isolated workspaces (`bx ws`), needs port forwarding, wants to inspect or diagnose running VMs, or asks to review and apply patches from a Linux workspace without touching their Mac checkout.
---

# Boxcrane

Keep the agent and its credentials on the Mac. Run builds, installs, Docker, and tests on a Linux VM disk. If you are already inside the intended Linux guest, work directly in `~/project` (or `~/workspaces/<ws>`) and leave host commands to the Mac.

## Pick the right mode

| Need | Command | Notes |
| --- | --- | --- |
| Quick one-off Linux command (~19 ms) | `boxcrane vm -- CMD` | Throwaway Alpine VM; offline & zero Mac files by default (`--net`, `--share DIR`, `--publish H:G`, `--name NAME`) |
| Persistent Ubuntu 24.04 + Docker workspace | `bx start NAME [--docker]` + `bx import NAME .` + `bx run NAME -- CMD` | Full crash-safe ext4 disk, `sudo`, tmux, `bx forward`, `bx diff` |
| Parallel agents sharing RAM, caches & Docker | `bx ws import VM WS .` / `bx ws fork VM A B` / `bx ws exec VM WS --isolated -- CMD` | 0 MB extra VM RAM; `--isolated` hides sibling workspaces & processes |
| TTL-managed throwaway VM with JSON output | `boxcrane sandbox run --json -- CMD` (or `create`/`exec`/`write`/`read`/`rm`) | Offline unless `--net`, auto-expires (`--ttl`, default `1h`), refuses to touch non-sandboxes |

## Isolation and safety rules

- Every VM boots its own arm64 Linux kernel and sees no Mac files unless explicitly attached (`--share` / `--mount`).
- **Untrusted code:** on macOS 27+, Boxcrane's pure-Blood HVF VMM emulates virtio devices in `boxcrane-vm` with user rights. Prefix **`BOXCRANE_VM=vz`** when running untrusted code so devices run inside Apple's sandboxed `Virtualization.framework` XPC process (`macOS 15–26` and `--share` select `vz` automatically).
- **`bx ws --isolated`** prevents accidental interference between sibling agents (hides other workspaces, `~/project`, and other processes; private `/tmp`; disables `sudo`; ends background processes with `CMD`). Home caches, network ports, and Docker remain shared — it is not a security boundary. Use separate VMs (`bx fork` or `BOXCRANE_VM=vz`) when isolation is required.
- Never auto-commit, stash, or modify the user's Mac checkout unless explicitly asked. Never delete a VM disk (`bx rm`, `boxcrane vm rm`) without authorization.

## 1. Persistent Ubuntu workspaces (`bx` / `boxcrane machine`)

First check what is already running on the Mac (or target a configured Mac mini with `bx --host NAME ...` / `BX_HOST=NAME` after checking `bx remote list --json`):

```sh
bx list --json
```

If images or SSH config are missing on first use, run `bx init` (downloads and SHA-256 verifies the 16 KB Linux kernel + Ubuntu 24.04 and Alpine images, writes `~/.ssh/config.d/boxcrane` for `Host bx-*`, and installs skills).

- **Existing workspace:** start it only if stopped (`bx start NAME`). Check `bx run NAME -- git status --short --branch` before editing and preserve existing changes. Remember `bx import` is a snapshot, so Mac and guest can diverge.
- **New workspace:** inspect `git status --short` and `git rev-parse HEAD` in the Mac repo first. `bx import` copies **committed `HEAD` only** (including tracked secrets; excluding local edits, Git history, remotes, submodule contents, and export-ignored files; Git LFS may leave pointers). Resolve missing uncommitted files with the user before proceeding.
- Pick an unused name (1–48 lowercase letters, digits, or hyphens; no leading hyphen). Add `--docker` to `bx start` if Docker or Compose is needed; pass `--cpus N --memory MiB` for large builds.

```sh
bx start task-1 --docker
bx import task-1 .
bx run task-1 -- git status --short --branch
```

Import once per fresh VM. To branch off a prepared disk, run `bx fork task-1 task-2 && bx start task-2` and skip import (forks copy disk state including prior edits and credentials; live forks are crash-consistent — quiesce databases when a clean snapshot matters).

### Working inside Linux

- Use `bx run NAME -- CMD...` (runs in `~/project`) or `bx exec NAME -- CMD...` (runs in guest `$HOME`).
- Keep shell pipelines, redirects, and variable expansion inside Linux with a single-quoted script: `bx run NAME -- bash -lc 'pwd && npm test'`.
- Host file-edit tools target the Mac; send edits into Linux via stdin or `git apply`:

```sh
bx run task-1 -- git apply --check < change.patch
bx run task-1 -- git apply < change.patch
```

- When running a host shell script read from stdin, redirect unrelated `bx run`/`bx exec` calls from `</dev/null` so SSH does not consume the script.
- Guest facts: `linux/arm64`, outbound NAT networking, passwordless `sudo`, no `systemd`. Use guest `tmux` (or `bx shell NAME`) for persistent sessions. Only use `bx agent NAME` if the user specifically asks for an interactive Codex session inside Linux.
- **Port forwarding (shared-ring fast path):**

```sh
bx forward task-1 8080:3000        # localhost:8080 -> guest :3000
bx forward task-1 --list
bx forward task-1 --stop 8080
```

## 2. Parallel shared-VM workspaces (`bx ws`)

When multiple agents work in parallel and should share one VM's RAM, Linux page cache, pnpm/cargo/uv store, and Docker engine (0 MB extra VM RAM):

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b
bx ws exec dev agent-a --isolated -- npm test
bx ws exec dev agent-b --isolated -- make test
bx ws list dev --json
bx ws diff dev agent-b | git apply --check
```

## 3. Ephemeral Linux VMs (`boxcrane vm`) and sandboxes (`boxcrane sandbox`)

For instant ~19 ms one-off Linux runs (Alpine, offline by default, discarded on exit):

```sh
boxcrane vm -- uname -a
boxcrane vm --share . -- ls -la /workspace        # read-only Mac folder at /workspace
boxcrane vm --name dev --net -- apk add git       # persistent named Alpine VM
boxcrane vm --publish 8080:8000 -- ./server       # forward TCP port even offline
BOXCRANE_VM=vz boxcrane vm -- ./untrusted         # Apple XPC sandboxed device process
```

For structured JSON output, timeouts, and TTL auto-cleanup (`boxcrane sandbox`):

```sh
boxcrane sandbox run --json --timeout 2m -- uname -a
boxcrane sandbox create --json --net --ttl 1h --purpose "repro flaky test"
boxcrane sandbox exec NAME --json -- 'apt-get update && apt-get install -y jq'
boxcrane sandbox write NAME /tmp/input.txt < local.txt
boxcrane sandbox read NAME /tmp/output.txt
boxcrane sandbox rm NAME
boxcrane sandbox run --image node:22 --mount . --env CI=1 -- npm test   # Docker image; folder is copied to /workspace
boxcrane sandbox snapshot NAME ready              # then: sandbox create --image ready
```

- Sandboxes are offline by default. Add `--net` to `create` or `run` (`"network": true` over MCP) to download anything. Up to v0.10.0 every sandbox had a network, so older scripts may need `--net`.
- A Docker image is downloaded once and cached as a disk. It needs `/bin/sh`, and commands run as the image's user (root otherwise).
- A snapshot holds the whole disk, copied folders included, but not the network setting. Pass `--net` again when starting from it.
- `--full --net` gives the older full workspace with SSH. Snapshots of older image sandboxes and snapshots with a GPU need `--net`.

## 4. Inspect, wait, diagnose, Compose, and MCP

Add `--json` to any CLI command for structured output (exit codes: `0` ok, `2` invalid, `3` not_found, `4` timeout, `5` cli_missing, `1` failed; `sandbox run`/`exec` return the guest command's exit code):

```sh
boxcrane ps --json                                # instant workspace/container list
boxcrane status --json                            # live Linux /proc CPU, RAM, net & disk
boxcrane logs NAME --tail 200 --grep 'error|warn' # add --boot for VM boot log
boxcrane wait NAME --port 5432 --timeout 30s      # or --for running|stopped | --http /health | --log REGEX
boxcrane diagnose NAME --json                     # state, findings, logs, boot log, ports
boxcrane up                                       # run compose.yaml in its own workspace; again after edits, files are copies
boxcrane down                                     # stop & remove its containers; --volumes deletes data
boxcrane mcp                                      # MCP server (--sandbox-only | --read-only)
```

## 5. Return the work cleanly (`bx diff`)

Run on the Mac from the original checkout (use `bx ws diff VM WS` for shared-VM workspaces):

```sh
patch=$(mktemp)
bx diff task-1 > "$patch" && {
  if test -s "$patch"; then
    git apply --stat "$patch" && git apply --check "$patch"
  fi
}
```

Inspect the patch before sharing or applying it — it includes commits, edits, deletions, binary changes, and new non-ignored files since import (including inherited fork changes). Check for generated files or secrets. Only run `git apply "$patch"` when the user asks and host `git status` is safe; otherwise leave the Mac checkout untouched and report the workspace name, commands/tests run, real exit codes, patch path, and any conflicts. Preserve workspaces with pending work.
