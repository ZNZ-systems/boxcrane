# Contributing

boxcrane is written 100% in [Blood](https://github.com/anomalyco/blood). You need the compiler version pinned in `package.blood` (`0.0.23`). No external container CLI or Docker Desktop is required:

```sh
blood pkg fetch
blood check && blood test
blood run -- --demo    # the interface on made-up containers
```

Before opening a pull request, run `blood check && blood test`. On Apple silicon macOS, also check the VM engine:

```sh
(cd engine && blood pkg fetch && blood check engine.main && blood check guest.main && blood check wire && blood check pair && blood check hv && blood test hv)
(cd tools/site && blood pkg fetch && blood check && blood test && blood run)
```

Keep each pull request to one thing, and add a test when behaviour changes.

## Where things are

| Folder | What is in it |
| --- | --- |
| `src/` | CLI, native VM backend (`native_cli.blood`), `bx init`/`ws`/`remote`, MCP server, Compose runner, live TUI, the Yard, and `--demo` |
| `engine/` | Apple silicon Virtualization host (`host/`), arm64 Linux PID 1 guest (`guest/`), wire protocol (`wire/`), 16 KB kernel config, and Ubuntu workspace scripts |
| `tools/site/` | Blood static site generator that renders the guides in `docs/` and checks links |
| `skills/` | Claude Code and Codex skills for working inside Boxcrane workspaces |
| `benchmarks/` | Reproducible benchmark scripts and raw measurements |
| `docs/` | Website (`index.html`) and Markdown guides |

After changing the agent guide (`src/guide.blood`), keep `docs/agent-guide.md` in sync (`blood run -- guide > docs/agent-guide.md`; a test verifies they match).
