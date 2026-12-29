# Workspaces on an EC2 server

This measures [the example](../../examples/remote-ec2/README.md) that lets `bx --host` work on an arm64 Linux server in AWS. Boxcrane's own VM does not run there.

Measured on 29 December 2026 in `eu-central-1`, with the `bx` client on a Linux PC that has 17 ms to the region.

| | `t4g.medium` | `c8g.xlarge` | Runs |
| --- | ---: | ---: | ---: |
| CPUs, memory | 2, 4 GB | 4, 8 GB | |
| New server until the first command | 70.7 s | 46.5 s | 1 |
| Another workspace on that server | 112 ms | 94 ms | 10 |
| `bx exec NAME -- echo hi` | 60 ms | 50 ms | 40 |
| [`git clean` and `pnpm install`](../git-pnpm/README.md) | 70.9 s | 44.0 s | 7 |
| The same with a faster disk | not measured | **23.2 s** | 7 |
| Price of the server per hour | $0.038 | $0.181 | |

## The disk is the limit for builds

EC2 gives a server a `gp3` disk with 3,000 operations per second. In the build on the `c8g.xlarge`, 0.9 of the 4 CPUs were busy and 1.6 waited for the disk. For that we read `/proc/stat` and `/proc/diskstats` on the server every 5 s, and compared the first with the last reading during the 7 runs. Two more servers of that size gave the same time, 43.6 and 44.4 s.

With 15,000 operations and 1,000 MB per second, 1.6 CPUs were busy and the disk was in use 12% of the time. Then the speed of a single CPU decides, as in [Lambda](../lambda-microvm/README.md), where the same type of CPU took about 20.5 s.

The faster disk costs about $114 more per month, and you pay that also while the server is stopped. This is how to get it for a server that runs:

```sh
aws ec2 modify-volume --volume-id VOLUME --iops 15000 --throughput 1000
```

AWS allows 500 operations per second for each GB, so 15,000 need the 30 GB that the example uses.

## Repeat it

```sh
TYPE=c8g.xlarge benchmarks/remote-ec2/bench.sh
```

This starts a server, measures and deletes the server, in 10 to 25 minutes. It does not change the disk. Every measurement is in [results](results).
