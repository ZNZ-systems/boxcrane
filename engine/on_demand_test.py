"""Docker on demand, from the Mac: `bx init` registers a context, launchd holds the socket, the first `docker` command
starts the workspace, and nothing is left once it is idle.

    DOCKER=/path/to/docker python3 engine/on_demand_test.py

Needs Docker Hub. HOME, DOCKER_CONFIG and the launchd label are the test's own. BUILDX names a folder with
docker-buildx and docker-compose; without it builds and Compose are skipped."""
import concurrent.futures
import fcntl
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

OUT = Path(__file__).resolve().parent / "out"
DOCKER = os.environ.get("DOCKER") or shutil.which("docker")
PLUGINS = os.environ.get("BUILDX")
ALPINE, IDLE = "alpine:3.21", 3
AT_ONCE = 6 if os.environ.get("BOXCRANE_VM") == "vz" else 12


@unittest.skipUnless(DOCKER, "needs a docker command")
class OnDemand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Short, for the path of a socket.
        cls.home = Path(tempfile.mkdtemp(prefix="bxod", dir="/tmp")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.home, True)
        cls.runtime = cls.home / "rt"
        cls.runtime.mkdir()
        for f in ("boxcrane", "boxcrane-vm", "libboxcrane.dylib", "ramdisk", "ubuntu-start", "kernel", "ubuntu.img", "alpine.img"):
            subprocess.run(["cp", "-c", OUT / f, cls.runtime / f], check=True)
        cls.config = cls.home / "cfg"
        cls.config.mkdir()
        if PLUGINS:
            (cls.config / "cli-plugins").symlink_to(PLUGINS)
        cls.label = f"dev.boxcrane.docker.test-{os.getpid()}"
        cls.env = {"HOME": str(cls.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "DOCKER_CONFIG": str(cls.config), "BOXCRANE_LAUNCHD_LABEL": cls.label}
        if "BOXCRANE_VM" in os.environ:
            cls.env["BOXCRANE_VM"] = os.environ["BOXCRANE_VM"]
        cls.socket = str(cls.home / ".boxcrane/docker.sock")
        cls.addClassCleanup(cls.clean)
        cls.said = cls.bx("init", "--no-ssh", "--no-skills")
        cls.bx("docker", "setup", "--use", "--idle", f"{IDLE}s")
        # What `bx rm` leaves of a sandbox with this name.
        cls.machine_dir = cls.home / "Library/Application Support/boxcrane/machines/docker"
        cls.machine_dir.mkdir(parents=True, exist_ok=True)
        (cls.machine_dir / "sandbox.json").write_text("{}")
        cls.docker("pull", "-q", ALPINE, timeout=180)
        assert not (cls.machine_dir / "sandbox.json").exists()

    @classmethod
    def clean(cls):
        cls.bx("docker", "remove", check=False)
        cls.bx("stop", "docker", check=False)

    @classmethod
    def bx(cls, *args, check=True):
        p = subprocess.run([cls.runtime / "boxcrane", "machine", *args], env=cls.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if check and p.returncode:
            raise AssertionError(f"bx {args}: {p.returncode} {p.stdout} {p.stderr}")
        return p.stdout

    @classmethod
    def run_docker(cls, *args, data=b"", timeout=60, cwd=None):
        return subprocess.run([DOCKER, *args], env=cls.env, input=data, capture_output=True, timeout=timeout, cwd=cwd)

    @classmethod
    def docker(cls, *args, **kw):
        p = cls.run_docker(*args, **kw)
        if p.returncode:
            raise AssertionError(f"docker {args}: {p.returncode} {p.stdout[-500:]} {p.stderr[-800:]}")
        return p.stdout.decode()

    def processes(self):
        rows = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines()
        return {int(pid): cmd for pid, cmd in (r.strip().split(None, 1) for r in rows) if cmd.startswith(f"{self.runtime}/")}

    def asleep(self, limit=IDLE + 20):
        end = time.time() + limit
        while self.processes():
            self.assertLess(time.time(), end, f"still running: {self.processes()}")
            time.sleep(0.1)

    def stays_awake(self):
        time.sleep(2 * IDLE + 1)
        self.assertTrue(any("--wake" in c for c in self.processes().values()), "the workspace stopped")

    def connect(self):
        c = http.client.HTTPConnection("docker", timeout=30)
        c.sock = socket.socket(socket.AF_UNIX)
        c.sock.settimeout(30)
        c.sock.connect(self.socket)
        return c

    def test_1_setup_leaves_nothing_running(self):
        self.assertIn("context boxcrane", self.said)
        self.assertEqual(self.docker("context", "show").strip(), "boxcrane")
        self.assertEqual(os.stat(self.socket).st_mode & 0o777, 0o600)
        self.asleep()
        self.assertIn("stopped", self.bx("docker", "status"))

    def test_2_wakes_and_sleeps(self):
        self.asleep()
        self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "hi"), "hi\n")
        self.assertEqual(len(self.processes()), 1)
        self.assertIn("running", self.bx("docker", "status"))
        self.asleep()
        self.assertEqual((self.home / "Library/Application Support/boxcrane/machines/docker/stopped").read_text(), "clean")

    def test_3_many_first_calls(self):
        self.asleep()
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            out = list(pool.map(lambda i: self.docker("run", "--rm", ALPINE, "echo", str(i)), range(AT_ONCE)))
        self.assertEqual(out, [f"{i}\n" for i in range(AT_ONCE)])
        self.assertEqual(len(self.processes()), 1)

    def test_35_more_first_calls_than_places(self):
        self.asleep()
        with concurrent.futures.ThreadPoolExecutor(20) as pool:
            out = list(pool.map(lambda i: self.run_docker("run", "--rm", ALPINE, "sleep", "0.2"), range(20)))
        for p in out:
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_4_containers_and_commands_keep_it_awake(self):
        c = self.docker("run", "-d", ALPINE, "sleep", "600").strip()
        self.stays_awake()
        self.assertEqual(self.docker("exec", c, "echo", "in"), "in\n")
        self.docker("exec", "-d", c, "true")
        self.docker("rm", "-f", c)
        for who in ([], ["sudo", "-n"]):
            self.docker("ps")
            inside = subprocess.Popen([self.runtime / "boxcrane", "machine", "exec", "docker", "--", *who, "sleep", str(2 * IDLE)], env=self.env, stdin=subprocess.DEVNULL)
            self.assertEqual(inside.wait(60), 0)
        # Also what a command has left behind as root.
        self.docker("ps")
        self.inside(f"nohup sleep {3 * IDLE} </dev/null >/dev/null 2>&1 &")
        self.stays_awake()
        self.asleep()

    def inside(self, script):
        return self.bx("exec", "docker", "--", "sudo", "-n", "sh", "-c", script)

    def test_5_open_connections(self):
        # A request without an answer keeps it awake, a connection that only stays open does not.
        waiting = self.connect()
        waiting.request("GET", "/events")
        waiting.getresponse()
        self.stays_awake()
        waiting.close()
        # A client that only stops sending gets its answer. One that leaves is forgotten.
        c = self.docker("create", ALPINE, "true").strip()
        wait = f"POST /containers/{c}/wait?condition=removed HTTP/1.1\r\nHost: d\r\nContent-Length: 0\r\n\r\n".encode()
        def waiter():
            w = self.connect().sock
            w.sendall(wait)
            self.assertIn(b"200 OK", w.recv(4096))
            w.shutdown(socket.SHUT_WR)
            return w
        half = waiter()
        time.sleep(2.5)
        self.docker("rm", c)
        rest = b""
        while b"0\r\n\r\n" not in rest:
            got = half.recv(4096)
            self.assertTrue(got, rest)
            rest += got
        self.assertIn(b"StatusCode", rest)
        half.close()
        c = self.docker("create", ALPINE, "true").strip()
        wait = f"POST /containers/{c}/wait?condition=removed HTTP/1.1\r\nHost: d\r\nContent-Length: 0\r\n\r\n".encode()
        waiter().close()
        idle = self.connect()
        idle.request("GET", "/version")
        idle.getresponse().read()
        self.asleep()
        idle.close()
        self.docker("rm", c)

    def test_6_streams(self):
        data = os.urandom(8 << 20)
        self.assertEqual(self.run_docker("run", "--rm", "-i", ALPINE, "cat", data=data).stdout, data)
        self.docker("tag", ALPINE, "copy:1")
        archive = self.run_docker("save", "copy:1").stdout
        self.docker("rmi", "copy:1")
        self.docker("load", data=archive)
        self.docker("rmi", "copy:1")
        c = self.docker("create", ALPINE, "cat", "/x").strip()
        (self.home / "x").write_text("copied\n")
        self.docker("cp", str(self.home / "x"), f"{c}:/x")
        self.assertEqual(self.docker("start", "-a", c), "copied\n")
        self.assertEqual(self.docker("logs", c), "copied\n")
        self.docker("rm", c)

    def test_7_mounts(self):
        for mount in (["-v", "/Users/nobody/app:/app"], ["--mount", "type=bind,source=/Users/nobody/app,target=/app"], ["-v", f"{self.home}/app:/app"]):
            p = self.run_docker("run", "--rm", *mount, ALPINE, "true")
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(b"boxcrane up", p.stderr)
        p = self.run_docker("volume", "create", "-o", "type=none", "-o", "o=bind", "-o", "device=/Users/nobody/app", "v")
        self.assertIn(b"boxcrane up", p.stderr)
        self.assertIn("agent", self.docker("run", "--rm", "-v", "/home:/h:ro", ALPINE, "ls", "/h"))
        self.bx("exec", "docker", "--", "sudo", "sh", "-c", "mkdir -p /Users/nobody/known && echo there > /Users/nobody/known/f")
        self.assertEqual(self.docker("run", "--rm", "-v", "/Users/nobody/known:/k", ALPINE, "cat", "/k/f"), "there\n")

    @unittest.skipUnless(PLUGINS, "needs BUILDX")
    def test_8_build_and_compose(self):
        d = self.home / "proj"
        d.mkdir()
        (d / "Dockerfile").write_text(f"FROM {ALPINE}\nRUN echo built > /b\n")
        self.docker("build", "-q", "-t", "built", ".", cwd=d)
        self.assertEqual(self.docker("run", "--rm", "built", "cat", "/b"), "built\n")
        (d / "compose.yaml").write_text("services:\n  a:\n    image: built\n    command: cat /b\n")
        self.docker("compose", "up", cwd=d)
        self.assertIn("built", self.docker("compose", "logs", cwd=d))
        self.docker("compose", "down", cwd=d)
        (d / "compose.yaml").write_text("services:\n  a:\n    image: built\n    volumes: ['./:/src']\n")
        self.assertIn(b"boxcrane up", self.run_docker("compose", "up", "-d", cwd=d).stderr)
        self.docker("compose", "down", cwd=d)
        # The builder would stay for a minute.
        self.asleep()

    def test_85_calls_while_it_goes_to_sleep(self):
        self.bx("docker", "setup", "--idle", "1s")
        try:
            for extra in (0.9, 0.98, 1.0, 1.01, 1.02, 1.03, 1.05, 1.1, 1.2):
                self.docker("ps")
                time.sleep(extra)
                self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "ok"), "ok\n")
        finally:
            self.bx("docker", "setup", "--idle", f"{IDLE}s")

    def test_87_a_stop_that_fails(self):
        self.asleep()
        self.docker("ps")
        before = self.processes()
        def pid_file(text):
            return self.bx("exec", "docker", "--", "sudo", "-n", "sh", "-c", f"cd /run/boxcrane; cat init.pid; echo {text} > init.pid").strip()
        # No process has this number, so the workspace cannot be told to stop.
        script = pid_file(99999999)
        self.stays_awake()
        self.docker("ps")
        self.assertEqual(self.processes(), before)
        self.assertEqual(self.bx("exec", "docker", "--", "sh", "-c", "test ! -e /run/boxcrane/stop && echo fine"), "fine\n")
        pid_file(script)
        self.asleep()
        self.docker("ps")

    def refuses_mounts(self):
        body = json.dumps({"Image": ALPINE, "HostConfig": {"Binds": ["/Users/nobody/app:/app"]}}).encode()
        c = self.connect()
        c.request("POST", "/containers/create", body, {"Content-Type": "application/json"})
        r = c.getresponse()
        self.assertIn(b"boxcrane up", r.read())
        c.close()

    def test_86_the_network_is_there_at_once(self):
        self.asleep()
        script = self.runtime / "ubuntu-start"
        usual = script.read_text()
        self.addCleanup(script.write_text, usual)
        hook = "\nunset BX_HOST_KEY BX_ADDRESSES\n"
        self.assertEqual(usual.count(hook), 1)
        # As if no other VM on the Mac had a network.
        first = usual.replace(hook, hook + "first=yes addresses=$(cut -d' ' -f2 /var/lib/boxcrane/address 2>/dev/null || true)\necho \"$ahead\" >/run/ahead\n")
        script.write_text(first)
        self.docker("ps")
        self.inside("for i in $(seq 150); do test -e /run/boxcrane/confirmed && exit; sleep .1; done; exit 1")
        ip = self.inside("cut -d' ' -f2 /var/lib/boxcrane/address; echo '127.0.1.1 stale' >/etc/hosts").strip()
        self.bx("stop", "docker")
        self.asleep()
        # The script waits until the client has its answer, so only init can have set up the network and the name.
        script.write_text(f"#BX_ADDRESSES={ip}\nfor i in $(seq 300); do [ -e /run/go ] && break; sleep .02; done\n{first}")
        said = self.docker("run", "--rm", "--network", "host", "-v", "/run:/seen", ALPINE, "sh", "-c", "hostname; ip route; touch /seen/go")
        self.assertTrue(said.startswith("docker\n") and "default via" in said, said)
        self.assertEqual(len(self.inside("cat /run/ahead").split()), 3, "init did not set up the network")
        # What was set up ahead is put back once DHCP has answered.
        self.inside("for i in $(seq 100); do ! ip rule | grep -q 'dport 53' && grep -qx 0 /proc/sys/net/ipv4/neigh/eth0/app_solicit && exit; sleep .1; done; exit 1")
        self.assertEqual(self.inside("ip -4 -o addr show eth0 | wc -l; grep -c nameserver /etc/resolv.conf").split(), ["1", "1"])
        self.bx("stop", "docker")
        self.asleep()
        # A command right after Docker's first answer waits for the rest of the workspace.
        script.write_text(f"#BX_ADDRESSES={ip}\nsleep 1.5\n{first}")
        self.docker("ps")
        self.assertEqual(self.inside("test -e /run/boxcrane/init.pid && echo up"), "up\n")
        self.bx("stop", "docker")
        self.asleep()

    def test_88_an_engine_that_does_not_start(self):
        index = "/var/lib/boxcrane/docker/index.json"
        self.docker("ps")
        # The engine waits at this pipe, and the start script ends it each time. Once the keeper has given up, the same
        # start puts the file back, so that no later one finds the pipe.
        self.inside(f"mv {index} {index}.kept && mkfifo {index}")
        self.bx("stop", "docker")
        self.asleep()
        script = self.runtime / "ubuntu-start"
        usual = script.read_text()
        repair = f"if [ -e {index}.kept ]; then mv -f {index}.kept {index}; fi\n"
        repaired = False
        try:
            script.write_text(f"for i in $(seq 100); do [ -e /run/boxcrane/stop ] && break; echo 1 2>/dev/null >/sys/fs/cgroup/boxcrane-engine/cgroup.kill; sleep .1; done\n{repair}{usual}")
            self.assertIn(b"does not start", self.run_docker("ps", timeout=30).stderr)
            repaired = True
            # The workspace is free by the time the client hears of the failure.
            fd = os.open(self.machine_dir, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
        finally:
            try:
                if not repaired:
                    script.write_text(repair + usual)
                    self.asleep()
                    self.bx("start", "docker", "--no-docker")
                    self.bx("stop", "docker")
            finally:
                script.write_text(usual)
        self.asleep()
        self.docker("run", "--rm", ALPINE, "true")

    def test_89_races_with_other_starts(self):
        self.asleep()
        # Somebody holds the workspace for a moment, as `bx rm` or another start does.
        fd = os.open(self.machine_dir, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            p = subprocess.Popen([DOCKER, "ps"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            time.sleep(0.5)
            self.assertIsNone(p.poll())
            self.assertEqual((self.machine_dir / "stopped").read_text(), "clean")
        finally:
            os.close(fd)
        self.assertEqual(p.wait(30), 0, p.stderr.read())
        p.stderr.close()
        self.bx("stop", "docker")
        self.asleep()
        for delay in (0, 0.02, 0.04):
            p = subprocess.Popen([DOCKER, "ps"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            time.sleep(delay)
            self.bx("start", "docker", check=False)
            self.assertEqual(p.wait(30), 0, p.stderr.read())
            p.stderr.close()
            self.assertTrue((self.machine_dir / "docker.sock").exists())
            self.bx("stop", "docker")
            self.asleep()

    def test_90_stopped_by_hand_and_killed(self):
        self.docker("ps")
        self.bx("stop", "docker")
        self.docker("ps")
        for pid in self.processes():
            os.kill(pid, signal.SIGKILL)
        self.asleep()
        self.docker("ps")
        self.asleep()
        # What was started by hand stays.
        self.bx("start", "docker")
        self.refuses_mounts()
        # The first request to the next engine, and after launchd has a new job.
        self.inside("pkill -KILL -x boxcrane-docker")
        self.refuses_mounts()
        self.bx("docker", "setup", "--idle", f"{IDLE + 1}s")
        self.refuses_mounts()
        self.bx("docker", "setup", "--idle", f"{IDLE}s")
        self.refuses_mounts()
        time.sleep(2 * IDLE)
        self.assertIn("running", self.bx("list"))
        self.bx("stop", "docker")
        self.asleep()
        self.bx("start", "docker", "--no-docker")
        self.assertIn(b"bx stop docker", self.run_docker("ps").stderr)
        self.bx("stop", "docker")
        self.asleep()
        # Neither a running nor a stopped sandbox of this name is taken, and what `bx rm` leaves of one does not count.
        self.bx("rm", "docker", "--yes")
        p = subprocess.run([self.runtime / "boxcrane", "sandbox", "create", "--name", "docker", "--image", ALPINE], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.processes())
        self.assertIn(b"belongs to a sandbox", self.run_docker("volume", "create", "keep").stderr)
        self.bx("stop", "docker")
        self.asleep()
        self.assertIn(b"belongs to a sandbox", self.run_docker("ps").stderr)
        self.bx("rm", "docker", "--yes")
        self.assertTrue((self.machine_dir / "sandbox.json").exists())
        self.docker("volume", "create", "keep")
        self.assertFalse((self.machine_dir / "sandbox.json").exists())

    def test_99_remove(self):
        self.asleep()
        self.bx("start", "docker")
        self.docker("ps")
        self.assertIn("bx stop docker", self.bx("docker", "remove"))
        self.bx("stop", "docker")
        self.bx("docker", "setup", "--use", "--idle", f"{IDLE}s")
        self.docker("run", "-d", ALPINE, "sleep", "600")
        self.assertIn("bx rm docker --yes", self.bx("docker", "remove"))
        self.asleep(5)
        self.assertFalse((self.home / ".boxcrane").exists())
        self.assertFalse((self.home / f"Library/LaunchAgents/{self.label}.plist").exists())
        for domain in ("gui", "user"):
            self.assertNotEqual(subprocess.run(["launchctl", "print", f"{domain}/{os.getuid()}/{self.label}"], capture_output=True).returncode, 0)
        self.assertNotIn("boxcrane", self.docker("context", "ls"))
        self.assertEqual(self.docker("context", "show").strip(), "default")
        if (self.config / "config.json").exists():
            self.assertNotIn("currentContext", json.loads((self.config / "config.json").read_text()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
