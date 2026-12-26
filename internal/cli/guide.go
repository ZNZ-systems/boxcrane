package cli

const skillHeader = `---
name: lazycontainer
description: Run code in throwaway Linux VMs and inspect or debug Apple containers on this Mac. Use it to run untrusted or messy commands safely, to test in a clean Linux environment, to wait for a container to be ready, or to find out why one is failing.
---

`

const guide = `# lazycontainer for agents

Apple containers on macOS. Every container is its own lightweight Linux VM.
Add --json to any command for structured output.

## Run code away from the Mac

One command, in a VM that is deleted afterwards:

    lazycontainer sandbox run --json -- uname -a
    lazycontainer sandbox run --json --image python:3.13-slim --mount . -- python test.py

Several commands in the same VM:

    lazycontainer sandbox create --json --mount . --purpose "fix flaky test"
    lazycontainer sandbox exec NAME --json -- 'apt-get update && apt-get install -y jq'
    lazycontainer sandbox rm NAME

- --mount . shares the current folder at /workspace, where commands start. Changes
  are real changes on the Mac. Add :ro to prevent that.
- --offline cuts off all networking. Use it for code you do not trust.
- Sandboxes delete themselves after --ttl (default 1h).
- Files and packages stay between exec calls. The folder and variables do not.
- sandbox snapshot NAME saves the filesystem as an image. Start others from it
  with --image to branch from the same point.
- sandbox write NAME PATH and sandbox read NAME PATH move single files.
- Sandbox commands refuse to touch any container that is not a sandbox.

## Look at containers

    lazycontainer ps --json              instant
    lazycontainer status --json          with CPU and memory, takes two seconds
    lazycontainer logs NAME --tail 200 --grep 'error|warn'
    lazycontainer diagnose NAME --json   start here when something is wrong

## Wait, do not sleep

    lazycontainer wait NAME --port 5432 --timeout 30s
    lazycontainer wait NAME --http /health
    lazycontainer wait NAME --log 'ready to accept connections'
    lazycontainer wait NAME --for stopped

## Compose

    lazycontainer up --json              start compose.yaml in this folder
    lazycontainer down --json            stop and remove its containers

## Results

sandbox run and sandbox exec exit with the command's own exit code. With --json
the answer has exitCode, stdout, stderr, durationMs, timedOut and truncated.

Everything else exits 0 on success. On failure, --json prints
{"error": {"code", "message", "hint"}} on standard error:

    2  invalid            the request is wrong; fix it
    3  not_found          no such container
    4  timeout            the condition did not come true in time
    5  services_stopped   run: container system start
    5  cli_missing        run: brew install container
    1  not_running, not_a_sandbox, failed

The person at this Mac sees your sandboxes, and the commands you ran in them, by
opening lazycontainer.

## Over MCP

    claude mcp add lazycontainer -- lazycontainer mcp

mcp --sandbox-only offers just the sandbox tools. mcp --read-only offers just the
tools that change nothing.
`
