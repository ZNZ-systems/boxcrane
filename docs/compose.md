# Run Docker Compose files with boxcrane

`boxcrane up` starts the project in the current folder or the nearest folder above it. The same project appears under Services in the app.

```sh
boxcrane up                 # everything, dependencies first
boxcrane up api             # one service and what it depends on
boxcrane up --build         # build images again first
boxcrane down               # stop and remove containers and networks
boxcrane down --volumes     # delete the volumes and their data too
```

Add `--json` for structured output.

Docker Compose itself runs the project, inside an Ubuntu workspace that boxcrane makes for it. So a Compose file means what it means everywhere, with `restart`, `secrets`, `configs`, `extends`, `include`, replicas and an override file. Running `up` again starts what stopped, recreates what changed in the file, and leaves the rest alone.

You can also use Docker Compose in a workspace of your own, on files that are in there:

```sh
bx start dev --docker
bx run dev -- docker compose up -d
```

`docker compose up` on the Mac, through the `boxcrane` context, refuses to mount folders of your Mac that the workspace does not have. Use `boxcrane up` for such projects.

## One workspace for each project

The project `shop` runs in the workspace `compose-shop`. All its services share that VM.

- `boxcrane down` stops the workspace once no container is left. Images and volumes stay on its disk, so the next `up` is quick and finds its data.
- `bx rm compose-shop --yes` deletes everything, **including the volumes**.
- It has 4 CPUs and up to 8 GiB of memory. To change that, run `boxcrane down`, then `bx start compose-shop --cpus 8 --memory 16384 --docker`. The settings stay.
- `boxcrane logs`, `wait`, `diagnose` and `status` know the containers by their Docker names, such as `shop-web-1`. For anything else there is Docker: `bx exec compose-shop -- docker exec shop-web-1 env`.

## Files are copies

A workspace cannot see folders of the Mac. So `up` copies what the Compose file refers to, to the same paths in Linux: the files themselves, build contexts, mounted folders, env files, secrets and configs. After the first time it sends only what has changed.

- **After you edit a file on the Mac, run `boxcrane up` again.** A container that has the file mounted sees the change without a restart. For an image, add `--build`.
- What a container writes into a mounted folder stays in the workspace. The next `up` leaves it alone, unless the same file has changed on the Mac too. Then the version of the Mac wins.
- What you delete on the Mac is deleted in the workspace as well. Files that containers made are not.
- Build contexts come without what `.dockerignore` names plainly, such as `node_modules`.
- An absolute path outside your home folder, the project and `/Volumes`, such as `/var/run/docker.sock` or `/etc`, is that of Linux.
- `up` refuses to copy your whole home folder.

Of the Mac's environment, only variables whose names occur in these files go to the workspace.

## Ports

Every port that a service publishes opens on `127.0.0.1` of the Mac. Other computers cannot reach it, even if the file says `0.0.0.0`.

- macOS reserves ports below 1024. Publish `8080:80` and not `80:80`. `up` says so and carries on.
- UDP ports open as well.
- If a port is in use on the Mac, the service that publishes it does not start, and `up` fails with the name of the port.
- With `network_mode: host` nothing is published. Use `bx forward compose-shop 3000:3000`.
- The ports close when the workspace stops. After `bx start compose-shop`, run `boxcrane up` to start the services again. Those with `restart: always` or `unless-stopped` start by themselves, and their ports open with them.
- A project whose images and volumes are from Boxcrane 0.9 or older stays on Docker's own engine, and `up` says so. There, UDP ports are open in the workspace only, and if a port is in use on the Mac, the services run and `up` fails with the name of the port. `boxcrane up` opens the ports again after each start. [How to move it](https://github.com/ZNZ-systems/boxcrane/blob/main/engine/README.md#who-runs-the-containers).

A container reaches the Mac as `host.docker.internal`. The program there has to listen on `0.0.0.0`, not only on `127.0.0.1`. Services that come from an `include` do not get that name.

## Worth knowing

- Images have to run on arm64. boxcrane does not translate x86 programs.
- A service that others wait for with `service_completed_successfully`, such as a migration, runs again on every `up`.
- boxcrane does not take over a workspace that it did not make for the project. If there is one with that name, `up` stops and tells you.
- `COMPOSE_FILE` is not used. boxcrane takes `compose.yaml`, `compose.yml`, `docker-compose.yml` or `docker-compose.yaml`, and one override file next to it.
