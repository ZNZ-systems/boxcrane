# Run Docker Compose files with boxcrane

Use Docker Engine + Compose directly inside an Ubuntu workspace (`bx start dev --docker && bx run dev -- docker compose up -d`), or drive Compose projects with `boxcrane up`:

`boxcrane up` starts the project in the current folder or the nearest folder above it. The same project appears under Services in the app.

```sh
boxcrane up                 # everything, dependencies first
boxcrane up api             # one service and what it depends on
boxcrane up --build         # build images again first
boxcrane down               # stop and remove containers and networks
boxcrane down --volumes     # delete the volumes and their data too
```

Add `--json` for structured output.

## What works

- **Names.** A service reaches another by its service name. `host.docker.internal` is the Mac.
- **Order.** `depends_on`, with `service_healthy` and `service_completed_successfully`.
- **Variables.** `${TAG:-latest}`, `${KEY:?message}` and the rest, from the environment and `.env`.
- **YAML.** Anchors, aliases and `<<` merges.
- **Services.** `image`, `build` with `dockerfile`, `target` and `args`, `command`, `entrypoint`, `environment`, `env_file`, `ports` with ranges, `volumes`, `tmpfs`, `networks`, `extra_hosts`, `dns`, `healthcheck`, `profiles`, `labels`, `user`, `working_dir`, `platform`, `init`, `read_only`, `cap_add`, `cap_drop`, `shm_size`, `cpus`, `mem_limit` and `deploy.resources.limits`.

Running `up` again starts what stopped, recreates what changed in the file, and leaves the rest alone.

## What does not

`restart`, `privileged`, `devices`, `secrets`, `configs`, `extends`, `include`, override files and replicas. If a file uses one of these, `up` says so and carries on.

`up` refuses a service with `network_mode: none`, because every workspace has a network.

## Worth knowing

- boxcrane only replaces or removes containers it made for this project. If another container has the name of a service, `up` stops and tells you, and `down` leaves it alone.
- A service that others wait for with `service_completed_successfully`, such as a migration, runs again on every `up`.
- Each container is a VM, so `cpus` is rounded up to a whole number.
- Services find each other through a hosts file that boxcrane keeps up to date and mounts read only at `/etc/hosts`. If a container gets a new address while boxcrane is not running, `boxcrane up` updates the others.
- Volumes are disks with a `lost+found` folder in them, which PostgreSQL before 18 refuses to use. For those images the data goes into a `pgdata` subfolder, unless you set `PGDATA` yourself.
