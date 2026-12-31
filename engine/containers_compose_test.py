"""Projects of `docker compose` with Boxcrane's own engine, from the Mac and from the workspace.

    DOCKER=/path/to/docker python3 engine/containers_compose_test.py [-k NAME]

As containers_test.py, whose workspace this uses. BUILDX is the folder with docker-compose and docker-buildx, if they are not
where the `docker` command looks for them. ENGINE=moby runs what can run there with Docker's own engine, to see that a test
says what Docker does. That has no socket on the Mac, so then everything runs in the workspace."""
import io
import json
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
import unittest
import urllib.parse

import containers_test as base

from containers_compose_projects import ALPINE, MOBY, NGINX, POSTGRES, PYTHON, REDIS, Projects


class Compose(Projects, base.Containers):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.link_plugins()
        for image in (PYTHON, REDIS, POSTGRES, NGINX):
            if not cls.docker("images", "-q", image).strip():
                cls.docker("pull", "-q", image, timeout=110)

    @classmethod
    def link_plugins(cls):
        """Where the `docker` command of the tests finds them."""
        plugins = Path(cls.cli["HOME"]) / ".docker/cli-plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        folders = [os.environ.get("BUILDX", ""), Path.home() / ".docker/cli-plugins", "/usr/local/lib/docker/cli-plugins", "/opt/homebrew/lib/docker/cli-plugins"]
        for name in ("docker-buildx", "docker-compose"):
            found = next((Path(f) / name for f in folders if f and (Path(f) / name).exists()), None)
            if found and not (plugins / name).exists():
                (plugins / name).symlink_to(found.resolve())
        cls.on_the_mac = (plugins / "docker-compose").exists() and not MOBY

    if MOBY:
        @classmethod
        def start(cls):
            cls.env["BOXCRANE_DOCKER"] = "moby"
            cls.machine("start", "--cpus", "4", "--memory", "4096", "--docker")
            cls.cli = {"HOME": str(cls.home / "cli"), "PATH": "/usr/bin:/bin"}

        @classmethod
        def run_docker(cls, *args, data=None, timeout=60):
            return subprocess.run([base.BOX, "machine", "exec", base.NAME, "--", "sudo", "docker", *args], env=cls.env, input=data or b"", capture_output=True, timeout=timeout)

    def project(self, files, name=None):
        """Writes the files of a project to the same place on the Mac and in the workspace. It goes with its volumes in the end."""
        d = Path(tempfile.mkdtemp(prefix="compose-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        self.write(d, files if isinstance(files, dict) else {"compose.yaml": files})
        self.addCleanup(self.guest, f"rm -rf {d}")
        self.addCleanup(self.compose, d, "--profile", "*", "down", "-v", "--remove-orphans", "--rmi", "local", "-t", "0", code=None)
        return d

    def write(self, d, files):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as t:
            for name, data in files.items():
                data = data.encode() if isinstance(data, str) else data
                (d / name).parent.mkdir(parents=True, exist_ok=True)
                (d / name).write_bytes(data)
                i = tarfile.TarInfo(name)
                i.size, i.mode, i.mtime = len(data), 0o644, time.time()
                t.addfile(i, io.BytesIO(data))
        self.guest(f"mkdir -p {d}; chmod 755 {d}; tar -C {d} -xf -", data=out.getvalue())

    def words(self, d, *args, mac=False, env=None):
        """How a command of Compose is run: by the client of the Mac, or that of the workspace."""
        if mac and self.on_the_mac:
            return [base.DOCKER, "compose", "--progress", "plain", *args], {"cwd": d, "env": {**self.cli, **(env or {})}}
        given = " ".join(f"{k}='{v}'" for k, v in (env or {}).items())
        return [base.BOX, "machine", "exec", base.NAME, "--", "sudo", "bash", "-c", f'cd {d} && {given} exec docker compose --progress plain "$@"', "sh", *args], {"env": self.env}

    def compose(self, d, *args, code=0, timeout=100, data=b"", split=False, **kw):
        words, how = self.words(d, *args, **kw)
        p = subprocess.run(words, input=data, capture_output=True, timeout=timeout, **how)
        said = (p.stdout + p.stderr).decode(errors="replace")
        if code is not None:
            self.assertEqual(p.returncode, code, f"compose {args}: {said[-3000:]}")
        return p.stdout.decode(errors="replace") if split else said

    def both_ways(self):
        """The client of the Mac and that of the workspace are not the same version, and ask for different things."""
        for mac in ([True, False] if self.on_the_mac else [False]):
            yield mac

    def begin(self, d, *args, **kw):
        """A command of Compose that goes on. It ends with the test at the latest."""
        words, how = self.words(d, *args, **kw)
        p = subprocess.Popen(words, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **how)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def said_until(self, p, enough, seconds=30):
        """What it has printed once `enough` says that this will do. If it ends before that, or says nothing more, the test fails."""
        out, end = b"", time.time() + seconds
        while not enough(out):
            ready = select.select([p.stdout], [], [], max(end - time.time(), 0))[0]
            piece = os.read(p.stdout.fileno(), 65536) if ready else b""
            if not piece:
                p.kill()
                self.fail(f"{'it has ended' if ready else f'nothing more within {seconds} s'}, exit code {p.wait()}: {out.decode(errors='replace')[-2500:]}")
            out += piece
        return out

    def shown(self, name):
        return json.loads(self.docker("inspect", name))[0]

    def health(self, name):
        return self.shown(name)["State"].get("Health")

    def wait_for(self, what, seconds=15, every=.1):
        end = time.time() + seconds
        while not (found := what()):
            self.assertLess(time.time(), end, "that took too long")
            time.sleep(every)
        return found

    def events(self, *args, since):
        out = self.docker("events", "--since", f"{since:.3f}", "--until", f"{self.now():.3f}", "--format", "{{json .}}", *args)
        return [json.loads(line) for line in out.splitlines()]

    def now(self):
        """By the clock of the workspace."""
        return float(self.guest("date +%s.%N"))

    def asleep(self, seconds):
        """How many programs in the whole workspace sleep for so long. Not by all of their words, or this would find itself."""
        return int(self.guest(f"cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' ' | grep -o 'sleep {str(seconds)[:-1]}[{str(seconds)[-1]}] ' | wc -l"))

    def groups(self):
        """What is left of checks: the parts of containers' cgroups that are made for them."""
        return self.guest("ls -d /sys/fs/cgroup/docker/*/boxcrane-check* 2>/dev/null; true").split()

    # ---- What a check of a container's health is

    def test_health(self):
        """From the start to healthy, unhealthy and back, with all that says so."""
        since = self.now()
        c = self.container("--name", "checked", "--health-cmd", "echo seen; echo as well >&2; test ! -e /bad", "--health-interval", "300ms", "--health-retries", "2")
        self.assertEqual(self.shown(c)["Config"]["Healthcheck"], {"Test": ["CMD-SHELL", "echo seen; echo as well >&2; test ! -e /bad"], "Interval": 300_000_000, "Retries": 2})
        state = lambda: self.health(c)["Status"]
        listed = lambda *f: self.docker("ps", "-a", "--format", "{{.Names}} {{.Status}}", *[x for y in f for x in ("--filter", y)])
        self.wait_for(lambda: state() == "healthy")
        self.assertRegex(listed("name=checked"), r"^checked Up .*\(healthy\)\n$")
        h = self.wait_for(lambda: (h := self.health(c)) and len(h["Log"]) == 5 and h)
        self.assertEqual((h["FailingStreak"], h["Log"][-1]["ExitCode"], sorted(h["Log"][-1]["Output"].splitlines())), (0, 0, ["as well", "seen"]))
        self.assertLess(h["Log"][-1]["Start"], h["Log"][-1]["End"])
        self.docker("exec", c, "touch", "/bad")
        self.wait_for(lambda: state() == "unhealthy")
        self.assertGreaterEqual(self.health(c)["FailingStreak"], 2)
        for value, there in (("healthy", False), ("unhealthy", True), ("starting", False), ("none", False)):
            self.assertEqual("checked" in listed(f"health={value}"), there, value)
        plain = self.container("--name", "unchecked")
        self.assertIsNone(self.health(plain))
        self.assertEqual([x.split()[0] for x in listed("health=none", "status=running").splitlines()], ["unchecked"])
        self.assertNotIn("health", listed("name=unchecked"))
        self.docker("ps", "--filter", "health=great", code=1)
        self.docker("exec", c, "rm", "/bad")
        self.wait_for(lambda: state() == "healthy")
        # One that stands still is asked nothing, and is not healthy meanwhile.
        self.docker("pause", c)
        self.assertEqual(state(), "unhealthy")
        self.assertRegex(listed("name=checked"), r"\(Paused\)")
        before = self.health(c)["Log"]
        time.sleep(1)
        self.assertEqual(self.health(c)["Log"], before)
        self.docker("unpause", c)
        self.wait_for(lambda: state() == "healthy")
        # The notes of the checks outlive an end, and a new start begins anew.
        self.docker("stop", "-t", "0", c)
        self.assertEqual((state(), len(self.health(c)["Log"])), ("unhealthy", 5))
        self.assertNotIn("health", listed("name=checked"))
        self.docker("start", c)
        h = self.health(c)
        self.assertEqual((h["Status"], h["FailingStreak"], len(h["Log"])), ("starting", 0, 5))
        self.assertIn("(health: starting)", listed("name=checked"))
        self.wait_for(lambda: state() == "healthy")
        said = [e["Action"] for e in self.events("--filter", "container=checked", "--filter", "event=health_status", since=since)]
        self.assertEqual(said, [f"health_status: {x}" for x in ("healthy", "unhealthy", "healthy", "healthy", "healthy")])
        said = [e["Action"] for e in self.events("--filter", "container=checked", since=since)]
        first = said.index("health_status: healthy")
        self.assertEqual([x.split(":")[0] for x in said[first - 3:first]], ["exec_create", "exec_start", "exec_die"])
        self.docker("rm", "-f", c)
        self.assertEqual(self.groups(), [])

    def test_when_health_is_looked_at(self):
        """Before the start period is over, a failure counts for nothing, and checks have a pace of their own."""
        started = {}
        def go(name, *args):
            started[name] = self.container("--name", name, *args)
        go("grace", "--health-cmd", "exit 1", "--health-interval", "700ms", "--health-start-period", "1500ms", "--health-start-interval", "400ms", "--health-retries", "3")
        go("ready", "--health-cmd", "test -e /ready", "--health-interval", "20s", "--health-start-period", "30s", "--health-start-interval", "200ms")
        go("usual", "--health-cmd", "exit 1", "--health-interval", "200ms", "--health-start-period", "3s", "--health-retries", "1")
        time.sleep(1)
        h = self.health("grace")
        self.assertEqual((h["Status"], h["FailingStreak"]), ("starting", 0))
        self.assertGreaterEqual(len(h["Log"]), 1)
        self.docker("exec", "ready", "touch", "/ready")
        # Long before its interval is over.
        self.wait_for(lambda: self.health("ready")["Status"] == "healthy", 3)
        self.wait_for(lambda: self.health("grace")["Status"] == "unhealthy", 5)
        self.assertEqual(self.health("grace")["FailingStreak"], 3)
        # Without a word about it, that pace is 5 s.
        self.assertEqual(self.health("usual")["Log"], [])
        self.wait_for(lambda: self.health("usual")["Status"] == "unhealthy", 6)

    def test_who_looks_after_the_health(self):
        """A check has the rights, the user, the folder and the variables of its container, and nothing of the engine."""
        look = "id -u; pwd; echo $FOO; grep -E '^(CapEff|NoNew|Seccomp:)' /proc/self/status; readlink /proc/self/fd/0; for f in /proc/self/fd/*; do readlink $f; done | grep -cE 'socket|epoll|pidfd'; cat; tty; cat /proc/self/cgroup"
        c = self.container("--user", "1000:1000", "-w", "/tmp", "-e", "FOO=a b", "--security-opt", "no-new-privileges", "-t", "--health-cmd", look, "--health-interval", "200ms")
        out = self.wait_for(lambda: self.health(c)["Log"])[-1]["Output"]
        self.assertRegex(out, r"^1000\n/tmp\na b\nCapEff:\s+0{16}\nNoNewPrivs:\s+1\nSeccomp:\s+2\n/dev/null\n0\nnot a tty\n0::/")
        c = self.container("--cap-drop", "ALL", "--cap-add", "CHOWN", "--read-only", "--pids-limit", "50", "--health-cmd", "grep CapEff /proc/self/status; touch /x", "--health-interval", "200ms")
        last = self.wait_for(lambda: self.health(c)["Log"])[-1]
        self.assertRegex(last["Output"], r"CapEff:\s+0{15}1\n.*Read-only")
        self.assertEqual(last["ExitCode"], 1)

    def test_a_check_finds_no_way_out(self):
        """What test_escape tries from `run` and `exec`, from a health check. It gets the same answers as a command."""
        major, minor = self.guest("stat -Lc '%t %T' /dev/vda").split()
        program = self.compile("escape", base.ESCAPE, f"-DMAJOR={int(major, 16)}", f"-DMINOR={int(minor, 16)}")
        c = self.container("-v", program, "--health-cmd", "/escape", "--health-interval", "200ms", image=base.UBUNTU)
        out = self.wait_for(lambda: self.health(c)["Log"])[-1]["Output"]
        self.assertGreater(out.count("EPERM"), 20, out)
        self.assertEqual(out, self.docker("exec", c, "/escape"))

    @unittest.skipIf(MOBY, "looks for our own processes")
    def test_a_spy_on_checks(self):
        """A container that may trace sees each check before it begins, and can say things in its name. That tells it nothing, and
        harms nobody else."""
        program = self.compile("spy", base.SPY)
        other = self.container("--name", "with-a-secret", "-e", "PASSWORD=another-secret-7391", "--health-cmd", "echo $PASSWORD", "--health-interval", "100ms")
        spied = self.container("--cap-add", "SYS_PTRACE", "-v", program, "-e", "MINE=my-own-word", "--health-cmd", "true", "--health-interval", "20ms", "--health-timeout", "300ms", image=base.UBUNTU)
        before = self.processes()
        for mode in ("look", "forge"):
            out = self.docker("exec", spied, "/spy", mode, "4", "another-secret-7391", "with-a-secret", other[:20], "my-own-word")
            self.assertGreater(self.spied_on(out, before), 5, out[-2000:])
        self.assertNotRegex(out, "sockets=[1-9]")
        self.assertEqual(self.processes(), before)
        self.assertEqual((self.health(other)["Status"], self.health(other)["FailingStreak"]), ("healthy", 0))
        # Once nobody spies any more, all is as before.
        self.wait_for(lambda: self.health(spied)["Status"] == "healthy")

    def test_checks_that_mean_harm(self):
        """What never ends, prints without end, leaves others behind or cannot begin holds up nobody and stays nowhere."""
        cases = {
            "slow": ("echo before; sleep 7777", -1, "Health check exceeded timeout (500ms): before\n"),
            "deaf": ("trap '' TERM INT HUP; (trap '' TERM; setsid sleep 7777) & echo two; while :; do sleep 7777; done", -1, "Health check exceeded timeout (500ms): two\n"),
            "loud": ("yes", -1, None),
            "long": ("head -c 3000000 /dev/zero | tr '\\0' x; echo END", 0, "x" * 4096 + "..."),
            "odd": ("printf '\\377\\376abc\\0def'; kill -9 $$", 137, "\ufffd\ufffdabc\0def"),
            "bomb": ("for i in $(seq 99); do sleep 7777 & done; sleep 7777", -1, None),
        }
        names = {name: self.container("--name", name, "--pids-limit", "200", "--health-cmd", what[0], "--health-interval", "300ms", "--health-timeout", "500ms", "--health-retries", "1") for name, what in cases.items()}
        status, made = self.api("POST", "/containers/create?name=nowhere", {"Image": ALPINE, "Cmd": ["sleep", "999"], "Healthcheck": {"Test": ["CMD", "/nope"], "Interval": 300_000_000}}) if not MOBY else (201, None)
        self.assertEqual(status, 201, made)
        if made:
            self.addCleanup(self.run_docker, "rm", "-f", "nowhere")
            self.docker("start", "nowhere")
            last = self.wait_for(lambda: self.health("nowhere")["Log"])[-1]
            self.assertEqual(last["ExitCode"], -1)
            self.assertRegex(last["Output"], "OCI runtime exec failed.*/nope.*no such file or directory")
        for name, (_, code, text) in cases.items():
            last = self.wait_for(lambda: self.health(name)["Log"])[0]
            self.assertEqual(last["ExitCode"], code, (name, last["Output"][:200]))
            if text is not None:
                self.assertEqual(last["Output"], text, name)
            self.assertLess(len(last["Output"]), 4200)
        # Whoever asks for something meanwhile has the answer at once.
        times = []
        for _ in range(60):
            t = time.time()
            self.docker("ps", "-q")
            times.append(time.time() - t)
            time.sleep(.03)
        self.assertLess(sorted(times)[45], .25, times)
        if not MOBY:
            # At any moment one check of each at most, with what it has started: Docker leaves those of all before it.
            self.assertLess(self.asleep(7777), 101 + 3 * len(cases))
            t = time.time()
            self.docker("rm", "-f", *names)
            self.assertLess(time.time() - t, 5)
            self.wait_for(lambda: self.asleep(7777) == 0 and self.guest("pgrep -x yes; true") == "", 5)
            self.wait_for(lambda: self.groups() == [])

    def test_what_a_check_leaves_running(self):
        """A check may start something that the container needs, and that stays, as with Docker. A later one that takes too long
        does not end it."""
        c = self.container("--health-cmd", "[ -e /up ] || { touch /up; sleep 8888 >/dev/null 2>&1 & }; [ ! -e /hang ] || sleep 7777", "--health-interval", "200ms", "--health-timeout", "300ms", "--health-retries", "1")
        self.wait_for(lambda: self.health(c)["Status"] == "healthy")
        self.docker("exec", c, "touch", "/hang")
        self.wait_for(lambda: self.health(c)["Status"] == "unhealthy")
        self.wait_for(lambda: self.health(c)["FailingStreak"] > 3)
        self.assertEqual(self.docker("exec", c, "sh", "-c", "ps -o args | grep -c '^sleep 8888'").strip(), "1")

    def test_checks_that_leave_something_each_time(self):
        """However many earlier ones have left something running, one that takes too long is ended as a whole, and only that one."""
        c = self.container("--health-cmd", "[ ! -e /hang ] || { sleep 7777 & sleep 7777; }; [ -e /enough ] || sleep 8888 >/dev/null 2>&1 &", "--health-interval", "20ms", "--health-timeout", "300ms", "--health-retries", "1")
        self.wait_for(lambda: self.asleep(8888) >= 14)
        self.docker("exec", c, "touch", "/hang")
        self.wait_for(lambda: self.health(c)["FailingStreak"] >= 3)
        left = self.asleep(8888)
        self.assertGreaterEqual(left, 14)
        self.assertEqual(self.shown(c)["State"]["Status"], "running")
        if not MOBY:
            # One that is under way has two, and its shell has these words, too.
            self.assertLessEqual(self.asleep(7777), 3)
            # The next engine knows which is which.
            self.end("docker")
            self.docker("exec", c, "rm", "/hang")
            self.wait_for(lambda: self.health(c)["Status"] == "healthy")
            self.assertEqual(self.asleep(7777), 0)
            self.assertGreaterEqual(self.asleep(8888), left)
            # Cgroups that are empty go again.
            self.assertGreaterEqual(len(self.groups()), left)
            self.docker("exec", c, "touch", "/enough")
            time.sleep(.2)
            # Linux does not let the first program of a container hear this from within.
            self.docker("exec", c, "killall", "sleep")
            self.wait_for(lambda: len(self.groups()) <= 1)

    def test_health_of_an_image(self):
        """What the image says counts, field by field, unless the container says something else. But not its SHELL."""
        d = self.project({"Dockerfile": f"FROM {ALPINE}\nSHELL [\"/bin/sh\", \"-uc\"]\nHEALTHCHECK --interval=400ms --timeout=2s --retries=4 --start-period=1s CMD echo $0 by $PPID $-\nCMD [\"sleep\", \"999\"]\n"})
        self.guest(f"docker build -q -t with-health {d}")
        self.addCleanup(self.run_docker, "rmi", "-f", "with-health", "with-more")
        usual = {"Test": ["CMD-SHELL", "echo $0 by $PPID $-"], "Interval": 400_000_000, "Timeout": 2_000_000_000, "StartPeriod": 1_000_000_000, "Retries": 4}
        for args, change in ((), {}), (("--no-healthcheck",), {"Test": ["NONE"]}), (("--health-interval", "7s"), {"Interval": 7_000_000_000}), (("--health-cmd", "false", "--health-retries", "9"), {"Test": ["CMD-SHELL", "false"], "Retries": 9}):
            c = self.container(*args, image="with-health", command=())
            self.assertEqual(self.shown(c)["Config"]["Healthcheck"], {**usual, **change})
            self.assertEqual(self.health(c) is None, args == ("--no-healthcheck",))
        c = self.container("--health-start-interval", "200ms", image="with-health", command=())
        self.assertRegex(self.wait_for(lambda: self.health(c)["Log"])[-1]["Output"], r"^/bin/sh by 0 c$")
        made = lambda: json.loads(self.docker("image", "inspect", "with-more"))[0]["Config"]["Healthcheck"]
        self.docker("commit", "--change", "HEALTHCHECK --interval=9s CMD exit 0", c, "with-more")
        self.assertEqual(made()["Interval"], 9_000_000_000)
        if MOBY:
            return
        # What the request says comes first, field by field, then what the container has. A change comes before both.
        commit = lambda body, more="": self.api("POST", f"/commit?container={c}&repo=with-more{more}", body)
        self.assertEqual(commit(None)[0], 201)
        self.assertEqual(made(), {**usual, "StartInterval": 200_000_000})
        self.assertEqual(commit({"Healthcheck": {"Test": ["NONE"]}})[0], 201)
        self.assertEqual(made()["Test"], ["NONE"])
        self.assertIsNone(self.health(self.container(image="with-more", command=())))
        self.assertEqual(commit({"Healthcheck": {"Retries": 8}})[0], 201)
        self.assertEqual((made()["Test"], made()["Retries"]), (usual["Test"], 8))
        self.assertEqual(commit({"Healthcheck": {"Test": ["NONE"]}}, "&changes=HEALTHCHECK%20CMD%20changed")[0], 201)
        self.assertEqual(made()["Test"], ["CMD-SHELL", "changed"])
        self.assertEqual(commit({"Healthcheck": {"Interval": 5}})[0], 400)

    @unittest.skipIf(MOBY, "needs a socket on the Mac")
    def test_requests_that_mean_something_else(self):
        """Each of these was once taken for something else without a word. Docker answers the same."""
        def ask(method, path, body=None):
            return self.api(method, path, body)[0]
        self.docker("volume", "create", "seen")
        self.addCleanup(self.run_docker, "volume", "rm", "seen")
        for path in ("/events?since=0&until=%d" % (self.now() + 1), "/events?until=0"):
            code, said = self.api("GET", path)
            self.assertEqual(code, 200)
            self.assertIn(b'"seen"', said)
        for word in (".s", "s", "1h.m"):
            self.assertEqual(ask("POST", '/images/prune?filters=%7B%22until%22%3A%5B%22' + word + '%22%5D%7D'), 400, word)
            self.assertEqual(ask("POST", '/containers/prune?filters=%7B%22until%22%3A%5B%22' + word + '%22%5D%7D'), 400, word)
        for wrong in ("a", []):
            self.assertEqual(ask("POST", "/volumes/create", {"Name": "wrong", "DriverOpts": wrong}), 400)
        self.assertEqual(ask("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"Mounts": "x", "VolumesFrom": [self.container()]}}), 400)
        c = self.container("--name", "Loud", "--log-driver", "local")
        self.assertEqual(self.shown(c)["HostConfig"]["LogConfig"], {"Type": "local", "Config": {}})
        named = lambda pattern: self.docker("ps", "--filter", f"name={pattern}", "--format", "{{.Names}}").split()
        self.assertEqual((named("(?i)^loud$"), named("^loud$"), named("(?P<n>L)oud")), (["Loud"], [], ["Loud"]))

    @unittest.skipIf(MOBY, "Docker only takes too long for that")
    def test_compose_listens_before_anything_ends(self):
        """`docker compose up` attaches, and then asks for events and for the first start at the same time. It would wait for ever for
        the end of a container that is over before it listens. So the start waits for it, but not for long, and for nobody else."""
        project = "com.docker.compose.project=early"

        def made(project=project):
            c = self.docker("create", "--label", project, ALPINE, "true").strip()
            self.addCleanup(self.run_docker, "rm", "-f", c)
            return c

        def ask(method, path):
            s = socket.socket(socket.AF_UNIX)
            self.addCleanup(s.close)
            s.settimeout(10)
            s.connect(self.socket)
            s.sendall(f"{method} {path} HTTP/1.1\r\nHost: docker\r\nContent-Length: 0\r\n\r\n".encode())
            return s

        def attach(c):
            s = ask("POST", f"/containers/{c}/attach?stream=1&stdout=1")
            self.assertIn(b"200 OK", s.recv(4096))

        def start(c):
            begin = time.time()
            self.assertEqual(self.api("POST", f"/containers/{c}/start")[0], 204)
            return time.time() - begin

        c = made()
        attach(c)
        ask("POST", f"/containers/{c}/start")
        time.sleep(.03)
        listener, said = ask("GET", "/events?filters=" + urllib.parse.quote(json.dumps({"label": [project]}))), b""
        while b'"Action":"die"' not in said:
            said += listener.recv(65536) or self.fail(f"no word about the end: {said}")
        self.assertIn(b'"Action":"start"', said)
        listener.close()
        # Another program that has attached never listens.
        time.sleep(1.1)
        c = made()
        attach(c)
        self.assertGreater(start(c), .1)
        self.assertEqual(self.docker("wait", c), "0\n")
        # Each has its own time, also if another project comes in between.
        since = self.now()
        both = [made(f"com.docker.compose.project={p}") for p in ("one", "two")]
        for c in both:
            attach(c)
            ask("POST", f"/containers/{c}/start")
            time.sleep(.15)
        self.wait_for(lambda: all(self.shown(c)["State"]["Status"] == "exited" for c in both))
        first, second = [self.events("--filter", "event=start", "--filter", f"container={c}", since=since)[0]["timeNano"] for c in both]
        self.assertGreater(second - first, 100_000_000)
        # Nobody has attached, or somebody who waits for the end in another way.
        self.assertLess(min(start(made()) for _ in range(3)), .1)
        rest = [made() for _ in range(3)]
        for c in rest:
            attach(c)
            self.assertIn(b"200 OK", ask("POST", f"/containers/{c}/wait?condition=next-exit").recv(4096))
        self.assertLess(min(start(c) for c in rest), .1)

    @unittest.skipIf(MOBY, "about our own answers")
    def test_wrong_wishes_about_health(self):
        for wish, why in {'{"Interval": -1}': "Interval in Healthcheck cannot be less than 1ms", '{"Timeout": 100}': "Timeout in Healthcheck cannot be less than 1ms", '{"Retries": -1}': "Retries in Healthcheck cannot be negative",
                          '{"StartPeriod": 5}': "StartPeriod in Healthcheck cannot be less than 1ms", '{"StartInterval": 5}': "StartInterval in Healthcheck cannot be less than 1ms", '{"Test": "x"}': "Test must be a list", '{"Test": [1]}': "list of strings"}.items():
            code, said = self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "Healthcheck": {"Test": ["CMD", "true"], **json.loads(wish)}})
            self.assertEqual(code, 400, (wish, said))
            self.assertIn(why, said["message"])
        code, said = self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "Healthcheck": []})
        self.assertEqual(code, 400, said)
        # Very many, very small and very large.
        for wish in ({"Interval": 2**63 - 1}, {"Interval": 10**6, "Timeout": 10**6, "Retries": 2**31}, {"StartPeriod": 2**63 - 1, "StartInterval": 10**6}):
            code, said = self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["sleep", "999"], "Healthcheck": {"Test": ["CMD", "true"], **wish}})
            self.assertEqual(code, 201, said)
            self.addCleanup(self.run_docker, "rm", "-f", said["Id"])
            self.docker("start", said["Id"])
        time.sleep(1)
        self.docker("ps")

    @unittest.skipIf(MOBY, "kills parts of our engine")
    def test_health_outlives_the_engine(self):
        """The next engine goes on with the checks, and ends one that the last engine had begun."""
        c = self.container("--name", "lives", "--health-cmd", "[ ! -e /hang ] || sleep 7777", "--health-interval", "300ms", "--health-timeout", "20s")
        gone = self.container("--name", "stopped", "--health-cmd", "echo last", "--health-interval", "200ms")
        self.wait_for(lambda: self.health(c)["Status"] == self.health(gone)["Status"] == "healthy")
        self.docker("stop", "-t", "0", gone)
        self.docker("exec", c, "touch", "/hang")
        self.wait_for(lambda: self.asleep(7777))
        since = self.now()
        self.guest("pkill -9 -x boxcrane-docker")
        self.wait_for(lambda: self.run_docker("ps").returncode == 0)
        # It was healthy, and nobody has seen anything else since.
        self.assertEqual(self.health(c)["Status"], "healthy")
        self.assertEqual((self.health(gone)["Status"], self.health(gone)["Log"][-1]["Output"]), ("unhealthy", "last\n"))
        self.assertEqual(self.asleep(7777), 0)
        self.docker("exec", c, "rm", "/hang")
        self.wait_for(lambda: [x for x in self.health(c)["Log"] if x["Start"][:19] >= time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since + 1)) and x["ExitCode"] == 0], 10)
        self.docker("rm", "-f", c, gone)
        self.assertEqual(self.groups(), [])

    @unittest.skipIf(MOBY, "kills parts of our engine")
    def test_failures_count_on_with_the_next_engine(self):
        """Two failures of three, and then the engine ends in the middle of the next check: that one never was, and one more makes
        the container unhealthy."""
        c = self.container("--name", "counts", "--health-cmd", "echo looks; [ ! -e /hang ] || sleep 7777; [ ! -e /bad ]", "--health-interval", "700ms", "--health-timeout", "20s", "--health-retries", "3")
        self.wait_for(lambda: self.health(c)["Status"] == "healthy")
        self.docker("exec", c, "touch", "/bad")
        self.wait_for(lambda: self.health(c)["FailingStreak"] == 2, every=.02)
        self.docker("exec", c, "touch", "/hang")
        self.wait_for(lambda: self.asleep(7777))
        before = self.health(c)
        self.assertEqual((before["Status"], before["FailingStreak"], [x["ExitCode"] for x in before["Log"][-2:]]), ("healthy", 2, [1, 1]))
        self.end("docker")
        self.assertEqual(self.health(c), before)
        self.docker("exec", c, "rm", "/hang")
        after = self.wait_for(lambda: (h := self.health(c))["FailingStreak"] == 3 and h, every=.02)
        self.assertEqual((after["Status"], after["Log"][-3:-1]), ("unhealthy", before["Log"][-2:]))

    def test_health_when_the_container_ends(self):
        """In the middle of a check, by itself, by `docker rm -f` and with a restart."""
        c = self.container("--name", "again", "--restart", "always", "--health-cmd", "sleep 7777", "--health-interval", "100ms", "--health-timeout", "9s", command=("sleep", "1"))
        self.wait_for(lambda: self.shown(c)["RestartCount"] >= 2)
        self.assertIn(self.health(c)["Status"], ("starting", "unhealthy"))
        self.docker("rm", "-f", c)
        self.assertEqual(self.docker("run", "--rm", "--health-cmd", "kill 1", "--health-interval", "200ms", "--stop-signal", "TERM", ALPINE, "sh", "-c", "trap 'echo bye; exit 4' TERM; while :; do sleep .05; done", code=4), "bye\n")
        if not MOBY:
            self.assertEqual(self.asleep(7777), 0)
            self.wait_for(lambda: self.groups() == [])


# The tests of the containers themselves have run already.
for name in dir(base.Containers):
    if name.startswith("test_") and name not in {**vars(Compose), **vars(Projects)}:
        setattr(Compose, name, None)

if __name__ == "__main__":
    unittest.main(verbosity=2)
