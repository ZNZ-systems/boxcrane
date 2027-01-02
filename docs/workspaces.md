# Ubuntu workspaces on Apple silicon (`bx`)

Keep your editor and model credentials on macOS while running package installs, compilers, Docker Engine, and coding agents on a persistent Linux ext4 disk powered by Boxcrane's 16 KB-page Linux 6.18.71 kernel.

## Three-command setup

```sh
brew install pzep1/tap/boxcrane
bx init
bx start dev --docker
```

`bx init` downloads and SHA-256 verifies the prebuilt 16 KB Linux kernel, the Ubuntu 24.04 ARM64 sparse image and the small Alpine image of `boxcrane vm`, writes `~/.ssh/config.d/boxcrane` (`Host bx-*` with `Include` in `~/.ssh/config`), and installs the `/boxcrane` (Claude Code) and `$boxcrane` (Codex) skills automatically.

To build the kernel, Ubuntu disk, and signed Blood binaries from source instead, see [engine/workspaces.md](https://github.com/ZNZ-systems/boxcrane/blob/main/engine/workspaces.md).

## Docker on your Mac

`bx init` also registers a Docker context named `boxcrane`. With the `docker` command installed on your Mac and no other Docker set up, this is all it takes:

```sh
docker run --rm alpine echo hello
```

The context leads to `~/.boxcrane/docker.sock`, which launchd holds. The first command starts the workspace `docker`. After five minutes in which no command runs, no container runs and nobody works inside that workspace, it stops. Then no Boxcrane process is left. Images, volumes and stopped containers stay on its disk.

```sh
bx docker status               # whether it is set up and running
bx docker setup --use          # make boxcrane the current Docker context
bx docker setup --idle 30m     # wait longer before stopping (1s to 24h)
bx docker remove               # remove the context and the socket
```

- **Your other Docker keeps its place.** `boxcrane` becomes the current context only if you have chosen no context, have no other contexts, have neither `DOCKER_HOST` nor `DOCKER_CONTEXT` set, and there is no `/var/run/docker.sock`. Otherwise use `docker --context boxcrane ...` or switch with `bx docker setup --use`. A later `bx init` never changes the context you chose.
- `bx init --no-docker` skips this setup. A later `bx init` without that option sets it up again, also after `bx docker remove`.
- `bx docker remove` stops the workspace if a `docker` command started it, and gives back the context that was current before. The disk stays until `bx rm docker --yes`. Changing `--idle` stops such a workspace too. One that you started with `bx start` keeps running until `bx stop docker`.
- To change CPUs or memory, run `bx stop docker` and `bx start docker --cpus 8 --memory 16384 --docker` once. A workspace that you started with `bx start` is used, but not stopped when idle. `BOXCRANE_VM` counts as it is set during setup.
- An existing workspace named `docker` is taken over, unless it is a sandbox or belongs to a Compose project.
- Containers with `--restart always` start again with the next `docker` command, not when you log in.
- It needs Boxcrane's own container engine. Docker's own engine (Moby) has no socket on the Mac.

**Folders of the Mac are not shared.** A bind mount of a path in your home folder, `/Users`, `/Volumes`, `/private`, `/var/folders`, `/Applications`, `/Library`, `/System` or `/opt/homebrew` is refused, unless that path exists in the workspace. For a Compose project, run [`boxcrane up`](compose.md) in its folder. It copies the files the project needs. Other paths, such as `/var/run/docker.sock`, `/etc/localtime` or `/tmp/data`, are those of Linux in the workspace.

## Daily Git + agent workflow

```sh
bx import dev .              # Copy committed HEAD into ~/project (no history or remotes)
bx run dev -- npm test       # Run commands inside Ubuntu (2.86 ms direct guest channel)
bx shell dev                 # Attach or reattach a persistent tmux shell
bx agent dev                 # Start or reattach Codex in tmux
bx diff dev | git apply --stat
bx forward dev 8080:3000     # Tunnel localhost:8080 -> guest :3000
```

Your Mac checkout stays untouched until you inspect and apply the patch from `bx diff`.

## Shared-VM multi-agent workspaces (`bx ws`)

Run multiple coding agents in parallel inside one running VM—sharing one kernel, one Linux page cache, one pnpm/cargo store, and one Docker engine—at **0 MB extra VM RAM**:

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b              # 7.5 ms guest fork (13.3 ms to exec), 0 MB extra VM RAM
bx ws exec dev agent-a -- npm test
bx ws exec dev agent-b --isolated -- make   # hides the other workspaces and their processes
bx ws diff dev agent-b | git apply --check
bx ws list dev --json
bx ws rm dev agent-b --yes
```

### What `--isolated` does

Every workspace is a folder in `~/workspaces` with its own Git repo and `TMPDIR`. All agents are the same Linux user, so a command can also change the files of another workspace or stop its processes. With `--isolated` it cannot do that by accident:

- It sees only its own workspace, at the usual path. The other workspaces and `~/project` are hidden.
- It has its own `/tmp` and sees only its own processes. What it leaves running in the background ends with it.
- It runs as `agent`, and so do the files it creates. `sudo` does not work inside, so install system packages without `--isolated`.
- If Linux cannot isolate the command, it does not run, and the exit code is 125.

Everything else stays shared: the rest of the home folder with its settings and caches, network ports, `/dev/shm` and Docker. Docker does not know about the hidden folders. A container can mount any folder of the VM, and `-v /tmp/data:/data` means the VM's `/tmp`, not the private one. Folders in the workspace and in `$TMPDIR` work. So `--isolated` prevents accidents between agents that work together. It is not a security boundary. For code you do not trust, use a separate VM.

`bx ws shell` and `bx ws agent` are not isolated.

Use full `bx fork dev alternate && bx start alternate` (38 ms live APFS copy-on-write clone, 182 ms to first exec) when you need separate kernels or root disks; use `bx ws` when parallel agents should share memory and caches.

## Always-on Mac mini or Mac Studio (`bx remote`)

Use a MacBook on battery to drive heavy Linux workspaces on an always-on Apple silicon Mac over SSH or Tailscale—a self-hosted, zero-cloud-bill alternative to remote Linux dev boxes:

```sh
bx remote add mini user@mac-mini.ts.net
bx remote default mini
bx start dev --cpus 8 --memory 16384 --docker
bx import dev .
bx run dev -- npm test
bx forward dev 8080:3000
```

Leave about a third of the CPUs to macOS. On a 12-core Mac that was also busy itself, builds in a VM with 12 or 10 CPUs sometimes stood still for seconds. With 8 they did not.

Override per command with `bx --host local ...` or `BX_HOST=mini`.

## Automatic disk reclamation, crash safety & durability

- **Crash-safe ext4 (`data=ordered,data_err=abort`):** Files synced inside Linux survive a crash of Linux, Boxcrane, and macOS. On macOS 27+ (Boxcrane's Hypervisor.framework VMM), an occasional small-file save takes about **5.7 ms** vs **17.9 ms** on Apple's Virtualization.framework (`F_FULLFSYNC`). After a sudden power cut, the last moments on HVF can be missing while older synced files stay intact; a stopped workspace and a finished named `boxcrane vm` survive both. See [engine/workspaces.md](https://github.com/ZNZ-systems/boxcrane/blob/main/engine/workspaces.md#stop-and-recover).
- **Auto APFS TRIM:** Stopping a workspace returns deleted guest blocks back to macOS APFS so sparse disks shrink automatically.
- **Immediate crash/reboot detection:** If Linux panics or reboots, the VM stops immediately (exit code 125 for `boxcrane vm`, 255 for open `bx` sessions) and saves the final console output to `boot.log` instead of hanging.
- **Zero idle overhead:** Stopping your workspaces leaves **0** background daemons and **0.0 MB** RAM on macOS.
