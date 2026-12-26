# The engine

Runs Linux VMs from [Blood](https://github.com/anomalyco/blood), without Apple's `container`. The goal is that boxcrane needs nothing but itself. An experiment for now: boxcrane does not use it yet.

```sh
engine/build.sh
engine/out/engine KERNEL engine/out/ramdisk DISK -- sh -c 'uname -a'
```

`KERNEL` is a Linux kernel for arm64, and `DISK` an ext4 image with a Linux system. Apple's `container` leaves both on the Mac, under `~/Library/Application Support/com.apple.container` in `kernels` and `snapshots`.

## How it works

- `host/` is the program on the Mac. It clones the disk, which costs nothing on APFS, boots the kernel through Apple's Virtualization framework, and talks to the VM over a socket that does not touch any network. The VM lives inside this process and ends with it, so there is nothing to clean up.
- `guest/` is the first process in the VM, about 500 KB. It mounts the disk, runs the command, and sends back what it prints and how it ended. The top of `guest/main.blood` describes the messages.

## Against Apple's `container`

One command in a new VM, Debian, on an M6 with macOS 27.2. Medians of twelve runs, taking turns.

| | |
| --- | --- |
| this engine | 209 ms |
| `container run --rm` 1.8.0 | 497 ms |
| `boxcrane sandbox run` 0.7.0, on top of `container` | 702 ms |

Not the same job yet: Apple's also sets up a network, keeps logs, and works for containers that outlive the command.

## What is missing

- a network, and ports on the Mac (over the socket, so that macOS does not have to ask about the local network)
- more than one command in a VM, standard input, a terminal, users, folders from the Mac
- VMs that stay when the program that started them ends
- getting images from a registry and making disks out of them
- its own kernel

Apple's [container](https://github.com/apple/container) and [containerization](https://github.com/apple/containerization), under the Apache License 2.0, showed what a VM needs to be a container. No code is copied from them.
