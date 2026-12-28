# boxcrane for agents

Native Linux VMs on Apple silicon, written in Blood directly on Apple's Hypervisor.framework and Virtualization.framework (zero external container CLI).
Add --json to any command for structured output.

## Persistent Ubuntu workspaces (`bx` / `boxcrane machine`)

    bx start dev                    boot Ubuntu 24.04 ARM64 in the background
    bx import dev .                 copy committed HEAD into ~/project
    bx run dev -- npm test          run commands inside Linux
    bx diff dev                     export a Git patch against the snapshot
    bx fork dev agent2              clone the workspace disk instantly

## Run code away from the Mac (`sandbox`)

One command, in a VM that is deleted afterwards:

    boxcrane sandbox run --json -- uname -a

Several commands in the same VM:

    boxcrane sandbox create --json --purpose "fix flaky test"
    boxcrane sandbox exec NAME --json -- 'apt-get update && apt-get install -y jq'
    boxcrane sandbox rm NAME

- Sandboxes delete themselves after --ttl (default 1h).
- sandbox write NAME PATH and sandbox read NAME PATH move single files.
- Sandbox commands refuse to touch any workspace that is not a sandbox.

## What keeps it apart from your Mac

Each VM is a full one, with a Linux kernel of its own. It sees no files of the Mac
unless you share them. From macOS 27 on, its devices run in Boxcrane's own process,
with the rights of your user. BOXCRANE_VM=vz gives a VM Apple's devices instead,
which run in a sandbox. Take that for code that you do not trust.

## Inspect live VMs

    boxcrane ps --json              instant
    boxcrane status --json          with live Linux /proc CPU, memory, net & disk
    boxcrane logs NAME --tail 200 --grep 'error|warn'
    boxcrane diagnose NAME --json   check state, errors, memory, and ports

## Results

sandbox run and sandbox exec exit with the command's own exit code. With --json
the answer has exitCode, stdout, stderr, durationMs, timedOut and truncated.

Everything else exits 0 on success. On failure, --json prints
{"error": {"code", "message", "hint"}} on standard error:

    2  invalid            the request is wrong; fix it
    3  not_found          no such workspace
    4  timeout            the condition did not come true in time
    5  cli_missing        install boxcrane-vm
    1  not_running, not_a_sandbox, failed

## Over MCP

    claude mcp add boxcrane -- boxcrane mcp

mcp --sandbox-only offers just the sandbox tools. mcp --read-only offers just the
tools that change nothing.
