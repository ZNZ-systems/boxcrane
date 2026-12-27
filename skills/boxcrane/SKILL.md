---
name: boxcrane
description: Develop, test, or run services in a local Boxcrane Ubuntu workspace on an Apple silicon Mac. Use when the user requests Boxcrane, bx, or a task in an existing Boxcrane VM, including forks and patch review.
---

# Work inside Boxcrane

Keep the agent and its login on the Mac. Run project tools, edits, builds and tests on the Linux disk. If already inside the intended guest, work directly in `~/project` and leave host commands to the Mac.

## Choose a workspace

- On the Mac, run `bx list --json` (or `bx init` on first use to fetch the prebuilt Ubuntu image, configure `Host bx-*` SSH aliases, and install skills). If needed use `$HOME/.local/bin/bx` (or `boxcrane machine`). Target a remote Mac mini with `bx --host NAME ...` when configured via `bx remote`.
- For parallel agents that should share one VM's RAM, page cache, pnpm/cargo store, and Docker daemon, prefer `bx ws import VM WS .`, `bx ws fork VM SRC DST`, `bx ws exec VM WS [--isolated] -- CMD`, and `bx ws diff VM WS` (0 MB extra VM RAM). When agents run at the same time, add `--isolated`: CMD then sees only its own workspace and processes. `sudo` does not work in it, and background processes end with CMD. Ports, caches and Docker stay shared. Use full `bx fork` + `bx start` when kernel/disk isolation is required.
- For a named workspace, start it only if stopped. Inspect `bx run NAME -- git status --short --branch` and the project before editing. Preserve existing changes. An import is a snapshot, so the Mac and guest can diverge.
- For a new task, check `git status --short` and `git rev-parse HEAD` in the source repo. Import takes committed HEAD only, including tracked secrets. It omits local edits, history, remotes, submodule contents and export-ignored files. Git LFS may leave pointers. If the task needs missing files, resolve that before proceeding. Never auto-commit or stash the user's work.
- Pick an unused name (1–48 lowercase letters, digits or hyphens, no leading hyphen). Replace `task-1` below throughout. Run on the Mac from the source repository. Add `--docker` to start if required.

```sh
bx start task-1
bx import task-1 .
bx run task-1 -- git status --short --branch
```

Import once per fresh machine. To branch off a prepared disk, use `bx fork task-1 task-2` then `bx start task-2` and skip import. Forks include disk credentials and prior edits. Processes and RAM stay behind. A live fork is crash-consistent. Quiesce databases when a clean snapshot matters.

## Work in Linux

Use `bx run NAME -- COMMAND ARG...` for the project or `bx exec NAME -- COMMAND ARG...` for the guest home. Read project instructions inside Linux. Keep shell expansion, redirection and pipelines there with a single-quoted script. Host file-edit tools target the Mac. Send edits over stdin. When running a host script from stdin, redirect unrelated `bx run` and `bx exec` calls from `/dev/null` so SSH does not consume the script. For a prepared patch, run the following from the Mac.

```sh
bx run task-1 -- git apply --check < change.patch
bx run task-1 -- git apply < change.patch
bx run task-1 -- bash -lc 'pwd && git diff --check'
```

Use the project's own install and test commands in the guest. Report real exit codes. The guest is arm64, has outbound networking and passwordless sudo, and runs without systemd. Keep Mac credentials out of it.

For persistent work use guest tmux. To reach a service on guest port 3000, keep `bx forward task-1 8080:3000` running on the Mac and verify `http://127.0.0.1:8080`. End it when done with `bx forward task-1 --stop 8080`, unless the user needs it. `--list` shows what runs. For an interactive handoff offer `bx shell task-1`. Only use `bx agent task-1` when the user wants a separate interactive Codex session with guest authentication.

## Return the work

For an imported project, run these commands on the Mac from the original checkout.

```sh
patch=$(mktemp)
bx diff task-1 > "$patch" && {
  if test -s "$patch"; then
    git apply --stat "$patch" && git apply --check "$patch"
  fi
}
```

Inspect the patch before sharing or applying it. It includes commits, edits, deletions, binary changes and new non-ignored files since import, including inherited changes on a fork. Check for generated files and secrets. For an empty diff, report no changes. If the user wants the edits applied, recheck the host status and patch, then use `git apply "$patch"` only when safe. Otherwise leave the checkout unchanged. Report the workspace, tests, patch location and any conflicts. Stopping ends all sessions. Preserve workspaces with pending work and never remove a disk without authorization.
