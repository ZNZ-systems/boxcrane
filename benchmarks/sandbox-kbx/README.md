# boxcrane sandbox against kbx 0.4.0

Apple M6 (12 cores, 24 GB), macOS 27.2.1, 2 January 2027. Both tools run with 2 vCPUs and 2 GiB, in a HOME of their own, one after the other. kbx runs with `--size 0` for its warm pool, so both boot cold. About 2 cores were busy with other programs throughout.

Raw data: [results.json](results.json), [parts.json](parts.json), [scale-before.json](scale-before.json), [network.json](network.json), [floor.txt](floor.txt).

## Results

30 runs back to back and 10 after a pause of 1 s (twice that for exec). `default` is boxcrane's own Ubuntu.

| Image | Pause | Operation | boxcrane p50 / p95 (ms) | kbx p50 / p95 (ms) |
|---|---|---|---|---|
| alpine:3.21 | 0s | create → exec | 18.1 / 19.1 | 39.6 / 41.2 |
| alpine:3.21 | 0s | exec | 1.5 / 1.6 | 3.9 / 4.1 |
| alpine:3.21 | 0s | rm | 2.4 / 2.6 | 4.3 / 4.6 |
| ubuntu:24.04 | 0s | create → exec | 18.8 / 19.3 | 37.5 / 40.5 |
| ubuntu:24.04 | 0s | exec | 1.6 / 1.7 | 4.0 / 4.2 |
| ubuntu:24.04 | 0s | rm | 2.5 / 2.8 | 4.4 / 4.6 |
| default | 0s | create → exec | 18.9 / 19.1 | – |
| default | 0s | exec | 1.6 / 1.6 | – |
| default | 0s | rm | 2.9 / 3.0 | – |
| alpine:3.21 | 1s | create → exec | 52.7 / 56.8 | 52.1 / 89.6 |
| alpine:3.21 | 1s | exec | 11.1 / 11.9 | 19.1 / 23.2 |
| alpine:3.21 | 1s | rm | 14.7 / 15.3 | 15.8 / 22.8 |
| ubuntu:24.04 | 1s | create → exec | 53.6 / 55.5 | 80.5 / 95.3 |
| ubuntu:24.04 | 1s | exec | 11.3 / 12.2 | 17.5 / 24.0 |
| ubuntu:24.04 | 1s | rm | 14.2 / 15.1 | 13.5 / 22.6 |
| default | 1s | create → exec | 48.8 / 167.1 | – |
| default | 1s | exec | 3.3 / 11.8 | – |
| default | 1s | rm | 8.5 / 30.9 | – |

| Measurement | boxcrane | kbx |
|---|---|---|
| Idle memory, alpine:3.21 (30 s) | 44 MB | 84 MB |
| Idle memory, ubuntu:24.04 (30 s) | 44 MB | 85 MB |
| Idle memory, default (30 s) | 48 MB | – |
| Fork with 900 MiB of data → exec (2 GiB RAM), p50 / p95 | 30.6 / 41.7 ms | 891.9 / 905.2 ms |
| Fork with 1024 MiB of data → exec (4 GiB RAM), p50 / p95 | 34.8 / 36.5 ms | 996.2 / 1002.6 ms |
| `npm ci`, p50 | 2.39 s | 1.13 s |
| First create, alpine:3.21 (download included) | 2.44 s | 0.89 s |
| First create, ubuntu:24.04 (download included) | 3.00 s | 1.85 s |

boxcrane has no fork command. Its fork is `sandbox snapshot` followed by `sandbox create --image SNAPSHOT`. The data is random bytes in one file. `npm ci` installs eslint, express, typescript and webpack from [npm/](npm) in `node:22-slim`, with `--net` for boxcrane and `--allow-host registry.npmjs.org` for kbx. Images came from `mirror.gcr.io`, because Docker Hub had reached its rate limit.

## Where the time goes

"Before" is the first version of the light sandbox, "after" is this one. Both were measured in turns ([parts.json](parts.json)). An earlier measurement of v0.10.0 on the same Mac gave 206 ms for create → exec, 6.0 ms for exec, 78 ms for rm and 145 MB.

| Path | Floor | Before | After |
|---|---|---|---|
| create | 9.4 ms | 15.3 ms | 15.5 ms |
| exec | 0.64 ms | 1.82 ms | 1.56 ms |
| rm right after create | 0.61 ms | 2.61 ms | 2.60 ms |
| stop of a VM idle for 12 s | 0.01 ms (`hv_vm_destroy`) | 31.3 ms | 3.6 ms |
| fork → exec (900 MiB) | 11.6 ms | 46.4 ms | 29.5 ms |
| idle memory | 28 MB | 41 MB | 41 MB |
| first create from Docker Hub, alpine | about 3 s | 7.8 s | 3.4 s |
| `npm ci` as the only VM with a network | about 1 s | 6.2 s | 2.4 s |

### create

- **Floor 9.4 ms:** start of the CLI 0.55 + start of a minimal program linked to Hypervisor.framework 1.2 + VM, GIC and vCPU 0.02 + `clonefile` 0.06 + boot of this kernel with 2 GiB 7.2 + ext4 mount 0.4. The kernel figure is what `hvboot` measures. Without Linux, only touching the 40 MB that a VM uses would take 1.2 ms (2560 pages at 0.47 µs).
- **Measured:** 13.3 ms for `boxcrane-vm` alone. 2.9 until `main`, 0.7 to clone the disk and hand over, 8.5 until Linux speaks, 0.55 to mount, 0.3 to connect, 0.3 for the guest's setup. The CLI adds 2.1 ms.
- **Gap 6 ms:** `boxcrane-vm` reaches `main` 1.7 ms later than a minimal program (Foundation, Virtualization.framework, the interposing library, the Blood runtime, and starting right after another VM ended). VM setup and kernel take 1.6 ms more than under `hvboot`. The CLI's own start, bookkeeping and detached spawn take 1.5 ms more than `/usr/bin/true`. The rest is the handshake and guest setup. Other kernel options changed boot time by 0.2 ms at most.

### exec

- **Floor 0.64 ms:** start of the CLI 0.55 + one Unix round trip 0.003 + about ten vCPU exits 0.007 + `sh -c 'exec /bin/true'` in the guest 0.08.
- **Change:** commands go straight from the CLI to the guest over `exec.sock` (0.31 → 0.22 ms on the socket). The CLI looks up one sandbox and waits for signals on the same thread.
- **Gap 0.9 ms:** `boxcrane --version` alone takes 1.2 ms. The guest forks twice per command and the request crosses several threads, 0.14 ms above the guest's spawn.

### rm

- **Floor 0.61 ms:** start of the CLI 0.55 + `hv_vm_destroy` 0.01 + unlink of a written clone 0.05.
- **Change:** two seconds after boot Linux reports all free RAM. Replacing 2 GiB of never used pages made 32000 mappings. Now only used pages are replaced. Stopping an idle VM fell from 31 to 3.6 ms, and CPU time in the first 12 s from 220 to 108 ms.
- **Gap 2 ms:** CLI start 0.65 above `/usr/bin/true`, stopping the VM's threads and vCPUs 0.6, and removing the files and locks of the sandbox.

### fork

- **Floor 11.6 ms:** two CLI starts 1.1 + `clonefile` 0.06 + one `F_BARRIERFSYNC` 0.36 + create 9.4 + exec 0.64. An APFS clone copies no data. Copying 900 MiB at 13 GB/s would take 70 ms.
- **Change:** the CLI clones the disk itself while Linux holds the file system frozen, and orders the writes with barriers (snapshot 17.1 → 7.1 ms). The VM process clones the snapshot directly (create 23.7 → 17.3 ms). The frozen copy needs no journal recovery.
- **Gap 18 ms:** the gaps of create and exec, about 5 ms for freezing ext4, a second barrier and file handling, and about 4 ms because macOS has nothing of a brand-new snapshot file in its cache. A second sandbox from the same snapshot starts as fast as a fresh one.

### memory

- **Floor 28 MB:** this kernel alone with 2 GiB and a 40 KB init, measured with `hvboot`. Of that, 12.5 MB is the kernel image and 8 MB its page descriptors (131072 × 64 bytes).
- **Gap 13 to 16 MB:** the 3 MB init with the container engine costs about 6 MB, the mounted ext4 and its caches about 8 MB, and the host process the rest. Smaller readahead changed nothing. Smaller kernel hash tables saved 3 MB. They were left out to keep Linux's defaults for work with many files.

### First download and network

- **Floor:** macOS starts its DNS server 1 to 2 s after the first VM network. Docker Hub then needs four dependent requests (token, index, manifest, layer), about 1.2 s on reused connections at 110 ms round trip.
- **Change:** DNS questions now wait in Linux until that server answers, where glibc used to retry after 5 s. A helper keeps connections to the registry, asks Docker Hub for the token first and fetches all layers alongside the configuration. With a VM network already up, alpine from Docker Hub takes 1.7 s (2.8 before) and ubuntu 2.2 s (3.2 before).
- **Gap:** `npm ci` takes 0.97 s once a VM network is up, and 2.4 s otherwise. kbx sends traffic through a proxy on the Mac and has no such wait. Egress over vsock, which is not built yet, could avoid it here too.

## After a pause

The same slowdown hits programs that have nothing to do with boxcrane. After 1 s idle, `/usr/bin/true` takes 5.5 ms (0.55 before), 1000 vCPU exits 3.2 ms (0.66), one Unix round trip 49 µs (3), `clonefile` 0.67 ms (0.06), and the kernel boot under `hvboot` 18.5 ms (7.2). An exec sent straight to the socket took 0.9 ms after a pause. The cause is in macOS. See also [engine/README.md](../../engine/README.md).

## Many sandboxes at once

Time until the last of N simultaneous commands ended, before → after. alpine, 2 vCPUs, 2 GiB each. rm comes 5 s after create in the first round. Up to 16 sandboxes the table shows the median of several rounds, and the later rounds remove at once. At 32 and 64 there is one round.

| Sandboxes at once | create, all done (ms) | exec, all done (ms) | rm, all done (ms) | Memory (MB) | kbx create / exec / rm (ms) |
|---|---|---|---|---|---|
| 1 | 16 → 16 | 3 → 3 | 3 → 2 | 45 | 31 / 5 / 4 |
| 4 | 20 → 21 | 5 → 4 | 5 → 4 | 180 | 60 / 7 / 6 |
| 8 | 26 → 28 | 7 → 5 | 8 → 8 | 357 | 90 / 9 / 10 |
| 16 | 47 → 50 | 14 → 8 | 35 → 13 | 716 | 147 / 14 / 16 (3 failed) |
| 32 | 103 → 107 | 38 → 17 | 110 → 23 | 1433 | – |
| 64 | 250 → 249 | 111 → 40 | 234 → 47 | 2840 | – |

64 creates in 249 ms is about 3.9 ms each. If each create cost 13 ms of one core and all 12 cores were equally fast, the limit would be 70 ms. Unlinking 32 written clones alone takes APFS 13 ms. kbx failed to start some boxes at 16 ("the box did not start"), so its run stopped there.

## Repeat

```sh
python3 benchmarks/sandbox-kbx/bench.py --kiri /path/to/Kiri.app/Contents/MacOS/kiri [--registry mirror.gcr.io/library/]
python3 benchmarks/sandbox-kbx/parts.py --build before=OLD/out --build after=engine/out --hvboot ./hvboot
clang -O2 -framework Hypervisor benchmarks/sandbox-kbx/floor.c -o floor
codesign -s - -f --entitlements engine/host/engine.entitlements floor && ./floor [1]
```
