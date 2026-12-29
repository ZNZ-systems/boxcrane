# Workspaces on AWS Lambda MicroVMs

This measures one question: does the `bx` way of working (import, run, diff) also work on a VM in AWS? It uses [the example](../../examples/lambda-microvm/README.md), which is not part of `bx`. Boxcrane's own VM does not run in Lambda. These are AWS's Firecracker VMs, which have no `/dev/kvm`.

It works. A MicroVM runs the first command 1.4 s after the request, wakes up in 0.25 s with its processes still there, and runs Docker. It also runs `linux/amd64`, which boxcrane cannot do on a Mac. For `git clean` and `pnpm install`, boxcrane on an M6 is 2.5 to 4 times faster.

## Results

Measured on 29 December 2026 in `eu-central-1`, from a Linux PC with a TCP connection time of 19 ms to the MicroVM. Unless a row says otherwise, the MicroVM is arm64 with 2 GB and 1 vCPU, which can grow to 8 GB and 4 vCPUs.

| | Median | Range | Runs |
| --- | ---: | ---: | ---: |
| Start to first command, arm64 | 1.41 s | 1.26 to 1.62 s | 20 |
| Start to first command, x86_64 | 1.47 s | 1.41 to 1.60 s | 20 |
| Start 10 at once, until all 10 ran a command | 1.52 s | 1.44 to 3.42 s | 8 |
| `echo hi` in a running MicroVM | 19.6 ms | 18.6 to 31.5 ms | 150 |
| The same HTTP request without a command | 19.0 ms | 18.0 to 28.0 ms | 150 |
| Suspend | 0.45 s | 0.42 to 0.60 s | 20 |
| Resume to first command, with a call to resume | 0.25 s | 0.21 to 0.28 s | 42 |
| Resume to first command, woken by the command itself | 0.60 s | 0.59 to 7.99 s | 42 |
| Start, import this repo (6.8 MB), run, diff and remove | 2.28 s | 1.77 to 3.01 s | 12 |
| Start until Docker Engine answers | 1.97 s | 1.82 to 2.74 s | 5 |
| `docker run --rm alpine echo hi`, image present, arm64 | 465 ms | 390 to 550 ms | 30 |
| `docker run --rm alpine echo hi`, image present, x86_64 | 272 ms | 224 to 305 ms | 30 |

What limits them:

- **Start.** AWS takes 1.1 to 1.6 s to report the MicroVM as running. The two API calls before the first command take about 0.25 s together.
- **Commands.** Distance. The runner in the MicroVM adds 0.6 ms to the round trip.
- **Waking.** The first time a command woke a MicroVM took about 8 s on all 4 MicroVMs we tried. The endpoint answered 502 meanwhile. In the series above, 9 of 42 took over 2 s. With a call to `resume-microvm`, none of 42 did.

### git clean and pnpm install

[The same benchmark](../git-pnpm/README.md) as for the Mac runtimes, 7 runs in each MicroVM:

| | CPU | MicroVMs | Full cycle, median of each |
| --- | --- | ---: | ---: |
| Boxcrane v0.9.0 on an M6, 12 vCPUs | Apple M6 | | **6.83 s** |
| arm64, 8 GB, up to 16 vCPUs | Neoverse-V2 | 2 | 16.77 and 16.85 s |
| arm64, 8 GB, up to 16 vCPUs | Neoverse-V1 | 2 | 23.24 and 23.54 s |
| arm64, 2 GB, up to 4 vCPUs | Neoverse-V2 | 4 | 20.34 to 20.61 s |
| x86_64, 2 GB, up to 4 vCPUs | Intel Xeon | 3 | 22.57, 22.66 and 27.45 s |

AWS chooses the CPU, and it matters more than the size. The job keeps 1.6 to 2.2 CPUs busy and the disk 12 to 18% of the time, so the speed of a single CPU decides. `gitpnpm.py` prints these numbers for each MicroVM.

## Limits

- `sudo` does not work, because Lambda sets `no_new_privs`. The runner starts commands as root instead (`mvm.py root`).
- A MicroVM lasts 8 hours at most. Take the patch out before that.
- The endpoint carries about 8 MB/s once a burst is used up. 100 MB took 7.6 to 12.5 s up and 12.4 s down (2 runs).
- The endpoint takes 40 requests per second for this size and answers 429 to more.
- A command that prints nothing for 330 s works. If its client goes away, the command ended 8.8 s later (1 run each).

## Price

An arm64 MicroVM with 1 vCPU and 2 GB costs $0.16 per hour in `eu-central-1`, one with 4 vCPUs and 8 GB $0.64, and x86_64 with 1 vCPU and 2 GB $0.18. Use above that size, and reading and writing snapshots at every start, suspend and resume, cost extra. These are the list prices of 29 December 2026.

## Repeat it

You need an AWS profile that may create a role, a bucket and MicroVMs. This costs a few dollars.

```sh
uv venv /tmp/mvm && uv pip install --python /tmp/mvm/bin/python boto3
cd benchmarks/lambda-microvm
/tmp/mvm/bin/python ../../examples/lambda-microvm/mvm.py setup   # about 3 minutes
/tmp/mvm/bin/python bench.py lifecycle arm64-2048
/tmp/mvm/bin/python bench.py                     # lists the other parts
/tmp/mvm/bin/python ../../examples/lambda-microvm/mvm.py teardown
```

Every measurement is in [results](results). A failed command or a wrong output stops a benchmark, so no number here includes one.
