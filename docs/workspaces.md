# Ubuntu workspaces on Apple silicon (`bx`)

Keep your editor and model credentials on macOS while running package installs, compilers, Docker Engine, and coding agents on a persistent Linux ext4 disk powered by Boxcrane's 16 KB-page Linux 6.18.71 kernel.

## Three-command setup

```sh
brew install pzep1/tap/boxcrane
bx init
bx start dev --docker
```

`bx init` downloads and SHA-256 verifies the prebuilt 16 KB Linux kernel and Ubuntu 24.04 ARM64 sparse image, writes `~/.ssh/config.d/boxcrane` (`Host bx-*` with `Include` in `~/.ssh/config`), and installs the `/boxcrane` (Claude Code) and `$boxcrane` (Codex) skills automatically.

To build the kernel, Ubuntu disk, and signed Blood binaries from source instead, see [engine/workspaces.md](https://github.com/pzep1/boxcrane/blob/main/engine/workspaces.md).

## Daily Git + agent workflow

```sh
bx import dev .              # Copy committed HEAD into ~/project (no history or remotes)
bx run dev -- npm test       # Run commands inside Ubuntu (7.1 ms multiplexed SSH)
bx shell dev                 # Attach or reattach a persistent tmux shell
bx agent dev                 # Start or reattach Codex in tmux
bx diff dev | git apply --stat
bx forward dev 8080:3000     # Tunnel localhost:8080 -> guest :3000
```

Your Mac checkout stays untouched until you inspect and apply the patch from `bx diff`.

## Shared-VM multi-agent workspaces (`bx ws`)

Run multiple coding agents in parallel inside one running VM—sharing one kernel, one Linux page cache, one pnpm/cargo store, and one Docker daemon—at **0 MB extra VM RAM**:

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b              # ~8.5 ms guest fork, 0 MB extra VM RAM
bx ws exec dev agent-a -- npm test
bx ws exec dev agent-b --isolated -- make   # private user+mount namespace & /tmp (+3.4 ms)
bx ws diff dev agent-b | git apply --check
bx ws list dev --json
bx ws rm dev agent-b --yes
```

Use full `bx fork dev alternate && bx start alternate` (232 ms APFS copy-on-write clone) when you need separate kernels or root disks; use `bx ws` when parallel agents should share memory and caches.

## Always-on Mac mini or Mac Studio (`bx remote`)

Use a MacBook on battery to drive heavy Linux workspaces on an always-on Apple silicon Mac over SSH or Tailscale—a self-hosted, zero-cloud-bill alternative to remote Linux dev boxes:

```sh
bx remote add mini user@mac-mini.ts.net
bx remote default mini
bx start dev --cpus 12 --memory 16384 --docker
bx import dev .
bx run dev -- npm test
bx forward dev 8080:3000
```

Override per command with `bx --host local ...` or `BX_HOST=mini`.

## Automatic disk reclamation & crash safety

- **Auto APFS TRIM:** Stopping a workspace returns 100% of deleted guest blocks back to macOS APFS so sparse disks shrink automatically.
- **Immediate crash/reboot detection:** If Linux panics or reboots, the VM stops immediately (exit code 125 in ~396 ms) and saves the final console output to `boot.log` instead of hanging.
- **Zero idle overhead:** Stopping your workspaces leaves **0** background daemons running on macOS.
