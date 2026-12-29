# Use an EC2 server with `bx --host`

`bx --host NAME` sends its commands over SSH to a program called `bx` on the other machine. On another Mac that is Boxcrane. This example puts a small script with the same commands on an arm64 Linux server, so that agents can work there when your Mac is full or off.

Boxcrane's VM does not run on the server. Each workspace is a Linux user with a home folder of its own.

## Start the server

You need the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), an account with a default VPC, and `bx`.

```sh
examples/remote-ec2/ec2.sh up
```

After about a minute this has started a `t4g.medium` (2 vCPUs, 4 GB) with Ubuntu 24.04, Git, Docker and Node.js, and added it to `bx remote` as `ec2`. Only your current IP address can connect to it. Set `TYPE` or `DISK_GB` for another size, and `AWS_REGION` or `AWS_PROFILE` for another region or account.

**The server costs money until you delete it.** In Frankfurt a `t4g.medium` that runs all month costs about $35 with its disk and its IP address.

## Work on it

Run this in a Git checkout:

```sh
export BX_HOST=ec2
bx start agent-a
bx import agent-a .                 # the committed HEAD, without history
bx run agent-a -- npm test
bx run agent-a -- touch hello.txt   # or let an agent change something
bx diff agent-a | git apply --check
bx rm agent-a --yes
```

Start more workspaces for more agents. `bx start agent-b --docker` lets one use Docker.

To open port 3000 of the server here, use SSH: `ssh -i ~/.ssh/bx-remote-ec2 -L 8080:localhost:3000 ubuntu@ADDRESS`. `bx remote list` shows the address.

## Delete it

```sh
examples/remote-ec2/ec2.sh down
```

This deletes the server and every workspace on it, the firewall rule and the key in AWS. It deletes only what `up` made on this computer, which it looks up in `~/.local/state/bx-remote-ec2`. The key in `~/.ssh/bx-remote-ec2` stays for the next time.

## What differs from a Mac

- The server knows `start`, `list`, `import`, `run`, `exec`, `shell`, `diff`, `stop` and `rm`. It says so if you use another command. `bx forward` fails.
- Workspaces share the CPUs and the memory of the server, so `--cpus` and `--memory` are refused.
- Workspaces cannot read each other's files, and they cannot use `sudo`. They share one Linux kernel and its network ports. For code that you do not trust, use a server of its own.
- **`--docker` gives up that separation.** Whoever can use Docker can become root on the server and read every workspace. To take it away again, run `bx stop NAME` and then `bx start NAME --no-docker`.
- If your connection drops, a command can keep running. `bx stop NAME` ends everything in a workspace.
- Builds that touch many small files wait for the disk that EC2 gives you. [A faster one halved the time](../../benchmarks/remote-ec2/README.md#the-disk-is-the-limit-for-builds), for about $114 more per month.
- `bx exec NAME -- true` took 61 ms over a connection with 17 ms round trips (median of 40), and 2.86 ms in a workspace on an M6.
