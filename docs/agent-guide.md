# boxcrane for agents

Native Linux VMs on Apple silicon, written in Blood directly on Apple's Hypervisor.framework and Virtualization.framework (zero external container CLI).
Add --json to any command for structured output.

## Install the agent skill

    bx init                                    installs for Claude Code, Codex/OpenCode (.agents/skills), plus Cursor & Gemini when present
    bx init --skills-only --force              refresh the installed skill without touching images or SSH
    npx skills add ZNZ-systems/boxcrane        install skills/boxcrane/SKILL.md via the open Agent Skills CLI
    boxcrane guide --skill                     print this guide as a standalone SKILL.md

## Instant throwaway Linux VMs (`boxcrane vm`)

    boxcrane vm -- uname -a                    boot a fresh Alpine Linux VM (~19 ms), discard on exit
    boxcrane vm --share . -- ls /workspace     attach a Mac folder read-only at /workspace
    boxcrane vm --name dev --net -- apk add git  keep a named Alpine disk with NAT networking
    boxcrane vm --publish 8080:8000 -- ./srv   forward localhost:8080 -> guest :8000

## Persistent Ubuntu workspaces (`bx` / `boxcrane machine`)

    bx start dev --docker           boot Ubuntu 24.04 ARM64 in the background
    bx import dev .                 copy committed HEAD into ~/project
    bx run dev -- npm test          run commands inside Linux (2.86 ms direct channel)
    bx forward dev 8080:3000        shared-ring TCP tunnel localhost:8080 -> guest :3000
    bx diff dev                     export a Git patch against the snapshot
    bx fork dev agent2              clone the workspace disk instantly
    bx --host mini run dev -- test  target a configured remote Mac mini (bx remote)

## Parallel shared-VM workspaces (`bx ws`, 0 MB extra VM RAM)

    bx ws import dev agent-a .
    bx ws fork dev agent-a agent-b
    bx ws exec dev agent-a --isolated -- npm test
    bx ws diff dev agent-b | git apply --check

--isolated hides sibling workspaces, ~/project, and other processes (private /tmp, no sudo); home caches, ports, and Docker remain shared.

## Run code away from the Mac (`sandbox`)

One command, in a VM that is deleted afterwards:

    boxcrane sandbox run --json -- uname -a

Several commands in the same VM:

    boxcrane sandbox create --json --net --purpose "fix flaky test"
    boxcrane sandbox exec NAME --json -- 'apt-get update && apt-get install -y jq'
    boxcrane sandbox rm NAME

With an image, a folder and variables, and from a saved state:

    boxcrane sandbox run --image node:22 --mount . --env CI=1 -- npm test
    boxcrane sandbox snapshot NAME ready     save its disk, then start others with --image ready

- A sandbox has no network. Add --net to create or run (network: true over MCP) when it needs
  one, for example to install packages. Up to v0.10.0 every sandbox had a network, so older
  scripts that download something need --net now. --offline still works and changes nothing.
- --allow-host HOST (allowHosts over MCP, repeatable) lets it reach that host through an
  HTTP proxy on the Mac that HTTP_PROXY and HTTPS_PROXY point to. *.example.com and
  example.com:8443 work too. Private and local addresses are always refused. HTTPS tunnels
  must name the same host in TLS, but on some CDNs a request inside the tunnel can still
  reach another site that shares its address.
- bx claude and bx codex run a coding agent on a copy of the current repository in such a
  sandbox and return a patch. The API key stays on the Mac. See bx claude --help. By default
  the agent can reach GitHub and package registries, and code in the sandbox could send your
  files there. Add --only-model for code you do not trust.
- Without --image it is Ubuntu 24.04 with git, python3, node and build tools, and starts at
  once. An image is downloaded the first time and kept as a disk in
  ~/Library/Application Support/boxcrane/images. Delete that folder to download images again.
  The image needs /bin/sh.
- --mount HOST[:PATH][:ro] copies a folder in, the first one to /workspace. Changes stay in
  the sandbox. Get single files back with sandbox read.
- Commands run as root, or as the user that the image names.
- --full --net makes a sandbox the old way: a whole workspace with SSH, where an image runs
  in a container. Snapshots of such image sandboxes and snapshots with a GPU need --net.
- Sandboxes stop after --ttl (default 1h), and boxcrane deletes them the next time it looks.
  The Mac keeps that time, so nothing inside can extend it.
  A snapshot holds the whole disk, copied folders included, and stays until bx rm NAME --yes.
- sandbox write NAME PATH and sandbox read NAME PATH move single files.
- Sandbox commands refuse to touch any workspace that is not a sandbox.

## What keeps it apart from your Mac

Each VM is a full one, with a Linux kernel of its own. It sees no files of the Mac
unless you share them. From macOS 27 on, its devices run in Boxcrane's own process,
with the rights of your user. BOXCRANE_VM=vz gives a VM Apple's devices instead,
which run in a sandbox. Take that for code that you do not trust.

## Docker Compose

    boxcrane up                     run the compose.yaml here in a workspace of its own
    boxcrane up --build web         build again after code changes
    boxcrane down                   stop it, keep volumes; --volumes deletes them

Published TCP ports open on localhost. Files are copied on every up, so run it again
after an edit. Containers have their Docker names, such as shop-web-1.

## Inspect live VMs

    boxcrane ps --json              instant
    boxcrane status --json          with live Linux /proc CPU, memory, net & disk
    boxcrane logs NAME --tail 200 --grep 'error|warn'
    boxcrane wait NAME --port 5432 --timeout 30s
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
