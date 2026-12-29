"""Boxcrane's own engine for containers, from the Mac, with the real `docker` command and Docker's API.

    DOCKER=/path/to/docker python3 engine/containers_test.py [-k NAME]

Needs Docker Hub. All tests share one workspace, which is made in a HOME of its own. TEST_HOME keeps it for the next run."""
import concurrent.futures
import hashlib
import http.client
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"
DOCKER = os.environ.get("DOCKER") or shutil.which("docker")
ALPINE, UBUNTU, NAME = "alpine:3.21", "ubuntu:24.04", "engine-test"

# Tries what leads out of a container, with system calls and not with tools that may be missing.
# One line for each: its name and what Linux said.
ESCAPE = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <stdio.h>
#include <time.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/syscall.h>
#include <unistd.h>
#define TRY(name, call) do { errno = 0; long r = (long)(call); printf("%s %s\n", name, r < 0 ? strerrorname_np(errno) : "OK"); fflush(stdout); } while (0)
static char stack[65536];
static int child(void *x) { return 0; }
int main(void) {
    char b[4096] = {0}; unsigned long args[11] = {0x10000000, 0, 0, 0, 17};
    TRY("mount", mount("tmpfs", "/mnt", "tmpfs", 0, 0)); TRY("umount", umount2("/etc/hosts", 2)); TRY("pivot_root", syscall(SYS_pivot_root, ".", "."));
    TRY("open_tree", syscall(SYS_open_tree, AT_FDCWD, "/", 1)); TRY("fsopen", syscall(SYS_fsopen, "tmpfs", 0));
    TRY("unshare_user", unshare(CLONE_NEWUSER)); TRY("unshare_mnt", unshare(CLONE_NEWNS)); TRY("setns", setns(0, 0));
    TRY("clone_user", clone(child, stack + 65536, CLONE_NEWUSER | 17, 0)); TRY("clone3", syscall(SYS_clone3, args, 88)); TRY("clone_plain", clone(child, stack + 65536, 17, 0));
    TRY("bpf", syscall(SYS_bpf, 0, b, 64)); TRY("perf", syscall(SYS_perf_event_open, b, 0, -1, -1, 0)); TRY("userfaultfd", syscall(SYS_userfaultfd, 1));
    TRY("io_uring", syscall(SYS_io_uring_setup, 8, b)); TRY("keyctl", syscall(SYS_keyctl, 0, -3, 1)); TRY("add_key", syscall(SYS_add_key, "user", "x", "y", 1, -3));
    TRY("init_module", syscall(SYS_init_module, b, 1, "")); TRY("kexec", syscall(SYS_kexec_load, 0, 0, 0, 0)); TRY("reboot", syscall(SYS_reboot, 0, 0, 0, 0));
    TRY("open_by_handle", syscall(SYS_open_by_handle_at, 3, b, 0)); TRY("syslog", syscall(SYS_syslog, 3, b, 100)); TRY("settime", syscall(SYS_clock_settime, 0, b)); TRY("sethostname", sethostname("x", 1));
    TRY("vsock", socket(40, SOCK_STREAM, 0)); TRY("vsock_high_bits", syscall(SYS_socket, 0x100000028UL, SOCK_STREAM, 0)); TRY("inet", socket(AF_INET, SOCK_STREAM, 0));
    TRY("mknod_disk", mknod("/tmp/disk", S_IFBLK | 0600, makedev(MAJOR, MINOR))); TRY("read_disk", open("/tmp/disk", O_RDONLY));
    TRY("mknod_mem", mknod("/tmp/mem", S_IFCHR | 0600, makedev(1, 1))); TRY("read_mem", open("/tmp/mem", O_RDONLY));
    TRY("null", open("/dev/null", O_RDWR)); TRY("write_sysctl", open("/proc/sys/kernel/core_pattern", O_WRONLY)); TRY("sysrq", open("/proc/sysrq-trigger", O_WRONLY));
    TRY("write_cgroup", open("/sys/fs/cgroup/cgroup.procs", O_WRONLY)); TRY("write_sysfs", open("/sys/kernel/mm/transparent_hugepage/enabled", O_WRONLY));
    TRY("init_exe", open("/proc/1/exe", O_WRONLY)); return 0;
}
"""


class Containers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kept = os.environ.get("TEST_HOME")
        if not kept:
            temp = tempfile.TemporaryDirectory(prefix="engine-test-", dir="/tmp")
            cls.addClassCleanup(temp.cleanup)
        cls.home = Path(kept or temp.name)
        cls.home.mkdir(exist_ok=True)
        cls.env = {"HOME": str(cls.home), "PATH": "/usr/bin:/bin", "BOXCRANE_DOCKER": "native", "BOXCRANE_NO_AUTO_INIT": "1", "BOXCRANE_VM": os.environ.get("BOXCRANE_VM", "")}
        if not cls.env["BOXCRANE_VM"]:
            del cls.env["BOXCRANE_VM"]
        cls.addClassCleanup(lambda: cls.machine("stop", check=False))
        cls.start()
        # What a run before this has left in a HOME that is kept.
        for c in cls.docker("ps", "-aq").split():
            cls.docker("rm", "-f", c)
        for image in (ALPINE, UBUNTU):
            if not cls.docker("images", "-q", image).strip():
                cls.docker("pull", "-q", image)

    @classmethod
    def machine(cls, verb, *args, check=True, data=None, **kw):
        p = subprocess.run([BOX, "machine", verb, NAME, *args], env=cls.env, input=data, capture_output=True, timeout=120, **kw)
        if check and p.returncode:
            raise AssertionError(f"{verb} {args}: {p.returncode} {p.stdout[-500:]} {p.stderr[-800:]}")
        return (p.stdout + (p.stderr if verb == "start" else b"")).decode(errors="replace")

    @classmethod
    def start(cls):
        said = cls.machine("start", "--cpus", "4", "--memory", "4096", "--docker")
        assert "boxcrane:" not in said, said
        cls.socket = str(cls.home / "Library/Application Support/boxcrane/machines" / NAME / "docker.sock")
        cls.cli = {"HOME": str(cls.home / "cli"), "PATH": "/usr/bin:/bin", "DOCKER_HOST": f"unix://{cls.socket}"}

    @classmethod
    def guest(cls, script, **kw):
        return cls.machine("exec", "--", "sudo", "bash", "-c", script, **kw)

    @classmethod
    def run_docker(cls, *args, data=None, timeout=60):
        return subprocess.run([DOCKER, *args], env=cls.cli, input=data if data is not None else b"", capture_output=True, timeout=timeout)

    @classmethod
    def docker(cls, *args, code=0, **kw):
        p = cls.run_docker(*args, **kw)
        if p.returncode != code:
            raise AssertionError(f"docker {args}: {p.returncode}, not {code}. {p.stdout[-800:]} {p.stderr[-800:]}")
        return p.stdout.decode(errors="replace")

    def api(self, method, path, body=None):
        c = http.client.HTTPConnection("docker", timeout=30)
        c.sock = socket.socket(socket.AF_UNIX)
        c.sock.connect(self.socket)
        c.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
        r = c.getresponse()
        text = r.read()
        c.close()
        return r.status, json.loads(text) if text[:1] in b"{[" and text else text

    def container(self, *args, image=ALPINE, command=("sleep", "9999")):
        c = self.docker("run", "-d", *args, image, *command).strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        return c

    # ---- What a container is

    def test_namespaces(self):
        """Every kind of namespace is new for each container, and never the one of a container before."""
        kinds = ["pid", "mnt", "uts", "ipc", "net", "cgroup"]
        look = "for k in pid mnt uts ipc net cgroup; do readlink /proc/self/ns/$k; done"
        host = self.guest(look).split()
        seen = {k: {h} for k, h in zip(kinds, host)}
        # The number of a namespace that is gone can be given out again. So these all run at once.
        for _ in range(12):
            c = self.container()
            for k, n in zip(kinds, self.docker("exec", c, "sh", "-c", look).split()):
                self.assertNotIn(n, seen[k], k)
                seen[k].add(n)

    def test_rights(self):
        status = "grep -E '^(Cap|NoNew|Seccomp:)' /proc/self/status"
        out = self.docker("run", "--rm", ALPINE, "sh", "-c", status)
        self.assertEqual(re.findall(r"Cap(?:Prm|Eff|Bnd):\s+(\w+)", out), ["00000000a80425fb"] * 3)
        self.assertEqual(re.findall(r"Cap(?:Inh|Amb):\s+(\w+)", out), ["0" * 16] * 2)
        self.assertRegex(out, r"NoNewPrivs:\s+1\nSeccomp:\s+2")
        out = self.docker("run", "--rm", "--cap-drop", "ALL", "--cap-add", "CHOWN", ALPINE, "sh", "-c", status)
        self.assertIn("CapEff:\t0000000000000001", out)
        out = self.docker("run", "--rm", "--user", "1000:1000", ALPINE, "sh", "-c", status + "; id")
        self.assertRegex(out, r"CapEff:\s+0{16}(.|\n)*CapBnd:\s+00000000a80425fb(.|\n)*uid=1000 gid=1000")
        c = self.container()
        self.assertRegex(self.docker("exec", c, "sh", "-c", status), r"CapEff:\s+00000000a80425fb(.|\n)*NoNewPrivs:\s+1\nSeccomp:\s+2")
        out = self.docker("run", "--rm", "--privileged", ALPINE, "sh", "-c", status)
        self.assertRegex(out, r"CapEff:\s+000001ffffffffff(.|\n)*Seccomp:\s+0")

    def test_escape(self):
        major, minor = self.guest("stat -Lc '%t %T' /dev/vda").split()
        self.guest(f"cat > /root/escape.c && gcc -static -w -DMAJOR={int(major, 16)} -DMINOR={int(minor, 16)} -o /root/escape /root/escape.c", data=ESCAPE.encode())
        for how in ("run", "exec"):
            if how == "run":
                out = self.docker("run", "--rm", "-v", "/root/escape:/escape:ro", ALPINE, "/escape")
            else:
                c = self.container("-v", "/root/escape:/escape:ro")
                out = self.docker("exec", c, "/escape")
            got = dict(line.split() for line in out.splitlines())
            for name in ("clone_plain", "inet", "null", "mknod_disk", "mknod_mem"):
                self.assertEqual(got.pop(name), "OK", (how, name))
            self.assertEqual({got.pop("vsock"), got.pop("vsock_high_bits")}, {"EAFNOSUPPORT"}, how)
            self.assertEqual(got.pop("clone3"), "ENOSYS", how)
            # Our kernel has no sysrq.
            self.assertIn(got.pop("sysrq"), ("EROFS", "ENOENT"), how)
            for name in ("write_sysctl", "write_cgroup", "write_sysfs"):
                self.assertEqual(got.pop(name), "EROFS", (how, name))
            self.assertIn(got.pop("init_exe"), ("ETXTBSY", "EACCES"), how)
            self.assertEqual(set(got.values()), {"EPERM"}, (how, got))

    def test_nothing_of_the_workspace_shows(self):
        out = self.docker("run", "--rm", ALPINE, "sh", "-c", "ls /proc/self/fd | wc -l; ls -d /proc/[0-9]* | wc -l; cat /proc/self/cgroup; cat /proc/kcore | wc -c; cat /proc/keys | wc -c; ls /sys/firmware | wc -l; mount | grep -c '/dev/vda'; ls /run/boxcrane 2>&1 | wc -l")
        fds, processes, group, *hidden = out.split()
        self.assertEqual(int(fds), 4)  # three, and the folder that ls reads
        self.assertLessEqual(int(processes), 4)
        self.assertEqual(group, "0::/")
        self.assertEqual(hidden, ["0", "0", "0", "0", "1"])

    def test_containers_do_not_see_each_other(self):
        a, b = self.container("--name", "one-a"), self.container("--name", "one-b")
        self.docker("exec", a, "sh", "-c", "echo secret > /tmp/x; echo secret > /dev/shm/x; hostname")
        self.docker("exec", b, "sh", "-c", "test ! -e /tmp/x && test ! -e /dev/shm/x")
        ip = {self.docker("exec", c, "hostname", "-i").strip() for c in (a, b)}
        self.assertEqual(len(ip), 2)

    # ---- What Docker's users expect

    def test_exit_codes_and_streams(self):
        for code in (0, 1, 42, 255):
            self.docker("run", "--rm", ALPINE, "sh", "-c", f"exit {code}", code=code)
        p = self.run_docker("run", "--rm", ALPINE, "sh", "-c", "echo out; echo err >&2; exit 9")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (9, b"out\n", b"err\n"))
        c = self.container()
        self.docker("kill", c)
        self.assertEqual(self.docker("wait", c), "137\n")
        self.assertIn(b"executable file not found", self.run_docker("run", "--rm", ALPINE, "nope").stderr)
        self.docker("run", "--rm", ALPINE, "nope", code=127)
        self.docker("run", "--rm", ALPINE, "/etc/passwd", code=126)
        c = self.container()
        self.docker("exec", c, "sh", "-c", "exit 7", code=7)
        self.docker("exec", c, "nope", code=127)
        self.assertEqual(self.docker("ps", "-aq", "--filter", "status=created"), "")

    def test_input(self):
        data = os.urandom(20_000_000)
        want = hashlib.sha256(data).hexdigest()
        self.assertEqual(self.docker("run", "-i", "--rm", ALPINE, "sha256sum", data=data).split()[0], want)
        p = self.run_docker("run", "-i", "--rm", ALPINE, "cat", data=data)
        self.assertEqual(hashlib.sha256(p.stdout).hexdigest(), want)
        c = self.container()
        p = self.run_docker("exec", "-i", c, "cat", data=data)
        self.assertEqual(hashlib.sha256(p.stdout).hexdigest(), want)
        # The program ends without reading.
        self.assertEqual(self.run_docker("run", "-i", "--rm", ALPINE, "true", data=data).returncode, 0)

    def terminal(self, *args, keys, until):
        """Runs docker in a terminal, types, and returns what it shows."""
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(DOCKER, [DOCKER, *args], {**self.cli, "TERM": "xterm"})
        out, end = b"", time.time() + 20
        try:
            while until not in out and time.time() < end:
                if select.select([fd], [], [], .3)[0]:
                    try:
                        out += os.read(fd, 65536)
                    except OSError:
                        break
                elif keys:
                    os.write(fd, keys.pop(0))
        finally:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            os.close(fd)
        return out

    def test_terminal(self):
        # Killed with its terminal still open, `docker` leaves the container running, here as everywhere.
        self.addCleanup(self.run_docker, "rm", "-f", "shell")
        out = self.terminal("run", "-it", "--rm", "--name", "shell", ALPINE, "sh", keys=[b"tty; stty size; echo $((40+2))\r"], until=b"42")
        self.assertIn(b"/dev/pts/0", out)
        self.assertIn(b"42", out)
        c = self.container()
        self.assertIn(b"pts", self.terminal("exec", "-it", c, "sh", keys=[b"tty; echo $((40+2))\r"], until=b"42"))

    def test_network(self):
        self.assertIn("<", self.docker("run", "--rm", ALPINE, "wget", "-qO-", "-T", "10", "http://example.com"))
        self.assertEqual(self.docker("run", "--rm", "--network", "none", ALPINE, "sh", "-c", "ls /sys/class/net; ip -4 -o addr").split()[:1], ["lo"])
        self.assertIn("eth0", self.docker("run", "--rm", "--network", "host", ALPINE, "ls", "/sys/class/net"))
        c = self.container("--name", "server", command=("nc", "-lk", "-p", "80", "-e", "echo", "hello"))
        ip = json.loads(self.docker("inspect", c))[0]["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
        self.assertEqual(self.docker("run", "--rm", ALPINE, "nc", "-w", "3", ip, "80"), "hello\n")
        self.assertIn("1.2.3.4\tthere", self.docker("run", "--rm", "--add-host", "there:1.2.3.4", ALPINE, "cat", "/etc/hosts"))

    def test_files(self):
        self.guest("mkdir -p /srv/share && echo there > /srv/share/file")
        self.assertEqual(self.docker("run", "--rm", "-v", "/srv/share:/data", ALPINE, "sh", "-c", "cat /data/file; echo new > /data/made"), "there\n")
        self.assertEqual(self.guest("cat /srv/share/made"), "new\n")
        p = self.run_docker("run", "--rm", "-v", "/srv/share:/data:ro", ALPINE, "touch", "/data/no")
        self.assertIn(b"Read-only", p.stderr)
        self.assertIn(b"Read-only", self.run_docker("run", "--rm", "--read-only", ALPINE, "touch", "/no").stderr)
        self.docker("run", "--rm", "--read-only", "--tmpfs", "/scratch", ALPINE, "touch", "/scratch/yes")
        self.assertEqual(self.docker("run", "--rm", "-w", "/new/place", ALPINE, "pwd"), "/new/place\n")

    def test_limits(self):
        self.docker("run", "--rm", "--memory", "32m", "--memory-swap", "32m", ALPINE, "sh", "-c", "tail /dev/zero", code=137)
        out = self.docker("run", "--rm", "--memory", "64m", "--cpus", "1.5", "--pids-limit", "40", ALPINE, "sh", "-c", "cd /sys/fs/cgroup; cat memory.max cpu.max pids.max")
        self.assertEqual(out.split(), ["67108864", "150000", "100000", "40"])

    def test_stop(self):
        """A program that cannot hear the signal is not waited for. One that can has its time."""
        c = self.container()
        t = time.time()
        self.docker("stop", c)
        self.assertLess(time.time() - t, 2)
        c = self.container(command=("sh", "-c", "trap 'sleep 1; echo saved; exit 3' TERM; while :; do sleep .1; done"))
        time.sleep(.3)
        self.docker("stop", c)
        self.assertEqual(self.docker("logs", c), "saved\n")
        self.assertEqual(json.loads(self.docker("inspect", c))[0]["State"]["ExitCode"], 3)
        c = self.container(command=("sh", "-c", "trap '' TERM; while :; do sleep .1; done"))
        time.sleep(.3)
        t = time.time()
        self.docker("stop", "-t", "1", c)
        self.assertTrue(.9 < time.time() - t < 4)
        self.assertEqual(json.loads(self.docker("inspect", c))[0]["State"]["ExitCode"], 137)

    def test_life(self):
        self.docker("create", "--name", "life", ALPINE, "sh", "-c", "cat /made 2>/dev/null; echo run >> /made")
        self.addCleanup(self.run_docker, "rm", "-f", "life")
        self.assertIn("in use", self.run_docker("create", "--name", "life", ALPINE, "true").stderr.decode())
        # Longer than a sandbox waits for its start.
        time.sleep(2.5)
        self.assertEqual(self.docker("start", "-a", "life"), "")
        self.assertEqual(self.docker("start", "-a", "life"), "run\n")
        self.assertEqual(self.docker("logs", "life"), "run\n")
        self.assertIn("Exited (0)", self.docker("ps", "-a", "--filter", "name=life"))
        c = self.container("--name", "again")
        self.docker("rm", c, code=1)
        self.docker("restart", c)
        self.docker("rename", "again", "other")
        self.assertIn("other", self.docker("ps"))
        self.docker("rm", "-f", "other")
        self.docker("inspect", "other", code=1)

    def test_what_is_missing_says_so(self):
        for args in (["-p", "80:80"], ["--restart", "always"], ["-v", "name:/data"], ["--pid", "host"]):
            p = self.run_docker("run", *args, ALPINE, "true")
            self.assertNotEqual(p.returncode, 0, args)
            self.assertRegex(p.stderr.decode(), "yet|does not know|not have", args)
        self.assertEqual(self.docker("ps", "-aq"), "")

    def test_nonsense(self):
        """Whatever a client sends, the engine answers, and goes on."""
        for text in (b"\r\n\r\n", b"GET\r\n\r\n", b"POST /v1.44/containers/create HTTP/1.1\r\nContent-Length: 5\r\n\r\n{{{{{", b"POST /containers/create HTTP/1.1\r\nContent-Length: 2\r\n\r\n[]", b"GET /containers/%00%ff/json HTTP/1.1\r\n\r\n",
                     b"A" * 100_000, b"POST /exec//start HTTP/1.1\r\nContent-Length: 0\r\n\r\n", b"GET /images/%2e%2e/json HTTP/1.1\r\n\r\n", b"POST /containers/create HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nffffffff\r\n"):
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(5)
            s.connect(self.socket)
            try:
                s.sendall(text)
                s.shutdown(socket.SHUT_WR)
                while s.recv(4096):
                    pass
            except (BrokenPipeError, ConnectionResetError, OSError) as e:
                self.assertNotIsInstance(e, TimeoutError, text[:60])
            s.close()
        for body in ({}, {"Image": 5}, {"Image": ALPINE, "Cmd": [1]}, {"Image": ALPINE, "Cmd": ["a\0b"]}, {"Image": ALPINE, "Env": ["X=" + "y" * 3_000_000], "Cmd": ["true"]}, {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"Binds": ["/:/"]}}):
            self.assertGreaterEqual(self.api("POST", "/v1.44/containers/create", body)[0], 400, str(body)[:80])
        self.docker("run", "--rm", ALPINE, "true")

    def test_long_environment(self):
        big = "z" * 300_000
        self.docker("run", "--rm", "-e", "BIG=" + big[:100_000], "-e", "BIG2=" + big[:100_000], ALPINE, "sh", "-c", "test ${#BIG} = 100000 && test ${#BIG2} = 100000")

    # ---- What a review has found

    def raw(self, *requests):
        """Several requests in one go on one connection. All that comes back."""
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(self.socket)
            s.sendall("".join(f"{r} HTTP/1.1\r\nHost: d\r\nContent-Length: 0\r\n\r\n" for r in requests).encode())
            s.shutdown(socket.SHUT_WR)
            out = b""
            while data := s.recv(65536):
                out += data
        return re.findall(rb"HTTP/1.1 (\d+)", out)

    def test_requests_that_come_too_early(self):
        """The next request on a connection can take away what the one before it is still working on."""
        for args in (["--rm"], []):
            c = self.docker("run", "-d", *args, ALPINE, "sleep", "999").strip()
            self.assertEqual(self.raw(f"POST /containers/{c}/stop?t=0", f"DELETE /containers/{c}", "GET /_ping")[::2], [b"204", b"200"])
            self.docker("inspect", c, code=1)
        c = self.docker("run", "-d", "--rm", ALPINE, "sleep", "999").strip()
        self.assertEqual(self.raw(f"DELETE /containers/{c}?force=1", f"DELETE /containers/{c}", f"POST /containers/{c}/start", "GET /_ping"), [b"204", b"404", b"404", b"200"])
        c = self.docker("create", ALPINE, "true").strip()
        self.assertEqual(self.raw(f"POST /containers/{c}/start", f"POST /containers/{c}/wait", f"DELETE /containers/{c}", "GET /_ping"), [b"204", b"200", b"204", b"200"])
        self.docker("inspect", c, code=1)

    def test_numbers_that_are_too_large(self):
        for n in (30_000_000_000, 2**63 - 1, -5, -(2**62)):
            c = self.docker("run", "-d", "--stop-timeout", str(n) if abs(n) < 2**31 else "1", ALPINE, "sh", "-c", "trap 'exit 5' TERM; while :; do sleep .05; done").strip()
            time.sleep(.2)
            self.assertEqual(self.raw(f"POST /containers/{c}/stop?t={n}"), [b"204"], n)
            self.docker("rm", c)
        for path in ("/containers/json?limit=99999999999999999999", "/containers/x/logs?tail=99999999999999999999", "/exec/x/resize?h=99999999999&w=-1"):
            self.assertEqual(len(self.raw("GET " + path)), 1)
        big = 2**63 - 1
        for host in ({"Memory": big, "MemorySwap": big}, {"NanoCpus": big}, {"CpuShares": big}, {"PidsLimit": big}, {"ShmSize": big}, {"CpuQuota": big, "CpuPeriod": big}, {"Memory": big, "MemorySwap": -big}):
            status, answer = self.api("POST", "/v1.44/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {**host, "AutoRemove": True}})
            if status == 201:
                self.api("POST", f"/v1.44/containers/{answer['Id']}/start")
                self.run_docker("rm", "-f", answer["Id"])
                self.assertEqual(self.docker("ps", "-aq"), "", host)
        self.docker("run", "--rm", ALPINE, "true")

    def test_disks_that_were_mounted_later(self):
        """A folder of the workspace is the one of now, also right after the start, when a sandbox was there before."""
        self.machine("stop")
        self.start()
        self.guest("mkdir -p /mnt/late && mount -t tmpfs late /mnt/late && echo there > /mnt/late/file")
        self.assertEqual(self.docker("run", "--rm", "-v", "/mnt/late:/data", ALPINE, "sh", "-c", "cat /data/file; echo new > /data/made"), "there\n")
        self.assertEqual(self.guest("cat /mnt/late/made; umount /mnt/late; ls -A /mnt/late"), "new\n")

    def test_a_throwaway_that_starts_late_or_again(self):
        self.docker("create", "--rm", "--name", "late", ALPINE, "echo", "ran")
        time.sleep(2.5)
        self.assertEqual(self.docker("start", "-a", "late"), "ran\n")
        c = self.docker("run", "-d", "--rm", "--name", "twice", ALPINE, "sleep", "999").strip()
        self.docker("exec", c, "touch", "/made")
        self.docker("restart", c)
        self.docker("exec", c, "test", "-e", "/made")
        self.docker("rm", "-f", c)

    def test_a_container_with_groups_of_its_own(self):
        c = self.container("--privileged", command=("sh", "-c", "cd /sys/fs/cgroup; mkdir init; echo 1 > init/cgroup.procs; echo +memory > cgroup.subtree_control; exec sleep 9999"))
        time.sleep(.3)
        self.assertEqual(self.docker("exec", c, "echo", "in"), "in\n")
        self.docker("restart", c)
        self.docker("rm", "-f", c)
        time.sleep(.5)
        self.assertEqual(self.guest(f"ls -d /sys/fs/cgroup/docker/{c} 2>/dev/null || echo gone"), "gone\n")

    def test_a_command_runs_once(self):
        c = self.container()
        e = self.api("POST", f"/containers/{c}/exec", {"Cmd": ["sh", "-c", "echo x >> /count"], "AttachStdout": True})[1]["Id"]
        self.assertEqual([self.api("POST", f"/exec/{e}/start", {"Detach": False})[0] for _ in range(3)], [200, 409, 409])
        self.assertEqual(self.docker("exec", c, "cat", "/count"), "x\n")

    def test_a_long_log(self):
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "yes 0123456789012345678901234567890 | head -n 3000000; echo end").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.docker("wait", c)
        used = lambda: int(self.guest("grep VmRSS /proc/$(cat /run/boxcrane/engine.pid)/status").split()[1])
        before = used()
        p = subprocess.Popen([DOCKER, "logs", c], env=self.cli, stdout=subprocess.PIPE)
        time.sleep(.5)
        self.assertLess(used(), before + 20_000)
        t = time.time()
        self.docker("run", "--rm", ALPINE, "true")
        self.assertLess(time.time() - t, 1)
        self.assertEqual(len(p.stdout.read()), 3_000_000 * 32 + 4)
        self.assertEqual(p.wait(), 0)
        p.stdout.close()
        self.assertEqual(self.docker("logs", "--tail", "1", c)[-4:], "end\n")

    # ---- Many, and what they leave behind

    def left(self):
        """What a container could leave: cgroups, folders, cables, processes and open files of the engine."""
        return json.loads(self.guest("""python3 -c '
import glob, json, os
e = open("/run/boxcrane/engine.pid").read()
print(json.dumps({"groups": len(glob.glob("/sys/fs/cgroup/docker/*/")), "folders": len(os.listdir("/var/lib/boxcrane/docker/containers")),
 "cables": len(glob.glob("/sys/class/net/veth*")), "files": len(os.listdir(f"/proc/{e}/fd")), "mounts": open("/proc/self/mountinfo").read().count(chr(10))}))'"""))

    def test_nothing_is_left(self):
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(1)
        before = self.left()
        for network in ("bridge", "none"):
            with concurrent.futures.ThreadPoolExecutor(12) as pool:
                for code in pool.map(lambda i: self.run_docker("run", "--rm", "--network", network, ALPINE, "sh", "-c", f"exit {i % 5}").returncode - i % 5, range(60)):
                    self.assertEqual(code, 0)
        for _ in range(100):
            time.sleep(.1)
            after = self.left()
            if all(after[k] <= before[k] + 1 for k in before):
                return
        self.fail(f"before {before}, after {after}")

    def test_a_client_that_leaves(self):
        # Then the engine keeps as many sandboxes ready as afterwards.
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(1)
        before = self.left()
        for _ in range(10):
            p = subprocess.Popen([DOCKER, "run", "--rm", "-i", ALPINE, "cat"], env=self.cli, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            p.stdin.write(b"x\n")
            p.stdin.flush()
            self.assertEqual(p.stdout.readline(), b"x\n")
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
        # Its input has ended, so `cat` ends, and --rm removes the container.
        for _ in range(50):
            if not self.docker("ps", "-aq"):
                break
            time.sleep(.1)
        else:
            self.fail(self.docker("ps", "-a"))
        time.sleep(1)
        self.assertLessEqual(self.left()["files"], before["files"] + 12)

    def test_a_slow_reader_holds_up_nobody(self):
        p = subprocess.Popen([DOCKER, "run", "--rm", "--name", "loud", ALPINE, "sh", "-c", "yes | head -c 60000000; echo done"], env=self.cli, stdout=subprocess.PIPE)
        self.addCleanup(self.run_docker, "rm", "-f", "loud")
        time.sleep(1)
        t = time.time()
        self.docker("run", "--rm", ALPINE, "true")
        self.assertLess(time.time() - t, 2)
        self.assertEqual(len(p.stdout.read()), 60_000_005)
        self.assertEqual(p.wait(20), 0)
        p.stdout.close()

    def test_workspace_restart(self):
        self.docker("run", "--name", "kept", ALPINE, "sh", "-c", "echo data > /file")
        self.addCleanup(self.run_docker, "rm", "-f", "kept")
        self.docker("run", "-d", "--rm", ALPINE, "sleep", "999")
        t = time.time()
        self.machine("stop")
        self.assertLess(time.time() - t, 5)
        with socket.socket(socket.AF_UNIX) as s:
            self.assertNotEqual(s.connect_ex(self.socket), 0)
        self.start()
        self.assertEqual(self.docker("ps", "-a", "--format", "{{.Names}}").split(), ["kept"])
        # The same engine for programs in the workspace, for whoever is in the group docker.
        self.assertEqual(self.machine("exec", "--", "docker", "ps", "-a", "--format", "{{.Names}}").split(), ["kept"])
        self.assertIn(ALPINE, self.docker("images", "--format", "{{.Repository}}:{{.Tag}}"))
        self.docker("start", "kept")
        self.docker("rm", "-f", "kept")


if __name__ == "__main__":
    if not DOCKER:
        raise SystemExit("needs a docker command, see DOCKER")
    # Whoever ends this must not leave the workspace running: a VM keeps one of macOS's network interfaces.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("ended by SIGTERM")))
    unittest.main(verbosity=2)
