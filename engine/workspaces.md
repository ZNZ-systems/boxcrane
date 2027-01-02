# Run coding agents on Apple silicon

Keep your editor on the Mac and put the working tree, compilers, dependencies, containers and long-running processes on an Ubuntu ext4 disk. Boxcrane uses Apple silicon hardware virtualization. The VM runs arm64 Linux with its own kernel. macOS still hosts the VM.

## Set up a Mac once

The fastest path uses Homebrew and downloads the SHA-256 verified 16 KB Linux kernel + Ubuntu 24.04 ARM64 and Alpine base images, configures `~/.ssh/config.d/boxcrane` (`Host bx-*`), and installs Claude Code and Codex skills automatically:

```sh
brew install pzep1/tap/boxcrane
bx init
bx start dev --cpus 8 --memory 12288 --docker
bx shell dev
```

Or build everything from source on an Apple silicon Mac with Xcode Command Line Tools, Homebrew, and [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23) on the same APFS volume as your home folder:

```sh
brew install lld e2fsprogs
engine/agents.sh
engine/install-agents.sh
export PATH="$HOME/.local/bin:$PATH"
bx start dev --cpus 8 --memory 12288 --docker
bx shell dev
```

Adjust the CPU and memory limits to leave room for macOS. The example uses 8 virtual CPUs and 12 GiB RAM. The defaults are 4 CPUs and 8 GiB. Memory is a limit, not a reservation. On macOS 27 or newer, memory that Linux frees is available to the Mac again within seconds, without compression or swapping. A workspace that has been idle for five minutes also gives up its file cache, except for one eighth of its RAM. The number in Activity Monitor falls only once macOS takes the memory, and can rise until then. Docker works only when enabled. Settings persist across starts. Use `--no-docker` at the next start to disable it.

The first script builds the signed Blood host, the Linux guest init, a sparse 64 GiB Ubuntu 24.04 disk and Boxcrane’s 16 KB-page Apple silicon Linux 6.18.71 kernel (`engine/kernel.sh` + `engine/kernel.defconfig` + `engine/kernel.patch`). It downloads a [Kata bootstrap kernel and Alpine tools](README.md), [Ubuntu Base](https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/), Linux 6.18.71 source and Node.js with pinned hashes. Provisioning and kernel compilation run inside temporary VMs using Ubuntu packages and the npm registry. Package updates can change the resulting image. Allow a few GiB of free space for setup plus space for your projects. The template is checked with e2fsck before installation.

The second script installs `bx` in `~/.local/bin` and a private copy of the runtime in `~/.local/share/boxcrane/agents`. It leaves the Homebrew release and your shell configuration alone. Without installing, substitute `engine/out/boxcrane machine` for `bx` throughout. Rebuilding updates the base for future machines. Existing Ubuntu disks keep their packages.

To update later, pull the checkout and run both scripts again. If only the kernel changed, `engine/kernel.sh` followed by `engine/install-agents.sh` is enough. It compiles the kernel in a temporary VM with up to 12 CPUs and 8 GiB of RAM, and only when the config, patch or version changed. Existing workspaces use the new kernel from their next start. With an older kernel every VM starts more slowly and keeps the memory that it no longer uses, containers take longer to remove, `docker build` fails for most Dockerfiles, and `ping` needs `sudo`. Images pulled with it lack file capabilities until you remove them and pull them again. `bx init` downloads a prebuilt kernel and keeps the one that is there, so run `bx init --force` after an update. That also replaces the Ubuntu base image and the installed skills.

## Install agent skills

To keep your sign-in on the Mac, install the [Boxcrane skill](../skills/boxcrane/SKILL.md) from the Boxcrane checkout after setting up `bx`. The skill can start a fresh VM and import your project, or use a workspace you name.

```sh
engine/install-skills.sh
```

This installs a copy in [Claude Code](https://code.claude.com/docs/en/skills) at `~/.claude/skills/boxcrane` and [Codex](https://developers.openai.com/codex/skills/) at `~/.agents/skills/boxcrane`. Add `--claude` or `--codex` for one client. Add `--project /path/to/repo` to install under that directory instead of your home folder. Choose one scope to avoid duplicate entries.

Start a new session from your own Git checkout. For example, try one of these prompts.

- **Claude Code** — `/boxcrane Run the test suite in a fresh Ubuntu workspace, fix failures there and show me the patch.`
- **Codex** — `$boxcrane Use the existing dev workspace. Start the app there and forward its port to my Mac.`

The skill sends project commands through `bx`. Existing client permissions still apply. The source checkout and guest are independent. Review the import and fork caveats below, especially for tracked secrets. A client running inside Ubuntu needs its own setup and authentication.

To uninstall, remove the installed `boxcrane` skill folder for that client. To upgrade, move the old folder outside the skills directory and rerun the installer. It refuses to overwrite modified or older copies.

## Give an agent a project

In a Git checkout on the Mac, run

```sh
bx import dev .
bx run dev -- git status
bx agent dev
```

Import copies a Git archive of **HEAD** into `~/project` and initializes an independent Git repo. Commit work you need first. The archive excludes history, remotes, unstaged edits, untracked files, submodule contents and paths marked export-ignore. **Tracked secrets are included.** Import refuses to overwrite an existing project. For history, submodules or Git LFS, clone directly inside Linux instead. The patch command below requires the baseline made by import.

`bx agent` opens Codex in tmux. Sign in inside Linux if you use this mode. Device code sign-in works without a browser in the VM. Press **Ctrl-B**, then **D** to detach. Run the same command to return. `bx shell dev` gives you a separate persistent tmux shell. `bx ssh dev` opens an ordinary SSH session.

Already using an agent on the Mac? Give it the following instructions after import. This workflow keeps model authentication on the host.

> Run commands in Linux with `bx run dev -- COMMAND ARG...`. Use `bx run dev -- bash -lc '...'` for pipelines. Edit files only in the imported project. Run the project's tests there. Show me `bx diff dev` when finished. Leave my Mac checkout untouched.

`bx exec dev -- COMMAND` starts in the Linux home directory. Both commands preserve stdin, stdout, stderr and the exit code. For example, from the Mac you can pipe a source file to a Linux build or inspect a service.

```sh
bx exec dev -- uname -m
bx run dev -- docker compose up -d
bx forward dev 8080:3000
```

A command started with `bx exec` or `bx run` ends when its client is gone, for example after Ctrl-C or a tool's time limit. Everything it started gets SIGTERM, and SIGKILL after 5 seconds, also what runs below `sudo`. Only what is detached stays, together with all that it started itself:

- what you start with `nohup`, `setsid`, `tmux` or `docker run -d`, and daemons
- a process whose input, output and errors all go to files or `/dev/null`. Shells give a background job `/dev/null` as input, so this is enough:

```sh
bx run dev -- sh -c 'npm run dev >dev.log 2>&1 &'
```

Two cases may surprise you:

- `npm run dev 2>&1 | tee dev.log >/dev/null &` ends, because its output goes to a pipe. Write to the file directly, as above.
- `make </dev/null >make.log 2>&1` stays, even in the foreground, because all three go elsewhere. Leave out `</dev/null` if it should end with its client.

If you start several background jobs on one line of Bash, give each one `</dev/null`. Bash does that only for the first.

A command that ends by itself never takes anything with it. Three kinds run on without their client: commands that have to go through SSH, for example because 64 others are running ([all cases](#connect-an-editor-or-another-mac)), commands with `bx --host`, and processes of root if `agent` may no longer use `sudo` without a password.

Leave the last command running and visit http://127.0.0.1:8080 for a service listening on guest port 3000. Press Ctrl-C to close the tunnel. A port that a container publishes with `-p` is open on the Mac without that. Containers, Compose and builds run in Ubuntu. No Docker Desktop or Apple container daemon is needed for this workflow.

With `--docker`, Boxcrane's own engine runs the containers. It is ready when `bx start` ends, and so are containers with `--restart always` or `unless-stopped`. A workspace with one idle Ubuntu container takes about 110 MB of the Mac's memory. [Who runs the containers](README.md#who-runs-the-containers) says what it can do and how to use Docker's own engine instead. The rest of this section is about that one, which also goes on in workspaces that have images, containers or volumes from it.

Its socket is there from the start, but `dockerd` starts when something first connects to it. Until then it takes about 4 MB of the Mac's memory. After that a new workspace with one idle container takes about 400 MB. The first command waits about 0.2 seconds longer.

In Boxcrane's own VM, `dockerd`, `containerd` and their helpers leave the memory again that their program files take, once Docker has had no work for 40 seconds, and at most every five minutes. The same workspace then takes about 230 MB, and more if it has built many images, because Docker keeps a list of all their parts in memory. The next Docker command then takes 10 to 15 ms longer, and those after it do not. Work is everything that takes Docker 200 ms of CPU within 10 seconds, such as a build, and every container that is new or gone. Health checks and `docker exec` are too small to count, and so is a very slow pull. Files of images and containers stay where they are. If `daemon.json` sets `data-root`, only builds and other larger work count. In this VM each CPU also sets fewer free pages aside for itself, with or without Docker.

Containers with a restart policy and Swarm services start `dockerd` together with the workspace, and so does an `/etc/docker/daemon.json` with `hosts`, `group` or `data-root`.

If `dockerd` cannot start, the workspace still opens, and Docker commands say what is wrong. The log is `/var/log/boxcrane-docker.log` in the guest. After you have fixed the cause, the next command that comes at least 3 seconds after the failure tries again. A `dockerd` that ends later is started again by the next Docker command, which stops containers that kept running without it and applies restart policies, as on any Linux host. `sudo pkill dockerd` is therefore enough to load a changed `daemon.json`, unless you add `hosts`, `group` or `data-root`: those need a restart of the workspace.

`bx init` also sets up [Docker on demand](../docs/workspaces.md#docker-on-your-mac) for the `docker` command of the Mac, in a workspace named `docker`. `bx docker remove` undoes that.

## Use the GPU of the Mac

```sh
bx start dev --gpu                 # needs macOS 27. The first time it downloads 11 MB
bx exec dev -- sudo apt-get install -y vulkan-tools
bx exec dev -- vulkaninfo --summary
```

Programs that use Vulkan then run on the GPU of the Mac, for example `llama.cpp` built with `-DGGML_VULKAN=ON`. Every program of the user `agent` finds the driver by itself. The GPU stays until a start with `--no-gpu`. See [A GPU for Linux](README.md#a-gpu-for-linux) for its limits, and read there what it means for the safety of your Mac before you run code of others with it.

### In containers

```sh
bx start dev --gpu --docker
bx exec dev -- docker run --rm --gpus all -v /home/agent/models:/models \
  ghcr.io/ggml-org/llama.cpp:full-vulkan --bench -m /models/MODEL.gguf -ngl 99
```

Images need nothing for it, whether they are made of Ubuntu, Debian or Alpine: the container gets the device, a Vulkan driver for its C library and the variables that name it. What the image or `-e` says about these variables counts more. A program that uses Vulkan has to bring the loader (`libvulkan1`, in Alpine `vulkan-loader`), as on any Linux. `docker exec` and other users than root have the GPU too. In a Compose file, `gpus: all` or the usual `devices` with `capabilities: [gpu]` ask for it. All this is done by Boxcrane's own engine. A workspace that [stays on Docker's](README.md#who-runs-the-containers) refuses `--gpus`.

- **There is one GPU,** so `--gpus all`, `--gpus 1` and `--gpus device=0` mean the same. More than that is an error, and so is `driver: nvidia`: this is a Vulkan GPU, and CUDA does not run here.
- **A container without `--gpus` cannot open the GPU,** also not with a device file that it makes itself. The exception is `--privileged`, which opens all devices of the workspace, as with Docker. In a workspace with `--gpu` such a container can use the GPU.
- **A container that loses the GPU** ends with exit code 135 (`SIGBUS`). `docker logs` and `docker inspect` then say so, and `boot.log` of the workspace says why. Other containers go on.
- **`docker run -m` does not count memory of the GPU.** The limit for that is `--gpu-memory` of the workspace, for all containers together.

## Work on two approaches at once

```sh
bx fork dev alternate
bx start alternate --cpus 3 --memory 3072
bx list --json
bx shell alternate
```

Fork creates an APFS disk clone that shares storage until files change. A live fork syncs the guest first and gives crash-consistent disk state. Stop the source first for a clean database snapshot. Several forks can run at once, also while the source starts or stops. Each clone gets new SSH keys and default resource limits. **Everything saved on the disk, including login tokens, is copied.** Fork before signing in if tasks should have separate credentials. RAM, processes, tmux sessions, /tmp and /run are excluded.

Back in the original Mac checkout, review either workspace's changes. The patch includes commits since import, working tree edits, deletions and new non-ignored files, including binary files. It leaves the guest's Git index alone.

```sh
bx diff alternate > /tmp/alternate.patch
git apply --stat /tmp/alternate.patch
git apply --check /tmp/alternate.patch
```

Review the contents before applying with `git apply /tmp/alternate.patch`. Keep independent backups of important work.

## Share one VM across parallel agents (`bx ws`)

To run several coding agents in parallel without paying per-VM RAM, page cache, or package-store overhead, use several workspaces inside one running VM:

```sh
bx ws import dev agent-a .
bx ws fork dev agent-a agent-b              # instant copy, 0 MB extra VM RAM
bx ws exec dev agent-a -- npm test
bx ws exec dev agent-b --isolated -- make   # hides the other workspaces and their processes
bx ws diff dev agent-b | git apply --check
bx ws list dev --json
bx ws rm dev agent-b --yes
```

With `--isolated` the command sees only its own workspace, its own processes and its own `/tmp`. Other workspaces and `~/project` are hidden. It runs as `agent`, and `sudo` does not work inside. The rest of the home folder, network ports and Docker stay shared. This prevents accidents between agents, but it is not a security boundary. See [what `--isolated` does](../docs/workspaces.md#what---isolated-does).

Use `bx fork` + `bx start` when you want full kernel/disk VM isolation; use `bx ws` when parallel agents can share one kernel, Linux page cache, pnpm/cargo store, and Docker engine.

## Target an always-on Mac mini or Studio (`bx remote`)

Run `bx` from a MacBook against an always-on Apple silicon Mac over SSH or Tailscale:

```sh
bx remote add mini user@mac-mini.ts.net
bx remote default mini
bx start dev --cpus 8 --memory 16384 --docker
bx import dev .
bx run dev -- npm test
bx forward dev 8080:3000    # private Unix-socket chain to localhost:8080
```

Leave about a third of the CPUs to macOS. On a 12-core Mac that was also busy itself, builds in a VM with 12 or 10 CPUs sometimes stood still for seconds. With 8 they did not.

Override the default host per command with `bx --host local ...` or `BX_HOST=mini`.

## Connect an editor or another Mac

`bx init` (and `bx ssh-config`) writes `Host bx-NAME` entries to `~/.ssh/config.d/boxcrane` and adds `Include config.d/boxcrane` to `~/.ssh/config`, so `ssh bx-dev` and Remote SSH editors work directly. You can also use a workspace's standalone config path:

```sh
config="$(bx config dev)"
ssh -F "$config" dev
scp -F "$config" ./input.txt dev:/tmp/
```

The path stays the same when the port and host key change after reboot. The Mac makes a new host key for each boot, hands it to the guest over the VM channel and pins its public half. Boxcrane also creates a separate client key for each workspace, and disables SSH agent forwarding.

`exec` and `run` do not use SSH either. The process that owns the VM passes them on to a small server in Linux, which runs as the same user, with the same groups, limits and environment as an SSH login. SSH takes over if that server does not answer within one second (two for calls without input), for calls beyond 64 at once, in workspaces that an older version started, and if one of these files exists, because only sshd understands them: `~/.pam_environment`, `~/.ssh/rc`, `/etc/ssh/sshrc`, `/etc/nologin`. It is always one or the other: no command runs twice. Up to 250 of the further calls share one SSH connection.

`start` returns once Linux runs commands. If no other VM on the Mac has a network, macOS needs about another tenth of a second to build one. Nothing fails meanwhile: Linux has its address already, and what programs send waits until macOS is ready. Names take longer than addresses then, up to three seconds, because the DNS server of macOS begins last. Questions to it wait too. The first SSH login follows in the background. If it fails, the workspace keeps running, `boot.log` has the reason, and `ssh`, `shell`, `import` and `diff` say it at once.

`forward` does not use SSH. The process that owns the VM listens on `127.0.0.1` and closes the port when the command ends. `bx forward dev --list` shows the running forwards of a workspace, `bx forward dev --stop 8080` ends one that runs in the background. All forwards of a workspace together take 96 connections at once, further ones wait. After 16 forwards, and in workspaces that an older version started, `forward` goes through SSH as before.

If this Mac is already reachable by SSH under an alias such as `studio`, run these from another Mac. They reuse that connection without publishing the guest's SSH server.

```sh
ssh -t studio '~/.local/bin/bx shell dev'
ssh studio '~/.local/bin/bx list --json'
```

The host Mac must be awake and reachable. Boxcrane does not configure Remote Login, public endpoints, cross-Mac scheduling or backups. No GPU passthrough or x86 translation is configured. Services requiring systemd need a different startup method. Blood runs as PID 1, with tini reaping orphaned workspace processes.

## Stop and recover

```sh
bx stop alternate
bx rm alternate --yes
bx stop dev
bx start dev
```

Stopping ends all processes, whoever owns them, including detached agents. Containers get the time that Docker gives them. Everything else gets SIGTERM, and SIGKILL about half a second later. From the beginning of a stop, new commands are refused with `dev is stopping` and exit code 125. Half a second is short for a database that you run without Docker, so stop it yourself first. Stopping keeps files. It also gives the space of deleted files back to the Mac, once about 1 GiB can be reclaimed. A machine that is never stopped does not shrink. A fork shares those blocks with its source, so stop both to free them. Removing a stopped machine deletes its local disk and SSH identity. Disks are at `~/Library/Application Support/boxcrane/machines/NAME/root.img`. The sibling `boot.log` records startup errors. If Linux crashes or reboots, the workspace stops at once, open sessions end with exit code 255, and `boot.log` keeps the last console output. The next `bx` command says why. Start it again with `bx start`. The disk is writable while running. If the VM is killed, ext4 recovers its journal at the next start. Work of about the last two minutes can be lost, unless the program called fsync. Older files stay whole. Never edit a mounted image on the Mac.

What a program in Linux has synced survives a crash of Linux, of Boxcrane and of macOS. After a power cut it is all there too if Apple's framework runs the VM. With our own VM program the last moments before a power cut can be missing, but older synced files are whole. A stopped workspace survives both. A fork survives a crash of macOS once `bx fork` has returned, and only then does its name appear. After a power cut right after that it can be missing, but the original is whole. If the disk of a workspace is missing, `bx start` says so and does not make a new, empty one.

Databases and other programs that sync after every small change wait for this. With Apple's framework each flush of the disk takes about 4 ms on an M6. Writing 4 KB to the end of a file and calling `fsync` needs two of them, and so does a sqlite commit in WAL mode. With our own VM program, which macOS 27 and later use, a flush is much shorter: a program that saves a small file now and then waits about 5 ms each time, and about 18 ms with Apple's framework. Most other work hardly notices: installing packages with pnpm took 2 % longer with Apple's framework than without these flushes. A VM that `boxcrane vm` throws away, one without `--name`, does not flush its disk at all, so `fsync` there costs almost nothing and saves nothing.

If the Mac's disk runs full, Linux cannot write to its own disk any more. It then becomes read-only at once, and programs report `Read-only file system`. What was written from then on and in about the three minutes before is lost. Older files stay whole. `bx stop` ends with an error that says how much is missing, even if that is only a file of Linux itself, and `bx fork` refuses to make a copy. Free some space on the Mac, then run `bx stop` and `bx start`. `bx start` warns if less than 2 GB are free.

Each workspace keeps its MAC address, so it normally gets the same IP address at the next start. Forks and copies get their own. A name that you use again after `bx rm` gets the old one back. The next start uses that address at once if no other VM has a network and macOS still keeps the address for this workspace. Otherwise it waits for macOS to name one, which takes a few milliseconds when a network is there already. If macOS gives no address, for example because other VMs use all 253, the workspace starts after about 5 seconds and says so. If it had started with its last address and nothing answers there, programs that need the network get an error after those 5 seconds, and the next `exec`, `run`, `shell` or `status` says why. `shell`, `exec` and `forward` work without one, and the network comes up by itself later. `/run/dhcp.log` in the guest shows the attempts.

macOS can make about 250 network interfaces for the VMs of all apps. It never removes one if the VM ended while the interface was still being made. Boxcrane avoids that, but a VM that is killed in its first moment can still leave one behind. So can a VM that starts or stops at the same moment as one of another app, or of an older Boxcrane. If none is left, `bx start` says so. Restart the Mac, or run `sudo killall InternetSharing`, which also cuts off the network of every running VM until you stop and start that VM. `ifconfig -l` lists the interfaces as `vmenet`.

Docker containers get their stop signal and up to 10 seconds, or their own stop timeout. A container that has no handler for the signal would never notice it, so it is ended at once. With Docker's own engine, that is so if it has run for more than 30 seconds, and as soon as the other containers have stopped. Restart policies apply again at the next start.

Use trusted workloads. The guest user has passwordless sudo, Docker access when enabled and outbound networking through NAT, including access to reachable LAN services. SSH and Boxcrane tunnels bind only to loopback. Other services started inside the VM choose their own bind addresses.

## Build Boxcrane in a workspace

From this repository on the Mac, use a fresh machine to work on the Blood CLI. The optional helper installs Clang, LLD and Blood 0.0.23 inside Linux and adds Blood to the guest user's Bash path. It checks the upstream installer against a pinned hash.

```sh
bx start build --cpus 4 --memory 4096
engine/blood-tools.sh build
bx import build .
bx run build -- bash -ec 'blood pkg fetch && blood check && blood test && blood build -o /tmp/boxcrane'
bx exec build -- /tmp/boxcrane --version
```

The signed virtualization host and the macOS-only tests still require the Mac.

## Verify on hardware

```sh
python3 engine/machine_test.py
TEST_NET=1 python3 engine/machine_test.py
```

The tests use temporary machine stores. They check a sandboxed Codex edit and binary patch, process exit codes and argument quoting, tmux, live clone isolation, separate SSH identities, restart, deletion guards and forwarding. The opt-in test pulls a container, runs Compose and reuses the image after a reboot. No model login is needed.

On one M6 Mac running macOS 27.2, five consecutive starts of the same 4-vCPU, 4 GiB workspace took a median **587 ms** through the first successful SSH probe. A live disk fork including guest sync took a median **222 ms** across those runs. The Ubuntu template and 16 KB kernel were already built, Docker was off, and the workspace was idle. Fork time excludes starting the clone. These figures describe this test machine and workload.
