# One stream through a forwarded port

Measures `boxcrane vm --publish`, `bx forward` and `bx exec`, `docker run -p`, or any `HOST:PORT`, with the same client. Needs Python 3.9. The programs in `bin/` are `stream.c`, built by `build.sh`. The x86_64 one has not been run yet.

```sh
# Boxcrane: each engine/out folder is one row. Old and new in one call take turns.
python3 bench.py v0.8.0=/path/v0.8.0/engine/out wide=/path/wide/engine/out kernel=/path/kernel/engine/out relay=/path/relay/engine/out forward=/path/forward/engine/out --json mac.json
# Docker, on Linux or on the same Mac with Docker Desktop, OrbStack or Colima. Add Boxcrane folders to compare in one call.
python3 bench.py docker=docker --json docker.json
# Anything else: run `stream serve 0.0.0.0:8000` there and forward the port.
python3 bench.py other=127.0.0.1:18000
```

- **Engine folders** need `boxcrane`, `boxcrane-vm`, `libboxcrane.dylib` (for `BOXCRANE_VM=vz` fallback), `ramdisk`, `kernel`, `alpine.img`, `ubuntu.img` and `ubuntu-start`, each with its own kernel, on the APFS volume of your home folder. On macOS 27+, `boxcrane vm --publish` pipes the guest `stream` binary over stdin (`-i`) with no `--share` flag so it measures Boxcrane’s default Hypervisor.framework VMM rather than forcing Virtualization.framework for VirtioFS. `forward` and `exec` start one workspace per engine, which takes one VM address each. `--clean` with the same names deletes them.
- **Quiet machine:** plugged in, nothing else running. It says so when the numbers are not fit to publish.
- **Time** (estimate): about 3 minutes per engine that moves 2-3 GB/s, 8 to 10 minutes for v0.8.0. For a shorter call use `--paths publish`. For the headline add `--size 8G`; up to 16G works.

## What the numbers mean
- **down** is guest to here, **up** is here to guest. MB/s = 10^6 bytes per second. The old 128 MiB rows are in MiB/s and marked.
- **The clock** runs from the request until the last byte has arrived and has been compared with what was sent, so **the check is inside the timed part**. For `up` the guest compares and its answer stops the clock. For `bx exec` the start of the command counts too.
- **Runs:** 10 of 4 GiB each after one warm-up, all subjects in turn within each round. **p95** is the speed that 95 of 100 runs reached. With 10 runs that is the slowest one; use `--runs 20` or more for a real p95.
- **Ceiling:** "this machine, no VM" is the same client and server over loopback (for `exec` two programs and a pipe), in the same rounds. No forward that ends in a local TCP socket can be expected to beat it.
- **CPU s/GB:** all processes of the machine, including whatever else runs. By process: on a Mac Apple's VM process includes the guest.
- **Docker's path:** on Linux it lists `daemon.json`, the NAT rules (needs root or passwordless sudo) and the CPU time of this port's `docker-proxy`, which shows whether the data went through it.
- **"fastest"** marks the winner of each row. If Docker wins, report it as a loss. Compare across machines only with both ceilings shown.
- **The old scoreboard row:** 128 MiB of zeros through `nc` and `dd`, not checked, includes starting them. Only for comparison with older numbers.

Before every measurement it checks that one changed bit, a missing byte and swapped blocks are noticed. It exits with 1 if any run failed or any data was damaged.
