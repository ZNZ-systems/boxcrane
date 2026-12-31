"""Containers with the GPU of the Mac (`docker run --gpus all`), with the real `docker` command.

    DOCKER=/path/to/docker python3 engine/containers_gpu_test.py [-k NAME]

As containers_test.py, but in a workspace that was started with --gpu. Needs macOS 27, engine/gpu/build.sh, Docker Hub and
ghcr.io: the image of llama.cpp is 916 MB. With TEST_HOME the images stay for the next run. BUILDX is the folder with
docker-compose, if it is not where the `docker` command looks for it. BOXCRANE_GPU_DRIVER names another Vulkan driver for the Mac."""
import concurrent.futures
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
import unittest

import containers_compose_test as compose
import containers_test as base
import gpu_test

ALPINE, UBUNTU = base.ALPINE, base.UBUNTU
LLAMA = "ghcr.io/ggml-org/llama.cpp:full-vulkan"
APT = "apt-get -qq update && apt-get install -y -qq --no-install-recommends vulkan-tools"
# What people run, and how each gets `vulkaninfo`, which none of them has.
IMAGES = {"ubuntu:22.04": APT, UBUNTU: APT, "debian:12": APT, ALPINE: "apk add -q vulkan-tools vulkan-loader", LLAMA: APT}
USERS = ("0:0", "1000:1000")
ALL = ("--gpus", "all")
THE_GPU = r"deviceName += Virtio-GPU Venus \(Apple M\d.*\)\n"
LOST = "boxcrane: exit code 135, probably SIGBUS."


def with_tools(image):
    return "with-vulkaninfo:" + re.sub(r"\W+", "-", image)


def reserved(device):
    """How a Compose file asks for a device."""
    return "deploy: {resources: {reservations: {devices: [" + device + "]}}}"


@unittest.skipUnless(gpu_test.smoke.MACOS >= 27 and not base.APPLE, "only Boxcrane's own VM has a GPU")
@unittest.skipUnless((gpu_test.PACK / "ramdisk-gpu").exists(), "run engine/gpu/build.sh")
class Gpu(compose.Compose):
    wish = "--gpu"

    @classmethod
    def setUpClass(cls):
        # Not that of Compose, which gets the images of its projects.
        base.Containers.setUpClass.__func__(cls)
        cls.link_plugins()
        with concurrent.futures.ThreadPoolExecutor(len(IMAGES)) as pool:
            list(pool.map(cls.get_image, IMAGES))
        # The program of gpu_test.py, for both C libraries. It loads our driver itself, so an image needs nothing for it.
        with tempfile.TemporaryDirectory() as folder:
            cls.guest("cat > /srv/t-musl; chmod 755 /srv/t-musl", data=gpu_test.for_alpine(Path(folder)))
        files = subprocess.run(["/usr/bin/tar", "c", "-C", gpu_test.HERE / "gpu", "guest_test.c", "guest_test.h", "-C", gpu_test.headers(), "vulkan", "vk_video"], capture_output=True, check=True, env={**os.environ, "COPYFILE_DISABLE": "1"}).stdout
        cls.guest("mkdir -p /srv/gpu-test && cd /srv/gpu-test && tar x 2>/dev/null; cc -O2 -I. -o /srv/t guest_test.c -ldl && chmod 755 /srv/t", data=files)

    @classmethod
    def get_image(cls, image):
        if not cls.docker("images", "-q", image).strip():
            cls.docker("pull", "-q", image, timeout=280)
        if not cls.docker("images", "-q", with_tools(image)).strip():
            c = cls.docker("run", "-d", "--entrypoint", "sh", image, "-c", IMAGES[image]).strip()
            try:
                code = cls.docker("wait", c, timeout=200).strip()
                assert code == "0", (image, cls.docker("logs", c)[-2000:])
                cls.docker("commit", c, with_tools(image))
            finally:
                cls.docker("rm", "-f", c)

    @classmethod
    def machine(cls, verb, *args, **kw):
        if verb == "start" and (driver := os.environ.get("BOXCRANE_GPU_DRIVER")):
            cls.env["BOXCRANE_GPU_DRIVER"] = driver
        return super().machine(verb, *args, *([cls.wish] if verb == "start" else []), **kw)

    @staticmethod
    def program(image=UBUNTU):
        return ("-v", f"/srv/{'t-musl' if image == ALPINE else 't'}:/t:ro")

    def workers(self):
        """The processes on the Mac for the GPU of the workspace, oldest first."""
        disk = Path(self.socket).with_name("root.img")
        return gpu_test.workers(int(subprocess.run(["/usr/sbin/lsof", "-t", "--", disk], capture_output=True, text=True).stdout.split()[0]))

    def state(self, name):
        return json.loads(self.docker("inspect", name))[0]["State"]

    @classmethod
    def start_again(cls):
        cls.wish = "--gpu"
        cls.machine("stop", check=False)
        cls.start()

    def refused(self, *args, why):
        """Before anything has begun, and nothing of it stays."""
        before = self.docker("ps", "-aq")
        p = self.run_docker(*args)
        self.assertEqual((p.returncode, p.stdout), (125, b""), (args, p.stderr))
        for word in [why] if isinstance(why, str) else why:
            self.assertIn(word, p.stderr.decode(), args)
        self.assertEqual(self.docker("ps", "-aq"), before)

    def is_the_gpu(self, said, about):
        self.assertRegex(said, THE_GPU, about)
        self.assertRegex(said, r"driverName += venus\n", about)
        self.assertNotIn("GPU1:", said, about)

    # ---- What works

    def test_vulkaninfo(self):
        """In each image, for root and for another user, as the program of a container and as a command in one."""
        def look(way):
            image, user = way
            tools = with_tools(image)
            self.is_the_gpu(self.docker("run", "--rm", *ALL, "--user", user, "--entrypoint", "vulkaninfo", tools, "--summary"), (*way, "run"))
            c = self.container(*ALL, "--user", user, "--entrypoint", "sleep", image=tools, command=("999",))
            self.is_the_gpu(self.docker("exec", c, "vulkaninfo", "--summary"), (*way, "exec"))
            other = USERS[user == USERS[0]]
            self.is_the_gpu(self.docker("exec", "--user", other, c, "vulkaninfo", "--summary"), (*way, "exec", other))
            return way
        ways = [(image, user) for image in IMAGES for user in USERS]
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            self.assertEqual(list(pool.map(look, ways)), ways)

    def test_images_as_they_are(self):
        """Nothing is added to them. The program loads the driver itself, computes, and checks each result."""
        def look(way):
            image, user = way
            said = self.docker("run", "--rm", *ALL, "--user", user, *self.program(image), "--entrypoint", "sh", image, "-c", "/t info && /t rounds 2000 && id -u && ls -ln /dev/dri")
            self.is_the_gpu(said, way)
            self.assertRegex(said, r"\n2000 rounds of 1024 values, 0 wrong.*\n" + user.split(":")[0] + r"\ntotal 0\ncrw-rw-rw- +1 0 +0 +226, +128 .* renderD128\n$", way)
            c = self.container(*ALL, *self.program(image), "--entrypoint", "sleep", image=image, command=("999",))
            self.assertIn(" 0 wrong", self.docker("exec", "--user", user, c, "/t", "rounds", "2000"), way)
            return way
        ways = [(image, user) for image in IMAGES for user in USERS]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(look, ways)), ways)

    def test_compose(self):
        """All images and both users as services of one project, by the two ways in which a file can ask for a GPU."""
        gpus = {"0:0": reserved("{count: 1, capabilities: [gpu]}"), "1000:1000": "gpus: all"}
        names = {(image, user): f"{with_tools(image).partition(':')[2]}-{user.partition(':')[0]}" for image in IMAGES for user in USERS}
        d = self.project("services:\n" + "".join(f"  {name}: {{image: '{with_tools(image)}', user: '{user}', entrypoint: [sh, -c, 'vulkaninfo --summary && echo fine && sleep 999'], stop_signal: KILL, {gpus[user]}}}\n" for (image, user), name in names.items()))
        for mac in self.both_ways():
            self.compose(d, "up", "-d", mac=mac)
            for name in names.values():
                said = self.wait_for(lambda: (out := self.compose(d, "logs", "--no-log-prefix", name, mac=mac)) and "fine" in out and out)
                self.is_the_gpu(said, (name, mac))
            with concurrent.futures.ThreadPoolExecutor(5) as pool:
                for name, said in zip(names.values(), pool.map(lambda name: self.compose(d, "exec", "-T", name, "vulkaninfo", "--summary", mac=mac), names.values())):
                    self.is_the_gpu(said, (name, mac, "exec"))
            self.compose(d, "down", "-t", "0", mac=mac)

    # ---- Who gets it, and what that is

    def test_requests(self):
        """What can be asked for, as Docker's client sends it, and what comes of that."""
        look = ("sh", "-c", "ls /dev/dri /dev/boxcrane-gpu | tr '\\n' ' '; (: <>/dev/dri/renderD128) && echo open")
        for wish in ("all", "1", "-1", "device=0", "count=1", '"capabilities=compute,utility"', "all,capabilities=graphics", "capabilities=gpu"):
            with self.subTest(wish=wish):
                self.assertEqual(self.docker("run", "--rm", "--gpus", wish, ALPINE, *look), "/dev/boxcrane-gpu: glibc.json glibc.so musl.json musl.so  /dev/dri: renderD128 open\n")
        one = "there is one GPU here"
        for wish, why in (("0", "device=0"), ("2", one), ("device=1", one), ('"device=0,1"', one), ("driver=nvidia", ("this is a Vulkan GPU", "CUDA does not run here")), ("all,driver=nvidia", "CUDA does not run here"),
                          ("driver=amd", 'no driver "amd"'), ("capabilities=video", 'no capability "video"'), ("all,options=a=b", "no Options")):
            with self.subTest(wish=wish):
                self.refused("run", "--rm", "--gpus", wish, ALPINE, "echo", "ran", why=why)
        each = {"Count": 1, "Capabilities": [["gpu"]]}
        code, said = self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"DeviceRequests": [each, each]}})
        self.assertEqual((code, one in said["message"]), (400, True), said)

    def test_requests_of_compose(self):
        for mac in self.both_ways():
            for wish, answer in (("{capabilities: [gpu]}", "renderD128"), ("{count: all, capabilities: [gpu]}", "renderD128"), ("{device_ids: ['0'], capabilities: [gpu, utility]}", "renderD128"),
                                 ("{count: 2, capabilities: [gpu]}", "there is one GPU here"), ("{device_ids: ['1'], capabilities: [gpu]}", "there is one GPU here"),
                                 ("{driver: nvidia, count: 1, capabilities: [gpu]}", "CUDA does not run here"), ("{capabilities: [tpu]}", 'no capability "tpu"')):
                with self.subTest(wish=wish, mac=mac):
                    d = self.project(f"services: {{a: {{image: '{ALPINE}', command: [ls, /dev/dri], {reserved(wish)}}}}}\n")
                    self.assertIn(answer, self.compose(d, "up", "--no-color", mac=mac, code=0 if answer == "renderD128" else 1))

    def test_variables(self):
        """The same as in the workspace, unless the image or the user says something else. And none of it without --gpus."""
        look = ("sh", "-c", "env | grep -E '^V[KN]_' | sort")
        ours = self.machine("exec", "--", *look)
        self.assertEqual(len(ours.splitlines()), 3)
        self.assertEqual(self.docker("run", "--rm", *ALL, ALPINE, *look), ours)
        c = self.container(*ALL, "-e", "VK_DRIVER_FILES=/mine")
        self.assertEqual(self.docker("exec", c, *look), re.sub("(VK_DRIVER_FILES)=.*", r"\1=/mine", ours))
        self.assertIn("VK_DRIVER_FILES=/other\n", self.docker("exec", "-e", "VK_DRIVER_FILES=/other", c, *look))
        # An image that was made of such a container has what the user has set, and nothing of ours.
        self.docker("commit", "-c", "ENV VK_ICD_FILENAMES=/image", c, "gpu-variables")
        self.addCleanup(self.run_docker, "rmi", "-f", "gpu-variables")
        self.assertEqual(self.docker("run", "--rm", "gpu-variables", *look), "VK_DRIVER_FILES=/mine\nVK_ICD_FILENAMES=/image\n")
        self.assertEqual(self.docker("run", "--rm", *ALL, "gpu-variables", *look), "VK_DRIVER_FILES=/mine\nVK_ICD_FILENAMES=/image\nVN_PERF=no_async_mem_alloc\n")
        look = ("sh", "-c", "ls -d /dev/dri /dev/boxcrane-gpu 2>/dev/null; env | grep -c V[KN]_; true")
        self.assertEqual((self.docker("run", "--rm", ALPINE, *look), self.docker("run", "--rm", "gpu-variables", *look)), ("0\n", "2\n"))

    def test_no_sandbox_is_mixed_up(self):
        """Sandboxes that wait for the next container have no GPU, and one with it never waits for another container."""
        look = "ls /dev/dri 2>/dev/null; mknod /tmp/x c 226 128; (: <>/tmp/x) 2>/dev/null && echo open; true"
        for _ in range(20):
            self.assertEqual(self.docker("run", "--rm", *ALL, ALPINE, "sh", "-c", look), "renderD128\nopen\n")
            self.assertEqual(self.docker("run", "--rm", ALPINE, "sh", "-c", look), "")

    # ---- What it may not

    def test_escape(self):
        """Without --gpus nobody can open the GPU here either, although there is one. With it only that, and nothing else more."""
        self.no_way_out()
        self.no_way_out(*ALL, gpu="OK")

    def test_card(self):
        """The part of the GPU that is not for containers is there in the workspace, and closed to them."""
        self.assertIn("card0", self.guest("ls /dev/dri"))
        c = self.container(*ALL, image=UBUNTU)
        look = "mkdir -p /d; mknod /d/card$1 c 226 0; mknod /d/other$1 c 226 129; for f in card other; do (: <>/d/$f$1) 2>&1 | sed 's/.*: //'; done"
        for said in (self.docker("run", "--rm", *ALL, UBUNTU, "bash", "-c", look), self.docker("exec", c, "bash", "-c", look)):
            self.assertEqual(said, "Operation not permitted\n" * 2)
        # With --privileged all devices are open, as with Docker. The documentation says so.
        self.assertIn(" 0 wrong", self.docker("run", "--rm", "--privileged", "-v", "/dev/boxcrane-gpu:/dev/boxcrane-gpu:ro", *self.program(), UBUNTU, "sh", "-c", "mkdir -p /dev/dri; mknod /dev/dri/renderD128 c 226 128; /t rounds 100"))

    def test_nobody_changes_the_drivers(self):
        """All containers and the workspace use the same files."""
        look = "cd /dev/boxcrane-gpu; sha256sum *; stat -c '%n %a %Y %Z' *"
        before = self.guest(look)
        attack = """m=/dev/boxcrane-gpu; grep -o "$m overlay [a-z,]*" /proc/mounts; ls $m | tr '\\n' ' '
attack() { for f in glibc.so glibc.json; do (echo x >> $1/$f) && echo CHANGED; chmod 777 $1/$f && echo CHANGED; done; touch $1/new && echo CHANGED; }
for how in remount,rw remount,bind,rw remount,bind,rw,dev,suid; do mount -o $how $m; attack $m; done
mkdir -p /mnt/o; mount --bind $m /mnt/o || exit 0; echo again; mount -o remount,bind,rw /mnt/o; attack /mnt/o; true"""
        for options in ((), ("--cap-add", "SYS_ADMIN"), ("--cap-add", "ALL"), ("--privileged",)):
            with self.subTest(options=options):
                said = self.docker("run", "--rm", *ALL, *options, UBUNTU, "bash", "-c", f"exec 2>/dev/null; {attack}")
                self.assertEqual(said, "/dev/boxcrane-gpu overlay ro,nosuid,nodev,relatime,lowerdir\nglibc.json glibc.so musl.json musl.so " + ("again\n" if options else ""))
        self.assertEqual(self.guest(look), before)

    # ---- When it is lost

    def test_worker_dies(self):
        """The container that loses the GPU ends, and its user hears why. What it has printed stays as it was."""
        data = bytes(range(256)) * 40
        self.guest("cat > /srv/data", data=data)
        first = subprocess.Popen([base.DOCKER, "run", *ALL, "--name", "loses", "-v", "/srv/data:/data:ro", *self.program(), UBUNTU, "sh", "-c", "cat /data; exec /t work >/dev/null"],
                                 env=self.cli, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.run_docker, "rm", "-f", "loses")
        self.addCleanup(first.kill)
        worker = self.wait_for(lambda: len(all := self.workers()) == 1 and all[0])
        second = self.container(*ALL, *self.program(), image=UBUNTU, command=("/t", "work"))
        self.wait_for(lambda: len(self.workers()) == 2)
        self.wait_for(lambda: self.docker("logs", second).count("\n") > 5)
        os.kill(worker, signal.SIGKILL)
        out, errors = first.communicate(timeout=10)
        self.assertEqual((first.returncode, out), (135, data))
        self.assertTrue(errors.decode().startswith(LOST) and errors.count(b"\n") == 1, errors)
        state = self.state("loses")
        self.assertEqual((state["ExitCode"], state["Status"]), (135, "exited"))
        self.assertTrue(state["Error"].startswith(LOST), state)
        p = self.run_docker("logs", "loses")
        self.assertEqual((p.stdout, p.stderr), (data, errors))
        # The other one goes on, and so does everything else.
        seen = self.docker("logs", second).count("\n")
        self.wait_for(lambda: self.docker("logs", second).count("\n") > seen + 20)
        self.assertEqual(set(re.findall(r", (\d+) wrong", self.docker("logs", second))), {"0"})
        self.assertIn(" 0 wrong", self.docker("run", "--rm", *ALL, *self.program(), UBUNTU, "/t", "rounds", "100"))
        self.assertIn("t has lost the GPU", Path(self.socket).with_name("boot.log").read_text(errors="replace"))
        # The next run of the same container begins without that.
        self.docker("start", "loses")
        self.assertEqual(self.state("loses")["Error"], "")

    def test_worker_of_a_command_dies(self):
        """The command ends, with the same words, and its container goes on. In a terminal, too."""
        c = self.container(*ALL, *self.program(), image=UBUNTU)
        for terminal in (False, True):
            p = subprocess.Popen([base.DOCKER, "exec", *(["-t"] if terminal else []), c, "/t", "work"], env=self.cli, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(p.kill)
            self.wait_for(lambda: len(self.workers()) == 1)
            time.sleep(1)
            os.kill(self.workers()[0], signal.SIGKILL)
            out, errors = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 135)
            self.assertIn(b", 0 wrong", out)
            self.assertEqual([LOST in x.decode() for x in (out, errors)], [terminal, not terminal])
            self.wait_for(lambda: not self.workers())
        self.assertIn(" 0 wrong", self.docker("exec", c, "/t", "rounds", "100"))

    def test_sigbus_of_others(self):
        """Without --gpus it has other reasons, and nobody says anything about a GPU."""
        bus = ("sh", "-c", "printf 'a\\0b'; kill -BUS $$")
        # With --init, because Linux protects the first process from signals of its own container.
        ran = self.run_docker("run", "--init", "--name", "bus", UBUNTU, *bus)
        self.addCleanup(self.run_docker, "rm", "-f", "bus")
        for p in (ran, self.run_docker("exec", self.container(image=UBUNTU), *bus)):
            self.assertEqual((p.returncode, p.stdout, p.stderr), (135, b"a\0b", b""))
        self.assertEqual(self.state("bus")["Error"], "")

    # ---- Over time

    def test_the_engine_starts_again(self):
        """A container with the GPU does not notice, and the next engine still knows that it has it."""
        c = self.container(*ALL, *self.program(), image=UBUNTU, command=("/t", "work"))
        self.wait_for(lambda: ", 0 wrong" in self.docker("logs", c))
        self.end("docker")
        self.assertIn(" 0 wrong", self.docker("exec", c, "/t", "rounds", "100"))
        os.kill(self.workers()[0], signal.SIGKILL)
        self.assertEqual(self.docker("wait", c), "135\n")
        self.assertTrue(self.state(c)["Error"].startswith(LOST))
        self.assertEqual(self.docker("run", "--rm", ALPINE, "sh", "-c", "mknod /x c 226 128; (: <>/x) 2>/dev/null || echo closed"), "closed\n")

    def test_workspace_without_gpu(self):
        """Then nobody gets one, also not a container that was made when there was one. Whoever does what the error says has it back."""
        for name in ("always", "made"):
            self.addCleanup(self.run_docker, "rm", "-f", name)
        self.docker("run", "-d", "--name", "always", "--restart", "always", *ALL, *self.program(), UBUNTU, "/t", "work")
        self.docker("create", "--name", "made", *ALL, *self.program(), UBUNTU, "/t", "rounds", "100")
        why = "BOXCRANE_DOCKER=native bx start NAME --gpu"
        self.addCleanup(self.start_again)
        self.machine("stop")
        type(self).wish = "--no-gpu"
        self.start()
        for wish in ("all", "2", "device=0", "driver=nvidia"):
            self.refused("run", "--rm", "--gpus", wish, ALPINE, "echo", "ran", why=why)
        self.assertIn(why, self.run_docker("start", "made").stderr.decode())
        state = self.wait_for(lambda: (s := self.state("always"))["Error"] and s)
        self.assertIn(why, state["Error"])
        self.assertFalse(state["Running"])
        self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "fine"), "fine\n")
        # Word for word, in a shell that has chosen no engine. For this disk that would be Docker's own, which does not have
        # these containers.
        theirs = self.guest("mkdir -p /var/lib/docker/volumes && mktemp -d /var/lib/docker/volumes/theirs.XXXXXX").strip()
        self.addCleanup(self.guest, f"rmdir {theirs}", check=False)
        self.machine("stop")
        env = {k: v for k, v in self.env.items() if k != "BOXCRANE_DOCKER"}
        subprocess.run(["/bin/sh", "-c", f"bx() {{ '{base.BOX}' machine \"$@\"; }}; {why.replace('NAME', base.NAME)}"], env=env, check=True, capture_output=True, timeout=60)
        self.guest(f"rmdir {theirs}")
        self.assertIn(" 0 wrong", self.docker("start", "-a", "made"))
        # This one has started with the workspace.
        self.assertTrue(self.state("always")["Running"])
        self.wait_for(lambda: ", 0 wrong" in self.docker("logs", "--tail", "3", "always"))


# The tests of the containers themselves, and of Compose, have run already.
for name in dir(compose.Compose):
    if name.startswith("test_") and name not in vars(Gpu):
        setattr(Gpu, name, None)

if __name__ == "__main__":
    if not base.DOCKER:
        raise SystemExit("needs a docker command, see DOCKER")
    # As in containers_test.py: whoever ends this must not leave the workspace running.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("ended by SIGTERM")))
    unittest.main(verbosity=2)
