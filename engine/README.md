# Linux on Apple silicon

For a persistent Ubuntu environment with SSH, tmux, Codex, Git project import, live forks and Docker Compose, see [Run coding agents on Apple silicon](workspaces.md).

`boxcrane vm` opens an Alpine Linux shell on your Mac. Type `exit` to throw the VM away. Use `--name` to keep its disk. The Blood host uses macOS's Hypervisor.framework or Virtualization.framework directly. The Blood guest runs as PID 1. Neither setup nor runtime needs Docker or Apple's `container`.

The dashboard, the Yard, Compose, MCP server, and sandbox commands are also written in Blood and run directly over Boxcrane's native VM engine with zero external container CLI dependencies.

## Try it

Use an Apple silicon Mac with Xcode Command Line Tools, Homebrew and [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23). Keep the checkout on the same APFS volume as your home directory. From the repository root run

```sh
brew install lld e2fsprogs
engine/setup.sh
engine/out/boxcrane vm
```

Setup downloads about 700 MiB, mostly the [Kata 4.3.1 release archive](https://github.com/kata-containers/kata-containers/releases/tag/4.3.1). It checks the downloads against pinned SHA-256 hashes, extracts the arm64 kernel, and builds a 4 GiB sparse disk from the [Alpine 3.25.1 mini root filesystem](https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/aarch64/). Extraction happens as root **inside** a temporary offline Linux VM. Setup checks the new disk with `e2fsck` before replacing the template. Rerunning setup leaves named disks alone.

Keep `boxcrane`, `boxcrane-vm`, `libboxcrane.dylib`, `kernel`, `ramdisk` and `alpine.img` together. The library is for VMs of Virtualization.framework, see below. Without it data moves through their connections about three times slower: a workspace's `boot.log` then says `PIPE 8192` instead of `PIPE 262144`. The compiler, build tools and download cache are only needed for rebuilding.

## Keep a toolbox and clone it

```sh
bcvm=./engine/out/boxcrane
"$bcvm" vm --name tools --net -- apk add --no-cache git python3
"$bcvm" vm clone tools experiment
"$bcvm" vm --name experiment --cpus 2 --memory 2048 -- python3 --version
"$bcvm" vm list
"$bcvm" vm rm experiment --yes
```

- Each invocation boots a new VM. A name saves filesystem changes, including package installs, across boots. RAM, processes, `/tmp`, shares and networking settings last one boot.
- Each boot works on an APFS clone. The guest flushes and remounts the root disk read-only before the host atomically replaces the saved image. **A nonzero guest exit still saves changes.** When the command returns, the new disk is on the drive, so it survives a crash of macOS or a power cut. Killing the host before that point keeps the previous disk. A stale working copy is discarded on the next boot of that name.
- Before that, the guest gives blocks of deleted files back to the Mac, so the sparse image can shrink.
- If the Mac's disk is full, Linux cannot write to its own. After the first write that fails, its disk becomes read-only and programs get errors. The command then ends with exit code 125, a line says why, and a named disk keeps its previous contents.
- If Linux crashes or reboots, the VM ends at once with exit code 125 and one line that says why. With `--net` the command prints that line at once but exits a moment later, once macOS has its network interface back. Otherwise macOS would keep it for ever. With Apple's framework that takes two seconds. A named disk then keeps its previous contents. A power-off from inside Linux ends the VM too.
- The host locks the named directory for the session. A boot waits for clones in progress. Cloning refuses to overwrite another disk. Saved disks live in `~/Library/Application Support/boxcrane/vms/NAME/root.img`.
- A shell gets a Linux PTY and the initial terminal dimensions. Ctrl-C interrupts the foreground Linux job. With an explicit command, stdout, stderr and exit status pass through separately. Use `-i` for binary stdin, which the command gets as a pipe.

## Run a project locally

After installing Python in the example above, run this from a project directory with files you want to serve

```sh
/path/to/engine/out/boxcrane vm --name tools --share . --publish 8080:8000 \
  -- python3 -m http.server 8000 --bind 127.0.0.1
```

Open <http://127.0.0.1:8080> on the Mac. The guest sees the folder read-only at `/workspace`. Only share files you want the guest and the server to read. Boxcrane refuses your whole home directory and its parents. No Mac folder is shared by default.

`--publish` binds IPv4 loopback on the Mac and connects to guest loopback through a virtio socket. It works offline. One TCP mapping, eight simultaneous clients and a two-minute idle timeout are supported. It answers even while nobody reads the output of the command, which then waits, as in any pipe. On macOS 27, long streams and quick exchanges leave that socket and go through memory that Linux lends to the Mac: 2 MB for each stream, one stream for each 256 MB of the VM's memory, at most 16. Linux keeps such a page aside until the VM ends. Further streams, and all of them on an older macOS, use the socket. A separate `--net` switch enables NAT and DHCP for that boot. Treat a networked guest as having access to your network.

macOS has 253 addresses for the VMs of all apps and lends each for an hour. So `--net` runs one after another share one MAC address and with that one IP address, and parallel runs use the lowest free `.net-N` slot in `~/Library/Application Support/boxcrane/vms`.

## Sandboxes

`boxcrane sandbox` runs its VM in a mode of its own (`host/sandbox.blood`, `guest/sandbox.blood`). The CLI starts `boxcrane-vm --serve start NAME --sandbox` itself and passes variables and folder over a pipe. That VM has no SSH server and no keys, and its disk is an APFS clone whose flushes are not forced onto the drive. Unwritten blocks are read from the base disk (`hv/source.blood`). A root process in the guest serves commands. On our own VMs `exec.sock` leads straight to it over a VM socket, and on Apple's the commands go through `forward.sock`. `boxcrane-vm` ends the VM at once on removal and when its lifetime is over.

For a snapshot Linux freezes its file system while the Mac clones the disk, so the copy has an empty journal. `--from NAME` starts a sandbox from that copy. RAM that Linux reports as free and never used stays untouched, which spares tens of thousands of mappings (`hv/ram.blood`).

How a sandbox reaches the outside is one value, `wire.Egress`: `offline`, the default, `nat` with `--net`, or `proxy` with `--allow-host`. `needs_card()` on the Mac and `open_way_out()` in the guest are the two places that act on it. With `nat`, DNS questions wait in Linux until the DNS server of macOS answers (`guest/early.blood`).

`boxcrane-vm --unpack IMAGE` downloads an image once in a temporary VM and unpacks it onto an ext4 disk in `~/Library/Application Support/boxcrane/images` (`host/images.blood`). A helper in that VM keeps connections to the registry open and fetches all layers at once (`host/mirror.blood`). The engine still checks and unpacks them, and asks the registry itself if the helper cannot. The first sandbox also rewrites a fragmented `ubuntu.img` once, with the same bytes in fewer pieces, because each clone of a fragmented file is slow to write and to remove.

`--full --net` starts a sandbox as an ordinary workspace. `TEST_NET=1 python3 engine/sandbox_test.py` tests both. [Measurements](../benchmarks/sandbox-kbx/README.md).

### Egress proxy

With `proxy` the VM has no network card. A process in the guest (`guest/egress.blood`) listens on 127.0.0.1:3128 for proxy requests and on :3129 for the model API, and opens one VM socket to port 1028 of the Mac for each connection. Our VM socket device accepts calls of the guest only at that port and at most 128 at once (`hv/incoming.blood`), and joins each to a Unix socket. On Apple's framework the limit is 48 and the bytes travel in the frames of `wire/relay.blood`.

The proxy (`egress/`) is a process of its own, `boxcrane-vm --egress`, which starts the process of the VM with an almost empty environment and ends with it (`host/egress.blood`).

- Rules are `host`, `*.host` and either with `:port`. Without a port, 443 and 80 are open. A CONNECT tunnel must begin with a TLS ClientHello whose server name is the host of the tunnel and that has no encrypted ClientHello (`egress/hello.blood`). Port 80 takes no tunnels. What follows is relayed unchanged, so a different `Host` inside TLS remains possible where a CDN accepts it. Plain HTTP carries one request per connection.
- Each connection resolves its name once. If any address of the answer is private, loopback, link-local, reserved, or in a network of this Mac, the connection is refused. Otherwise it goes to one of the checked addresses.
- The model API is a fixed reverse proxy. It requires the placeholder, allows a short list of paths, drops all other credentials and unknown headers, and overwrites the key if an answer repeats it. Bodies are read whole, parsed strictly (`egress/json.blood`) and checked against tables of allowed fields, tool types and beta flags (`egress/shape.blood`). Response ids are remembered per sandbox. TLS is that of macOS (Network.framework, `egress/tls.c`). Answers are passed on as they arrive.
- Before the guest gets its first request, the process of one of our VMs enters a macOS sandbox (`host/confine.blood`). It can read no files of the user, start no programs, inspect no other processes, open no ports and connect only to its proxy. `bx forward` opens its listening socket itself and hands it over.

`bx claude` and `bx codex` (`host/agent.blood`) build on this. The CLI passes the key in a pipe. The disk gets the extended attribute `dev.boxcrane.untrusted`, which every clone inherits, and `power_on()` boots such a disk only as a confined sandbox (`host/untrusted.blood`). The patch is built in a fresh Git directory (`host/patch.blood`). Repositories with 1500 files or more and no Git attributes travel as a pack of Git objects, all others as a tar archive. `TEST_NET=1 python3 engine/egress_test.py` tests the proxy and both commands against a mock API.

## Check the engine

```sh
export PATH="$HOME/.blood/bin:$PATH"
(cd engine && blood pkg fetch && blood check engine.main && blood check guest.main && blood check wire && blood check pair && blood check hv && blood test hv)
engine/setup.sh
python3 engine/smoke.py
TEST_NET=1 python3 engine/smoke.py
BOXCRANE_VM=vz python3 engine/smoke.py
```

The tests use a temporary home and an empty executable search path. The opt-in test downloads a package and uses it after rebooting offline. For a quick rebuild of just the signed host and guest ramdisk, run `engine/build.sh`. The low-level host also accepts `engine/out/boxcrane-vm KERNEL RAMDISK DISK -- COMMAND` to test a disposable clone of a custom arm64 ext4 root.

On an M6 running macOS 27.2.1 with Boxcrane's Hypervisor.framework VMM and 16 KB-page Linux 6.18.71 kernel (`engine/kernel.sh`), the median elapsed time of 30 `engine/out/boxcrane vm -- uname -m` runs was **19.2 ms** (`p95 19.5 ms`). With `BOXCRANE_VM=vz` (Apple's Virtualization.framework), the same command took **94–95 ms** (vs 185 ms before `engine/kernel.patch`). Each run started a new offline VM using an already prepared local disk and included process startup and shutdown. This is a single-machine measurement.

## Who runs the VMs

`boxcrane-vm` has a VM program of its own, in `hv/`. It uses Apple's public Hypervisor.framework, which only gives us CPUs and an interrupt controller. The rest is ours: the devices, the firmware calls and the boot of Linux. Virtualization.framework does all of that itself, but takes about 70 ms before Linux runs its first instruction.

| | Usually | With `BOXCRANE_VM=hv` |
|---|---|---|
| macOS 27 and later | our own | our own |
| macOS 15 and 26 | Apple's Virtualization.framework, because ours was never tested there | our own. On macOS 15 only without a network, which macOS gives there to root alone. Otherwise an error |
| `--share`, on any macOS | Apple's, a folder needs its virtio-fs | an error |

If our own VM does not get as far as the first process in Linux, or macOS refuses it a network by then, Apple's framework starts the VM with the same disk. No command has run by then, and the first VM is gone and has closed the disk. Later failures are never tried again, because the command may have run. After such a fallback a line in `boot.log` says why, for `boxcrane vm` in `~/Library/Application Support/boxcrane/vms/engine.log`. If it took more than a second, the command says so too.

`BOXCRANE_VM=vz` always takes Apple's framework. `BOXCRANE_VM=hv` takes our own, and fails if that cannot do the job or does not start. Use them to find out whether a problem comes from one of the two. Any other value is an error. A workspace does not remember it, and `bx --host` does not pass it on.

Two things differ between the two. If you pause `boxcrane-vm`, for example with Ctrl-Z or `kill -STOP`, Linux stands still too when our own program runs it. Apple's VM is another process and goes on. And if a signal from outside ends an interactive `boxcrane vm` that is still starting, ours mostly ends with code 125, and Apple's by that signal. At the prompt, both put your terminal back and end with 125.

**The price: less separation.** Apple emulates the devices of a VM in a sandboxed process of its own. A program in Linux that breaks out of its VM is then still locked in there. Ours run in `boxcrane-vm`, with the rights of your user, so a mistake in our devices could reach your files. Therefore everything that Linux says to a device counts as hostile. Every address in the memory of the guest goes through `hv/ram.blood`, which refuses those that are not part of it. The devices only read and write pieces that it has checked. Blood also checks every index into our own memory. If you run code that you do not trust at all, `BOXCRANE_VM=vz` gives you Apple's sandbox.

**How the parts fit.** `host/own.blood` starts the VM on a thread and gives everybody else descriptors: one with what Linux prints, one that ends when the VM does, and one connection for each call into it. So all other code is the same for both kinds of VM. Each CPU of the VM is a thread. It leaves Linux when that writes to a device. When Linux restarts or switches itself off, the VM ends and says so, where Apple's framework would boot it again.

**How a VM starts.** Much of the start happens at the same time. While one thread clones the disk, another makes the VM and its interrupt controller. A thread of the disk writes the first page of the clone once, because macOS takes 0.2 to 0.7 ms for that and Linux would wait. In Linux, a child of init starts all CPUs but the first while init mounts the disk. No command runs before they are there.

**Reads of a new clone.** macOS keeps what was read from a file in its memory, but a clone is another file. So for `boxcrane vm`, `boxcrane-vm` reads what Linux has not written yet from the image that the disk was cloned from (`source.blood`), and all else from the clone. That saves 3 ms at every start. It does so only for images that Boxcrane itself replaces as a whole. If you name a disk of your own, all reads go to its clone.

**After a pause a start takes three times as long.** If the Mac was idle for a moment, macOS runs new work on its Efficiency cores at a low clock. Priorities, real-time threads and helper threads change nothing about that. So `boxcrane vm -- true` takes about 14 ms right after another one, and about 43 ms after a pause.

**Some starts took up to 2 s, and we do not know why.** On an M6 with macOS 27.2.1, 9 of about 700 starts took 0.03 to 2.2 s longer, in four spells of some seconds. After that there was none in more than 12,000. Linux had not come further than the setup of its memory, timer and first threads. Until Linux says its first word, `boxcrane-vm` now takes its CPU out of the guest for an instant every 10 ms. That may or may not help. If a start takes more than 100 ms until then, a line with "Linux took" says where Linux was: in `boot.log`, or for `boxcrane vm` in `engine.log`. Please report it.

**Free memory and disk space go back.** Linux names the blocks of memory that it has freed, and `ram.blood` puts empty pages in their place before Linux may use them again. The old ones are marked as free, so macOS does not have to keep what is in them. It no longer counts them for the VM, but they stay in its memory until it takes them for something else, and it may drop other things first, such as files it has read. So the footprint of a VM can be much lower than what the Mac could use at once. Blocks of deleted files become holes in the image.

**How large a VM looks.** macOS counts a page of memory once for Linux, and once more if `boxcrane-vm` has touched it too, for example to put data from the disk there. So a VM that has read many files looks far larger than it is. Once it has grown and then kept its size for five seconds, `boxcrane-vm` takes the RAM out of its own page table. The pages stay where they are. That takes about 20 ms. If a device gets work meanwhile, the rest waits until later, so nobody waits for more than one part of 8 MB. Activity Monitor then shows what Linux has used, without files that Linux was given in advance and never looked at.

**Network.** A VM gets an interface of macOS's vmnet with NAT (`wire.blood`), and Linux sees a virtio network card (`net.blood`). As with Apple's framework, VMs reach the Mac and the internet but not each other. This needs macOS 26, because before that only root or a program with a permission from Apple gets an interface. macOS needs 7 ms for an interface if another VM has one, 0.1 s for the first, and 0.2 s if no VM had a network for a minute. So it is asked for first, Linux starts meanwhile, and packets wait until the interface is there.

## A GPU for Linux

```sh
bx start dev --gpu                 # an Ubuntu workspace, --no-gpu takes it away again
boxcrane vm --gpu --net            # a throwaway VM
apt install vulkan-tools && vulkaninfo --summary      # in the workspace, with sudo
```

Any program that uses Vulkan, compute or graphics without a window, runs on the GPU of the Mac. Linux gets a `/dev/dri/renderD128`, and in `/dev/boxcrane-gpu` a Vulkan driver for glibc from 2.28 on and one for musl. The variables `VK_DRIVER_FILES` and `VK_ICD_FILENAMES` name them. There is no CUDA, no OpenGL and no screen. It needs macOS 27 and our own VM program: `--share` and `BOXCRANE_VM=vz` are refused together with `--gpu`, and Apple's framework never takes over.

**It is a download of its own.** The first start with `--gpu` gets the GPU pack, or `bx gpu install` does. Nobody else has any of it: without `--gpu` a VM has the same kernel as before, `boxcrane-vm` loads no other library, and there is no other process. To build it yourself, run `engine/gpu/build.sh`, which needs Xcode.

**How it works.** `hv/gpu.blood` is a virtio GPU that speaks only what Mesa's Venus driver needs. Each program that opens the GPU gets a process of its own on the Mac, `boxcrane-gpu`: upstream's virglrenderer with a few patches (`gpu/patches`), and MoltenVK, which turns Vulkan into Metal. Memory of the GPU is mapped into the VM, so nothing is copied.

**What it can do to your Mac.** A program in a VM with `--gpu` can use your Mac's GPU. It runs in a VM, and its GPU work in a process with a sandbox (`gpu/worker.sb`) that has no network, cannot read your files and cannot start programs. But its shaders do reach Apple's graphics driver, which is part of macOS. **Do not give a GPU to code that you would not open in a browser.** `boxcrane-vm` never looks into what a program says to the GPU or into its memory. It passes both on.

- **When a program loses the GPU,** because its process on the Mac crashed or was ended, it gets a `SIGBUS` as soon as it touches memory of the GPU. Linux has no way to tell it that work has failed, and without this it would take old numbers for results. Other programs and the VM go on. `boot.log` says why, for `boxcrane vm` the terminal.
- **Work without an end:** macOS lets a shader run for as long as it likes, and everything else on the screen gets slow. So who finishes nothing for about 30 s loses the GPU. Each queue counts by itself, also if it only waits for the program or for another queue. Otherwise a program could keep the GPU with such a shader in one queue and a little work in a second one.
- **Memory:** all programs of a VM together get 5/9 of the Mac's memory, or what `--gpu-memory MiB` says. Vulkan answers `VK_ERROR_OUT_OF_DEVICE_MEMORY` beyond that. It is not part of the VM's own memory. What the processes on the Mac need for themselves has the same limit: a program that makes objects without end loses the GPU.
- **At most 16 programs at once.** They cannot share memory of the GPU with each other.
- **Containers** get it with `docker run --gpus all`, see [In containers](workspaces.md#in-containers). All others cannot open it, but for those with `--privileged`.
- **No buffer device addresses.** MoltenVK computes wrong results with them ([issue 2876](https://github.com/KhronosGroup/MoltenVK/issues/2876)), so programs do not see that feature. `BOXCRANE_GPU_DRIVER=/path/to/libvulkan_kosmickrisp.dylib` tries another Vulkan driver for the Mac.

`gpu_test.py` tests all that in real VMs, and `containers_gpu_test.py` in containers.

## Who runs the containers

`bx start NAME --docker` gives a workspace the `docker` command, and an engine of our own answers it, `container/`:

```sh
bx start dev --docker
export DOCKER_HOST="unix://$HOME/Library/Application Support/boxcrane/machines/dev/docker.sock"
docker run --rm alpine echo hello   # on the Mac
```

Docker's own engine (Moby) is in the workspace too. Which one runs is decided at each start:

| | |
| --- | --- |
| A new workspace | our own |
| One with images, containers, volumes or Swarm services of Docker's engine | Docker's, so that nothing seems to be gone. `bx start` says so |
| `BOXCRANE_DOCKER=moby bx start dev` | Docker's, for this start |
| `BOXCRANE_DOCKER=native bx start dev` | our own, for this start |

What is on the disk decides, and not a setting, so a fork goes on as its original does. Before the Mac chooses, the first process in the VM looks into `/var/lib/docker`, and where `data-root` in `/etc/docker/daemon.json` says, also at what `userns-remap` has put there (`has_moby_data` in `guest/docker.blood`). It does not count that Docker's engine has merely run there.

**To move a workspace to our own engine,** take images and volumes along. Containers have to be made anew. First stop those that write to a volume.

```sh
# All images that have a name. If there are none, leave out this line and the one with `docker load`.
bx exec dev -- sh -c 'docker save -o images.tar $(docker images --format "{{.Repository}}:{{.Tag}}" | grep -v "<none>")'
# Each volume, here db:
bx exec dev -- sh -c 'docker run --rm -v db:/from ubuntu tar -C /from --numeric-owner --acls --xattrs -c . >db.tar'

bx stop dev && BOXCRANE_DOCKER=native bx start dev
bx exec dev -- docker load -i images.tar
bx exec dev -- sh -c 'docker run --rm -i -v db:/to ubuntu tar -C /to --numeric-owner --acls --xattrs --xattrs-include="*" -x <db.tar'
```

Do not copy the folders of volumes themselves. With `userns-remap`, Docker's engine keeps other owners on the disk than its containers see, and ours would show those.

The old data stays, and as long as it does, a start without `BOXCRANE_DOCKER` goes back to Docker's engine. Once you miss nothing, `sudo rm -rf /var/lib/docker` in the workspace deletes it for good. If `data-root` in `/etc/docker/daemon.json` names another folder, it is that one.

About our own engine:

- **No daemon on the Mac.** `docker.sock` is there as long as the workspace runs, but not with Docker's own engine. The VM socket device answers it, so nothing lies between the `docker` command and the engine. In a VM of Apple's framework a relay does that. At most 24 clients fit in there at once, and one `docker run` is up to three of them. Whoever finds no place within two seconds is told so.
- **Containers do not depend on the engine.** If it crashes, `keeper.blood` starts the next one, which goes on with all containers that have run for more than 2 ms: their output, input, exit codes and logs. Commands of `docker exec` go on too, but nobody hears what they print from then on. What the engine writes about itself is in `/var/log/boxcrane-docker.log` in the workspace.
- **Rights are those of Docker:** 14 capabilities, no devices of the workspace, and a filter for system calls. Programs with the setuid bit, such as `sudo`, work. `--security-opt no-new-privileges` prevents that.
- **`docker build` works**, see below.
- **`docker compose` works,** with the client on the Mac and with the one in the workspace, and so does `boxcrane up`. See below.
- **Works:** `run`, `create`, `start`, `stop`, `restart`, `kill`, `pause`, `rm`, `exec`, `attach`, `logs`, `ps`, `inspect`, `wait`, `rename`, `update`, `stats`, `top`, `cp`, `events`, `login`, `pull`, `push`, `images`, `tag`, `history`, `rmi`, `save`, `load`, `import`, `commit`, and `prune` for containers, images, networks and volumes. Networks of your own, `bridge`, `none`, `host` and `container:NAME`, volumes and folders of the workspace with `-v` and `--mount`, ports with `-p` and `-P`, limits for memory, CPUs and processes, `--cpuset-cpus`, `--ulimit`, `--sysctl`, `--oom-score-adj`, `--link`, `--volumes-from`, `--health-cmd` and what belongs to it, `--restart`, `--init`, `--privileged`, `--gpus`, and logs with `max-size` and `max-file`. All filters of `docker ps`, also by pattern (`name=^web$`).
- **Not yet:** IPv6 between containers, drivers other than `bridge` and `local`, volumes with options other than those for a folder of the workspace, `--pid`, `--ipc` and `--uts` of others, `--device`, `ps --size`, `diff` and `export`. The engine refuses what it does not know and says so.
- **Ports are opened on the Mac.** `-p 8080:80` listens there on all addresses, as with Docker, so others in your network can reach it. `-p 127.0.0.1:8080:80` is only for the Mac. The data goes the way of `bx forward`, straight to the container's address: there is no proxy and no rule in between. Programs in the workspace reach the same port at `127.0.0.1`. A port is closed before anybody hears that its container has ended. It is refused if a program on the Mac, or in the workspace, has it already. 256 connections are served at once, at most 192 of them of one port, and 48 and 32 with `BOXCRANE_VM=vz`. About a thousand others can wait for a place, and a port whose server hangs keeps nobody away from the others. What a client has sent before it left waits until the server takes it, unless the server takes nothing for ten minutes.
- **Networks of your own are kept apart** by rules of nftables that go by interface and not by address, see `walls.blood`. An `--internal` one reaches nothing outside, not by asking for names either.
- **Names:** on a network of your own, containers find each other by name, alias and short number (`dns.blood`). `host.docker.internal` is the Mac, on the usual network as well. It reaches what listens on all addresses of the Mac, not what listens only on the Mac's `127.0.0.1`.
- **Volumes** are folders below `/var/lib/boxcrane/docker/volumes`. An empty one gets what the image has at that place.
- **It has a store of its own** below `/var/lib/boxcrane/docker`. It does not see the images and containers of Docker's engine, and does not touch them. Nor does it read `/etc/docker/daemon.json`.
- **An image, a container, a network or a volume is there as a whole or not at all,** also if the Mac loses its power in the middle. What a client was told is on the disk by then. Only containers with `--rm` are not kept, and what a container writes, or `docker cp` puts into it, gets there when Linux writes it, as with any program. If the disk of the workspace is full, whoever changes a container or an image hears that it is not saved yet.
- **Layers are shared by what is in them,** however they were packed and wherever they came from. `save` and `push` put the archive of a layer together again, byte for byte.
- **`bx start` waits for containers that start with the workspace** (`--restart always` and `unless-stopped`). They get the DNS servers of now, but the first packets may still have to wait for macOS.
- **A container that cannot hear its stop signal is ended at once,** where Docker waits ten seconds. That is so if its first program does not handle the signal, or, with nothing else running, hands it on to itself, as Node does.
- **`docker cp` and archives from others:** whoever unpacks one has made the target its root before, and has only the rights to change files there. Devices in an archive are never made.

### Health checks and Compose

A health check is a command in the container, like one of `docker exec`: it has the container's user, rights, limits and variables, and nothing of the engine (`health.blood`). The engine's clock starts it, and nothing waits for it.

- **Each check has a cgroup of its own** below that of its container. One that takes too long is ended with everything that it has started. Docker ends only the first program and leaves the rest. What a check that ends in time has left running stays, as with Docker, because some checks start again what they find missing.
- **A check is over when its program ends,** also if something in the background still has its output. Docker waits for that, and then the check is sometimes late and sometimes not.
- **If the engine ends in the middle of a check,** the next one ends that check, keeps the state that the container had, and goes on.
- `docker inspect` shows the last five checks with the first 4 KB of what each has printed. While a container stands still or has ended, it is `unhealthy`, as with Docker.

`docker compose` with version 2.40 in the workspace and 5.8 on the Mac: `depends_on` with all three conditions, several networks with aliases and addresses, `network_mode` of all kinds, replicas and `--scale`, profiles, `build`, secrets and configs, named volumes and those that are a folder (`driver_opts` with `o: bind`), `links`, `ulimits`, `sysctls`, `up --wait`, `--exit-code-from`, `run`, `exec`, `cp`, `logs -f`, `top`, and changed or orphaned services.

- **`docker compose up` listens first.** It asks for events and for its first start at the same time, and waits for ever if a container has ended before it listens. Here that takes a millisecond, so the start waits until Compose listens, for 0.2 s at most.
- **`docker compose` on the Mac** sends paths of the Mac, and the workspace has none of them. A folder that a project mounts is empty there. `boxcrane up` copies what the project needs, and `docker compose` in the workspace works on files that are in there.
- **The ports of a project that `boxcrane up` has started are only for this Mac,** also without `127.0.0.1:` in the file. With `docker compose up` they are open for your network, as with Docker.
- **On the usual network,** a `--link` is a line in `/etc/hosts` with the address that the other container has at that moment.

### How it builds

`docker build -t app .` needs nothing to be set up: `docker buildx` and `docker compose build` speak BuildKit's protocol, and the engine answers it itself. There is no `buildkitd` and no `dockerd`. `DOCKER_BUILDKIT=0` works too, with the same cache.

- **Nothing runs without a build.** The first request starts the *builder* (`builder.blood`), a process of 2 to 3 MB beside the engine. A minute after the last build it ends, and Linux takes back the files that builds have read.
- **Each build is a process** (`build.blood`), and stages that do not need each other are built at the same time (`build_many.blood`). A `RUN` is a sandbox like any container, with the same rights. `COPY` and `ADD` are done by that process.
- **The cache** goes by content: a file that only got a new time changes nothing. Of a folder on the Mac only what is new is sent. `docker builder prune` and `docker buildx du` work. Before the builder ends, it removes steps that nobody has used for a month, and the oldest ones beyond 20 GB.
- **Works:** private base images with the login that the client has, several stages, `--target`, `--build-arg`, `--secret`, `--ssh`, `--build-context`, `--no-cache`, `--ulimit`, `.dockerignore`, texts in the Dockerfile (`<<EOF`), `ONBUILD`, `ADD` of archives and addresses, `COPY --link`, `--parents` and `--exclude`, and `RUN --mount` of all types. Targets of `docker buildx bake` that build on each other, and `service:` in Compose.
- **The result is the one that Docker has.** More than 400 random Dockerfiles and a few hundred written ones gave the same files, owners, modes, links and configuration with Docker's own builder, or the same refusal. Some things differ on purpose: a time that `touch` gives a folder stays, devices in a context are left out, two names of one file that became two files are copied again, a new address behind the same name in `--add-host` builds again, and a `RUN` reads from `/dev/null`. What a `RUN` writes below a `VOLUME` goes into the image.
- **Not yet:** other platforms than `linux/arm64`, `--push`, `--output` to a folder or file, a cache in a registry, a Git address as context, frontends other than Docker's own. They are refused. `# syntax=docker/dockerfile:…` is accepted, but not downloaded: this engine reads that language by itself. With Apple's VM (`BOXCRANE_VM=vz`) only three builds from the Mac can run at the same time: each has up to seven connections, and 24 is the limit there.
- **What is sent to be built is hostile.** Linux itself looks up every name in an image or in what a client has sent, below a folder that is open already (`openat2`, see `tree.blood`). So neither `..` nor a link leads out, also not if a file changes at that moment. Archives are unpacked by our own code, and `gzip`, `xz` and `bzip2` run without any rights.

Whoever ends a build, by Ctrl-C, by `bx stop` or by killing a part of the engine, leaves nothing behind: all of a build is in one cgroup, and its mounts are in a namespace that ends with it.

Five programs test it from the Mac. All need `DOCKER=/path/to/docker` and Docker Hub:

- `containers_test.py`, with more in `containers_test_more.py`: what a container is, what Docker's users expect, what archives of people who mean harm can do, and what happens when a part of the engine ends, or the whole VM (`KILLS=20` does that twenty times).
- `containers_compose_test.py`, with projects in `containers_compose_projects.py`: health checks and Compose, with the client of the Mac and that of the workspace. `ENGINE=moby` runs the same tests with Docker's own engine, to see that they say what Docker does.
- `containers_build_test.py`: `docker build`, with `docker buildx` and the old builder. `containers_build_attack.py` is the part that tries to get out.
- `containers_fuzz.py [SECONDS] [SEED]`: clients that send nonsense, never finish, or are too many.
- `containers_stress.py [CONTAINERS]`: ten thousand containers, and whether anything is left of them.

## Scope

The lightweight `vm` command boots Alpine as root. It has no OCI registry or image-layer support, Docker API, detached VM service, live terminal resizing or graphical desktop. The separate `machine` command runs detached Ubuntu guests with optional Docker Engine. The guest is experimental. Use trusted workloads and keep important data backed up.

The [Apple container](https://github.com/apple/container) and [containerization](https://github.com/apple/containerization) projects informed the design. Host, guest and transport code live in `host/`, `guest/` and `wire/` respectively.
