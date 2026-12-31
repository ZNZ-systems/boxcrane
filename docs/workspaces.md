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
