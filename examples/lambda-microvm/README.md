# Run agent workspaces on AWS Lambda MicroVMs

`mvm.py` does the import, run and diff of `bx` on [AWS Lambda MicroVMs](https://docs.aws.amazon.com/lambda/latest/dg/lambda-microvms-guide.html). Each workspace is a VM of its own that you pay for by the second. Use it when your Mac is full, or for `linux/amd64`, which Boxcrane does not run on a Mac.

This is an example and not part of `bx`. The VMs are AWS's, not Boxcrane's.

## Set it up

You need [uv](https://docs.astral.sh/uv/) and an AWS profile that may create a role, a bucket and MicroVMs.

```sh
uv venv /tmp/mvm && uv pip install --python /tmp/mvm/bin/python boto3
alias mvm="/tmp/mvm/bin/python $PWD/examples/lambda-microvm/mvm.py"
mvm setup
```

`setup` takes about 3 minutes. It builds an image with Ubuntu 24.04, Git, Docker and Node.js. `AWS_PROFILE` chooses the account and `MVM_REGION` the region, which is `eu-central-1` if you do not set it.

## Work in a MicroVM

Run this in a Git checkout:

```sh
mvm up task
mvm import task .                   # the committed HEAD, without history
mvm run task -- npm test
mvm run task -- touch hello.txt     # or let an agent change something
mvm diff task | git apply --check
mvm rm task
```

`mvm suspend task` keeps the files and the running programs and stops the charge for CPU and memory. The next command wakes the MicroVM.

For an Intel VM, run `mvm setup x86_64` once and then `mvm up task x86_64`. `docker build` in it makes `linux/amd64` images.

## Remove everything

```sh
mvm teardown
```

This deletes the MicroVMs, the images, the bucket, the role and the logs that `mvm.py` made on this computer in this account and region, and nothing else. It looks them up in `~/.local/state/boxcrane-microvm-example`.

It waits until AWS has deleted the images, which can take some minutes. If it stops before that, run it again.

## Worth knowing

- **A MicroVM ends after one hour, with everything in it.** Take the patch out before that. `seconds` in `VM.start` changes it, up to 8 hours.
- `sudo` does not work, because Lambda forbids it. Use `mvm root task -- sh -c 'apt-get update && apt-get install -y PACKAGE'`.
- A MicroVM with 1 vCPU and 2 GB costs about $0.16 per hour in Frankfurt while it runs. It can use up to four times that size, for which you pay extra.

[Measurements and limits](../../benchmarks/lambda-microvm/README.md)
