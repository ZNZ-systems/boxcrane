# Contributing

boxcrane is written 100% in [Blood](https://github.com/anomalyco/blood). You need the compiler version pinned in `package.blood` (`0.0.23`). No external container CLI or Docker Desktop is required:

```sh
blood pkg fetch
blood check && blood test
blood run -- --demo    # the interface on made-up containers
```

Before opening a pull request, run `blood check && blood test`. On Apple silicon macOS, also check the VM engine:

```sh
(cd engine && blood pkg fetch && blood check engine.main && blood check guest.main && blood check wire && blood check pair && blood check hv && blood check egress && blood check container && blood test wire && blood test hv && blood test egress && blood test container)
(cd tools/site && blood pkg fetch && blood check && blood test && blood run)
```

Keep each pull request to one thing, and add a test when behaviour changes.

## Before a release, and before merging a change to the engine

CI starts a few VMs only if its Mac can run any. The job `engine` says so in the step *Start VMs*, and it is not required. So a green check does not mean that VMs work. Run both suites with both VM programs on a real Mac with macOS 27, after `engine/agents.sh`:

```sh
for vm in hv vz; do
  BOXCRANE_VM=$vm TEST_NET=1 python3 engine/smoke.py
  BOXCRANE_VM=$vm TEST_NET=1 python3 engine/machine_test.py
  BOXCRANE_VM=$vm TEST_NET=1 python3 engine/sandbox_test.py
  BOXCRANE_VM=$vm TEST_NET=1 python3 engine/egress_test.py
done
```

Docker's own engine stays for workspaces that have its data, so after a change to `--docker` also run the tests that use it with `BOXCRANE_DOCKER=moby`, for example `Workspace.test_compose`, `Workspace.test_compose_project` and `Workspace.test_docker_build`.

Each round uses about 40 of the 253 network addresses that macOS lends to VMs for an hour.

After a change to `engine/hv`, `engine/gpu` or a kernel, build the GPU pack with `engine/gpu/build.sh` and run `TEST_NET=1 python3 engine/gpu_test.py` and `python3 engine/containers_gpu_test.py`. The second one also after a change to `engine/container`.

After a change to `engine/container`, also run `containers_test.py`, `containers_compose_test.py`, `containers_build_test.py`, `containers_fuzz.py` and `containers_stress.py` in `engine/` with both VM programs, and `machine_test.py`. They need a `docker` command, see [Who runs the containers](engine/README.md#who-runs-the-containers).

## Where things are

| Folder | What is in it |
| --- | --- |
| `src/` | CLI, native VM backend (`native_cli.blood`), `bx init`/`ws`/`remote`, MCP server, Compose runner, live TUI, the Yard, and `--demo` |
| `engine/` | Apple silicon host (`host/`), our own VM program on Hypervisor.framework (`hv/`), arm64 Linux PID 1 guest (`guest/`), wire protocol (`wire/`), 16 KB kernel config, and Ubuntu workspace scripts |
| `tools/site/` | Blood static site generator that renders the guides in `docs/` and checks links |
| `skills/` | Claude Code and Codex skills for working inside Boxcrane workspaces |
| `benchmarks/` | Reproducible benchmark scripts and raw measurements |
| `docs/` | Website (`index.html`) and Markdown guides |

After changing the agent guide (`src/guide.blood`), keep `docs/agent-guide.md` in sync (`blood run -- guide > docs/agent-guide.md`; a test verifies they match).
