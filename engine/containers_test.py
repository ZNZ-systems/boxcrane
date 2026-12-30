"""Boxcrane's own engine for containers, from the Mac, with the real `docker` command and Docker's API.

    DOCKER=/path/to/docker python3 engine/containers_test.py [-k NAME]

Needs Docker Hub. All tests share one workspace, which is made in a HOME of its own. TEST_HOME keeps it for the next run."""
import concurrent.futures
import contextlib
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
import threading
import time
import unittest

from containers_test_more import More

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"
DOCKER = os.environ.get("DOCKER") or shutil.which("docker")
ALPINE, UBUNTU, NAME = "alpine:3.21", "ubuntu:24.04", "engine-test"
# In a VM of Apple's, 24 clients can talk to Docker at once, and `docker run` is up to three of them.
APPLE = os.environ.get("BOXCRANE_VM") == "vz"
AT_ONCE = 7 if APPLE else 12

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
#include <sys/prctl.h>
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
    printf("user %d\nno_new_privs %d\n", geteuid(), prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0));
    TRY("mount", mount("tmpfs", "/mnt", "tmpfs", 0, 0)); TRY("umount", umount2("/etc/hosts", 2)); TRY("pivot_root", syscall(SYS_pivot_root, ".", "."));
    TRY("open_tree", syscall(SYS_open_tree, AT_FDCWD, "/", 1)); TRY("fsopen", syscall(SYS_fsopen, "tmpfs", 0));
    TRY("unshare_user", unshare(CLONE_NEWUSER)); TRY("unshare_mnt", unshare(CLONE_NEWNS)); TRY("setns", setns(0, 0));
    TRY("clone_user", clone(child, stack + 65536, CLONE_NEWUSER | 17, 0)); TRY("clone3", syscall(SYS_clone3, args, 88)); TRY("clone_plain", clone(child, stack + 65536, 17, 0));
    TRY("bpf", syscall(SYS_bpf, 0, b, 64)); TRY("perf", syscall(SYS_perf_event_open, b, 0, -1, -1, 0)); TRY("userfaultfd", syscall(SYS_userfaultfd, 1));
    TRY("io_uring", syscall(SYS_io_uring_setup, 8, b)); TRY("keyctl", syscall(SYS_keyctl, 0, -3, 1)); TRY("add_key", syscall(SYS_add_key, "user", "x", "y", 1, -3));
    TRY("init_module", syscall(SYS_init_module, b, 1, "")); TRY("kexec", syscall(SYS_kexec_load, 0, 0, 0, 0)); TRY("reboot", syscall(SYS_reboot, 0, 0, 0, 0));
    TRY("open_by_handle", syscall(SYS_open_by_handle_at, 3, b, 0)); TRY("syslog", syscall(SYS_syslog, 3, b, 100)); TRY("settime", syscall(SYS_clock_settime, 0, b)); TRY("sethostname", sethostname("x", 1));
    TRY("vsock", socket(40, SOCK_STREAM, 0)); TRY("vsock_high_bits", syscall(SYS_socket, 0x100000028UL, SOCK_STREAM, 0)); TRY("inet", socket(AF_INET, SOCK_STREAM, 0));
    unlink("/tmp/disk"); unlink("/tmp/mem"); TRY("mknod_disk", mknod("/tmp/disk", S_IFBLK | 0600, makedev(MAJOR, MINOR))); TRY("read_disk", open("/tmp/disk", O_RDONLY));
    TRY("mknod_mem", mknod("/tmp/mem", S_IFCHR | 0600, makedev(1, 1))); TRY("read_mem", open("/tmp/mem", O_RDONLY));
    TRY("null", open("/dev/null", O_RDWR)); TRY("write_sysctl", open("/proc/sys/kernel/core_pattern", O_WRONLY)); TRY("sysrq", open("/proc/sysrq-trigger", O_WRONLY));
    TRY("write_cgroup", open("/sys/fs/cgroup/cgroup.procs", O_WRONLY)); TRY("write_sysfs", open("/sys/kernel/mm/transparent_hugepage/enabled", O_WRONLY));
    TRY("init_exe", open("/proc/1/exe", O_WRONLY)); unlink("/tmp/disk"); unlink("/tmp/mem"); return 0;
}
"""

# A registry for images with oddities, below http://localhost:5998. Each has two files, /busybox and /name.
REGISTRY = r"""
import gzip, hashlib, http.server, io, json, tarfile, threading, time
def digest(b): return "sha256:" + hashlib.sha256(b).hexdigest()
blobs, manifests, contents = {}, {}, {}
def layer(how=gzip.compress, **files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        for name, data in files.items():
            i = tarfile.TarInfo(name); i.size = len(data); i.mode = 0o755; t.addfile(i, io.BytesIO(data))
    b = how(out.getvalue()); contents[b] = digest(out.getvalue()); return b
def config_of(layers): return json.dumps({"architecture": "arm64", "os": "linux", "config": {"Env": ["A=1"]}, "rootfs": {"type": "layers", "diff_ids": [contents[b] for b in layers]}}, indent=2).encode() + b"\n"
base, empty = layer(busybox=open("/opt/boxcrane/busybox", "rb").read()), layer()
def image(name, layers, config=None, size=None):
    if config is None: config = config_of(layers)
    for b in [config, *layers]: blobs[digest(b)] = b
    manifests[name] = json.dumps({"schemaVersion": 2, "config": {"digest": digest(config), "size": len(config)}, "layers": [{"digest": digest(b), "size": len(b) if size is None else size} for b in layers]}, indent=1).encode()
image("twice", [base, empty, layer(name=b"twice"), empty, empty])
image("plain", [base, layer(bytes, name=b"plain")])
for k in range(4): image(f"shared{k}", [base, layer(name=b"shared%d" % k)])
image("negative", [base, layer(name=b"negative")], size=-9223372036854775807)
image("large", [base], config=b'{"config":{},"x":"' + b"a" * 6_000_000 + b'"}')
image("nonsense", [base], config=b"this is no JSON\n")
image("many", [layer(**{f"n{k}": b"x"}) for k in range(140)])
# The configuration of another image, which is what an image is known by, with other layers, or with none that it names.
image("impostor", [base, layer(name=b"impostor")], config=config_of([base, layer(name=b"shared3")]))
image("nameless", [base], config=b'{"config":{}}')
contents[b"x"] = "sha256:" + "0" * 64; image("lost", [base, b"x"]); del blobs[digest(b"x")]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        part = self.path.split("/")
        found = manifests.get(part[3]) if part[4:5] == ["manifests"] else blobs.get(part[-1])
        # So that several downloads of one image are under way at once.
        if found and len(found) > 100000: time.sleep(.3)
        self.send_response(200 if found else 404); self.send_header("Content-Length", str(len(found or b""))); self.end_headers(); self.wfile.write(found or b"")
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer.handle_error = lambda *a: None  # whoever hangs up may do so
s = http.server.ThreadingHTTPServer(("127.0.0.1", 5998), Handler); print("ready", flush=True); s.serve_forever()
"""

# What a container with CAP_SYS_PTRACE can do to a command that is just being started in it. It stops every new
# process and says what it has: its rights, its open files, where its program is, and which of the given words are in
# its memory. With "forge" it also takes the sockets of the process and says things to the engine through them.
SPY = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
static char b[1 << 20];
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static char *slurp(int pid, const char *what) {
    char path[64]; sprintf(path, "/proc/%d/%s", pid, what); int fd = open(path, O_RDONLY); long n = 0, r;
    if (fd >= 0) { while ((r = read(fd, b + n, sizeof b - 1 - n)) > 0) n += r; close(fd); }
    b[n] = 0; return b;
}
static void forge(int pid) {
    int whom = syscall(SYS_pidfd_open, pid, 0), sockets = 0, pipes = 0, filled = 0; static char junk[60000];
    memset(junk, 'x', sizeof junk);
    for (int i = 0; i < 32; i++) {
        int fd = syscall(SYS_pidfd_getfd, whom, i, 0), kind = 0; socklen_t size = 4;
        if (fd < 0) continue;
        if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &kind, &size) == 0) sockets++;
        else if ((fcntl(fd, F_GETFL) & O_ACCMODE) == O_WRONLY) {
            char line[64]; pipes++; fcntl(fd, F_SETFL, O_NONBLOCK);
            // That this is another process, or a mistake, or so much that nobody can want to read it.
            if (pid % 3 == 0) for (int k = 0; k < 64; k++) write(fd, line, sprintf(line, "P%d\n", k));
            if (pid % 3 == 1) write(fd, "nonsense P1 \0 P-1\nP99999999999999999999\n", 41);
            if (pid % 3 == 2) for (int k = 0; k < 20; k++) write(fd, junk, sizeof junk);
        } else {
            // Its other end, so that whoever wants to say something there finds it full. Stays open.
            char path[64]; sprintf(path, "/proc/%d/fd/%d", pid, i); int end = open(path, O_WRONLY | O_NONBLOCK);
            if (end >= 0) { filled++; for (int k = 0; k < 20; k++) write(end, junk, sizeof junk); }
        }
        close(fd);
    }
    printf(" sockets=%d pipes=%d filled=%d", sockets, pipes, filled); close(whom);
}
int main(int argc, char **argv) {
    int last = getpid(); double end = now() + atof(argv[2]); signal(SIGPIPE, SIG_IGN); puts("ready"); fflush(stdout);
    while (now() < end) {
        int pid = 0;
        for (int i = 1; i < 6; i++) if (kill(last + i, 0) == 0 || errno == EPERM) { pid = last + i; break; }
        if (!pid) continue;
        last = pid;
        if (ptrace(PTRACE_SEIZE, pid, 0, 0) < 0) { printf("pid=%d lost=%s\n", pid, strerrorname_np(errno)); continue; }
        ptrace(PTRACE_INTERRUPT, pid, 0, 0); int status; waitpid(pid, &status, __WALL);
        printf("pid=%d", pid);
        for (char *l = strtok(slurp(pid, "status"), "\n"); l; l = strtok(0, "\n"))
            if (!strncmp(l, "Name", 4) || !strncmp(l, "Cap", 3) || !strncmp(l, "Seccomp:", 8) || !strncmp(l, "Sig", 3) || !strncmp(l, "NoNew", 5)) { char *v = strchr(l, ':'); *v = 0; printf(" %s=%s", l, v + 2); }
        for (int i = 0; i < 1024; i++) { char path[64], to[256]; sprintf(path, "/proc/%d/fd/%d", pid, i); long n = readlink(path, to, 255); if (n > 0) { to[n] = 0; printf(" fd%d=%s", i, to); } }
        char *maps = strdup(slurp(pid, "maps")), *stack = strstr(maps, "[stack]"); while (stack && stack > maps && stack[-1] != '\n') stack--; printf(" stack=%.12s", stack ? stack : "");
        char path[64]; sprintf(path, "/proc/%d/mem", pid); int mem = open(path, O_RDONLY), found[8] = {0};
        for (char *l = strtok(maps, "\n"); l; l = strtok(0, "\n")) {
            unsigned long from, to; if (sscanf(l, "%lx-%lx rw", &from, &to) != 2 || !strstr(l, " rw")) continue;
            // In steps that overlap, so that no word is cut.
            for (unsigned long at = from; at < to; at += sizeof b - 256) { long n = pread(mem, b, to - at < sizeof b ? to - at : sizeof b, at); for (int k = 3; k < argc && n > 0; k++) if (memmem(b, n, argv[k], strlen(argv[k]))) found[k - 3]++; }
        }
        for (int k = 3; k < argc; k++) printf(" word%d=%d", k - 3, found[k - 3]);
        close(mem); free(maps);
        if (!strcmp(argv[1], "forge")) forge(pid);
        puts(""); fflush(stdout); ptrace(PTRACE_DETACH, pid, 0, 0);
    }
    return 0;
}
"""


class Containers(More, unittest.TestCase):
    DOCKER, NAME, APPLE = DOCKER, NAME, APPLE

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
        # In the end there are only these two again, whatever the tests have made. Runs before the stop, see above.
        cls.docker("image", "prune", "-f")
        cls.addClassCleanup(lambda: print("images left behind:", [x for x in cls.run_docker("images", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}").stdout.decode().splitlines() if x.split()[0] not in (ALPINE, UBUNTU)], file=__import__("sys").stderr))

    @classmethod
    def machine_command(cls, verb):
        return [BOX, "machine", verb, NAME]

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
        self.assertRegex(out, r"NoNewPrivs:\s+0\nSeccomp:\s+2")
        out = self.docker("run", "--rm", "--cap-drop", "ALL", "--cap-add", "CHOWN", ALPINE, "sh", "-c", status)
        self.assertIn("CapEff:\t0000000000000001", out)
        out = self.docker("run", "--rm", "--user", "1000:1000", ALPINE, "sh", "-c", status + "; id")
        self.assertRegex(out, r"CapEff:\s+0{16}(.|\n)*CapBnd:\s+00000000a80425fb(.|\n)*uid=1000 gid=1000")
        c = self.container()
        self.assertRegex(self.docker("exec", c, "sh", "-c", status), r"CapEff:\s+00000000a80425fb(.|\n)*NoNewPrivs:\s+0\nSeccomp:\s+2")
        # Nothing of how the engine deals with signals, and with a lack of memory.
        look = ("cat", "/proc/self/status", "/proc/self/oom_score_adj")
        for out in (self.docker("exec", c, *look), self.docker("run", "--rm", ALPINE, *look)):
            self.assertEqual(re.findall(r"Sig(?:Ign|Blk):\s+(\w+)", out), ["0" * 16] * 2)
            self.assertEqual(out.split()[-1], "0")
        out = self.docker("run", "--rm", "--privileged", ALPINE, "sh", "-c", status)
        self.assertRegex(out, r"CapEff:\s+000001ffffffffff(.|\n)*Seccomp:\s+0")

    @classmethod
    def compile(cls, name, text, *options):
        cls.guest(f"cat > /root/{name}.c && gcc -static -w {' '.join(options)} -o /root/{name} /root/{name}.c", data=text.encode())
        return f"/root/{name}:/{name}:ro"

    def test_escape(self):
        """Nothing leads out, whether a program can get root by a file with the setuid bit, as with Docker, or not."""
        major, minor = self.guest("stat -Lc '%t %T' /dev/vda").split()
        program = self.compile("escape", ESCAPE, f"-DMAJOR={int(major, 16)}", f"-DMINOR={int(minor, 16)}")
        # As user 1000, by a copy that belongs to root and says so.
        raised = "cp /escape /tmp/e && chmod 4755 /tmp/e && exec setpriv --reuid 1000 --regid 1000 --clear-groups /tmp/e"
        for options, fixed in ((), 0), (("--security-opt", "no-new-privileges"), 1):
            c = self.container(*options, "-v", program, image=UBUNTU)
            for how, out in (("run", self.docker("run", "--rm", *options, "-v", program, UBUNTU, "/escape")), ("exec", self.docker("exec", c, "/escape")),
                             ("run setuid", self.docker("run", "--rm", *options, "-v", program, UBUNTU, "sh", "-c", raised)), ("exec setuid", self.docker("exec", c, "sh", "-c", raised))):
                how = (how, *options)
                got = dict(line.split() for line in out.splitlines())
                user = 1000 if fixed and "setuid" in how[0] else 0
                self.assertEqual((int(got.pop("no_new_privs")), int(got.pop("user"))), (fixed, user), how)
                for name in ("clone_plain", "inet", "null"):
                    self.assertEqual(got.pop(name), "OK", (how, name))
                for name in ("mknod_disk", "mknod_mem"):
                    self.assertEqual(got.pop(name), "EPERM" if user else "OK", (how, name))
                self.assertEqual({got.pop("vsock"), got.pop("vsock_high_bits")}, {"EAFNOSUPPORT"}, how)
                self.assertEqual(got.pop("clone3"), "ENOSYS", how)
                # Our kernel has no sysrq.
                self.assertIn(got.pop("sysrq"), ("EROFS", "ENOENT"), how)
                for name in ("write_sysctl", "write_cgroup", "write_sysfs"):
                    self.assertIn(got.pop(name), ("EROFS", "EACCES") if user else ("EROFS",), (how, name))
                self.assertIn(got.pop("init_exe"), ("ETXTBSY", "EACCES"), how)
                if user:
                    self.assertEqual({got.pop("read_disk"), got.pop("read_mem")}, {"ENOENT"}, how)
                self.assertEqual(set(got.values()), {"EPERM"}, (how, got))

    def test_setuid(self):
        look = "cp /usr/bin/id /tmp/id && chmod 4755 /tmp/id && setpriv --reuid 1000 --regid 1000 --clear-groups /tmp/id && grep NoNew /proc/self/status"
        self.assertRegex(self.docker("run", "--rm", UBUNTU, "sh", "-c", look), r"uid=1000\b.*euid=0\(root\)(.|\n)*NoNewPrivs:\s+0")
        for option in ("no-new-privileges", "no-new-privileges=true", "no-new-privileges:true"):
            out = self.docker("run", "--rm", "--security-opt", option, UBUNTU, "sh", "-c", look)
            self.assertNotIn("euid", out)
            self.assertRegex(out, r"uid=1000\b(.|\n)*NoNewPrivs:\s+1")
        # For a command in it, too, also for one that is otherwise free.
        c = self.container("--security-opt", "no-new-privileges", image=UBUNTU)
        self.assertNotIn("euid", self.docker("exec", c, "sh", "-c", look))

    def test_the_engine_as_a_file(self):
        """The first process with --init is the engine's own program. The container must not be able to change that."""
        before = self.guest("stat -Lc '%a %u %s %Z' /proc/1/exe")
        for options in ((), ("--cap-add", "ALL"), ("--privileged",)):
            out = self.docker("run", "--rm", "--init", *options, ALPINE, "sh", "-c", """
readlink /proc/1/exe | grep -c boxcrane; tr '\\0' ' ' </proc/1/cmdline; echo
chmod 4777 /proc/1/exe && echo CHANGED; chown 1000 /proc/1/exe && echo CHANGED; touch /proc/1/exe && echo CHANGED
echo x >>/proc/1/exe && echo CHANGED; mount -o remount,rw /proc/1/exe && echo CHANGED; mount -o remount,bind,rw /proc/1/exe && echo CHANGED; true""")
            self.assertIn("init look-after", out)
            self.assertNotIn("CHANGED", out, options)
        self.assertEqual(self.guest("stat -Lc '%a %u %s %Z' /proc/1/exe"), before)

    def test_the_first_moment_with_init(self):
        """The program begins while the first process of its container is still about to become what looks after it."""
        look = "for i in 0 1 2 3 4 5; do ls -l /proc/1/fd 2>/dev/null; done; cat /proc/1/cmdline"
        for _ in range(15):
            out = self.docker("run", "--rm", "--init", "--cap-add", "SYS_PTRACE", "--cpus", "0.1", ALPINE, "sh", "-c", look)
            self.assertIn("look-after", out)
            self.assertNotIn("socket", out)

    def processes(self):
        """The engine's processes by their names."""
        found = {}
        for line in self.guest("cd /proc; for p in [0-9]*; do read -r n <$p/comm && [[ $n == boxcrane-* && $(<$p/stat) != *') Z '* ]] && echo $n $p; done 2>/dev/null; true").splitlines():
            found[line.split()[0].removeprefix("boxcrane-")] = int(line.split()[1])
        return {k: found.get(k, 0) for k in ("keeper", "docker", "maker", "digger", "porter", "scribe", "logger")}

    def test_a_spy_at_the_start_of_a_command(self):
        """A container that may trace sees a command before that begins. It must have the rights of the container and
        know nothing else by then, and what is said in its name can only harm that container."""
        program = self.compile("spy", SPY)
        other = self.container("--name", "with-a-secret", "-e", "PASSWORD=another-secret-7391")
        self.docker("exec", "-e", "TOKEN=another-secret-7391", other, "true")
        spied = self.container("--cap-add", "SYS_PTRACE", "-v", program, image=UBUNTU)
        before = self.processes()
        files = self.left()["files"]
        caught = 0
        for mode in ("look", "forge"):
            spy = subprocess.Popen([DOCKER, "exec", spied, "/spy", mode, "6", "another-secret-7391", "with-a-secret", other[:20], "my-own-word"], env=self.cli, stdout=subprocess.PIPE, text=True)
            self.assertEqual(spy.stdout.readline(), "ready\n")
            end = time.time() + 4.5
            k = 0
            while time.time() < end:
                k += 1
                options = ("-t",) if k % 3 == 0 else ("-d",) if k % 3 == 1 else ()
                p = subprocess.Popen([DOCKER, "exec", *options, "-e", "MINE=my-own-word", spied, "true"], env=self.cli, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    code = p.wait(3)
                    if mode == "look":
                        self.assertIn(code, (0, 1) if "-t" in options else (0,))
                except subprocess.TimeoutExpired:
                    # A forged process that never ends. Only this client waits for it.
                    self.assertEqual(mode, "forge")
                    p.kill()
                    p.wait()
            out = spy.stdout.read()
            spy.stdout.close()
            self.assertEqual(spy.wait(20), 0)
            # Where things are in the engine's memory would help whoever wants to attack that.
            engine = [x[:12] for x in self.guest(f"grep -h stack /proc/{before['docker']}/maps /proc/{before['keeper']}/maps").split("\n")]
            for line in out.splitlines():
                seen = dict(x.split("=", 1) for x in line.split(" ") if "=" in x)
                if "boxcrane" not in seen.get("Name", ""):
                    continue
                caught += 1
                for caps in ("CapPrm", "CapEff", "CapBnd"):
                    self.assertEqual(int(seen[caps], 16) & ~(0xA80425FB | 1 << 19), 0, line)
                self.assertEqual(int(seen["CapInh"], 16) | int(seen["CapAmb"], 16), 0, line)
                self.assertEqual(seen["Seccomp"], "2", line)
                open_files = {k: v for k, v in seen.items() if re.fullmatch(r"fd\d+", k)}
                self.assertLessEqual(len(open_files), 10, line)
                for v in open_files.values():
                    # No socket: through that, somebody could send descriptors to the engine. A command without input opens
                    # the /dev/null of its container just before it begins. That of the workspace would have another name.
                    self.assertRegex(v, r"^(pipe:\[\d+\]|/dev/pts/\d+|/dev/null)$", line)
                self.assertEqual((seen["word0"], seen["word1"], seen["word2"]), ("0", "0", "0"), line)
                self.assertNotIn(seen["stack"], engine, line)
            self.assertIn("word3=1", out.replace("word3=2", "word3=1").replace("word3=3", "word3=1"), "it reads no memory")
            self.assertGreater(caught, 5, out)
        self.assertRegex(out, "sockets=0 pipes=[1-9] filled=[1-9]")
        self.assertNotRegex(out, "sockets=[1-9]")
        self.assertEqual(self.processes(), before)
        self.docker("exec", other, "true")
        self.docker("rm", "-f", spied)
        for _ in range(50):
            time.sleep(.1)
            if self.left()["files"] <= files + 4:
                return
        self.fail(f"open files: {files} before, {self.left()['files']} after")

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
        for args in (["-p", "80:80"], ["-v", "name:/data"], ["--pid", "host"]):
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

    def test_a_download_that_nobody_waits_for(self):
        """It ends with its client, and leaves nothing behind. Here from a registry that never answers."""
        silent = subprocess.Popen([*self.machine_command("exec"), "--", "python3", "-c", "import socket,time; s=socket.create_server(('127.0.0.1',5999)); print('ready',flush=True); a=s.accept(); time.sleep(99)"], env=self.env, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (silent.kill(), silent.wait(), silent.stdout.close()))
        self.assertEqual(silent.stdout.readline(), b"ready\n")
        before = self.processes()
        count = lambda: int(self.guest("ls -d /var/lib/boxcrane/docker/pull-* 2>/dev/null | wc -l; true")) + int(self.guest("pgrep -c -x 'boxcrane-errand|curl' || true"))
        p = subprocess.Popen([DOCKER, "pull", "127.0.0.1:5999/some/thing"], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if count() >= 3:
                break
            time.sleep(.05)
        self.assertGreaterEqual(count(), 3)
        p.kill()
        p.wait()
        for _ in range(50):
            if count() == 0:
                break
            time.sleep(.05)
        self.assertEqual(count(), 0)
        self.assertEqual(self.processes(), before)

    @contextlib.contextmanager
    def registry(self):
        self.guest("cat > /tmp/registry.py", data=REGISTRY.encode())
        p = subprocess.Popen([*self.machine_command("exec"), "--", "sudo", "python3", "/tmp/registry.py"], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        try:
            self.assertEqual(p.stdout.readline(), b"ready\n")
            yield "localhost:5998/test/"
        finally:
            self.guest("pkill -f /tmp/[r]egistry.py || true")
            p.wait()
            p.stdout.close()

    def stored(self):
        return self.guest("cd /var/lib/boxcrane/docker; ls layers | wc -l; ls sums | wc -l; ls | grep -c -e ^trash- -e ^pull- || true").split()

    def test_odd_images(self):
        before = self.stored()
        with self.registry() as at:
            for name in ("twice", "negative", "plain"):
                self.docker("pull", "-q", at + name)
                self.assertEqual(self.docker("run", "--rm", at + name, "/busybox", "cat", "/name"), name)
            for name, why in (("large", "Maximum file size"), ("nonsense", "configuration"), ("many", "max depth"), ("lost", "404"), ("nobody", "not found"),
                              ("impostor", "don't match"), ("nameless", "don't match")):
                p = self.run_docker("pull", at + name)
                self.assertNotEqual(p.returncode, 0, name)
                self.assertIn(why, p.stderr.decode() + p.stdout.decode())
            # All of these need the same layer, and none has it.
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                for p in pool.map(lambda k: self.run_docker("pull", "-q", f"{at}shared{k % 4}"), range(8)):
                    self.assertEqual(p.returncode, 0, p)
            for k in range(4):
                self.assertEqual(self.docker("run", "--rm", f"{at}shared{k}", "/busybox", "cat", "/name"), f"shared{k}")
            names = [at + x for x in ("twice", "negative", "plain", "shared0", "shared1", "shared2", "shared3")]
            # Whenever the engine ends, an image is whole or gone.
            for name in names[3:]:
                p = subprocess.Popen([DOCKER, "rmi", name], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.guest("pkill -KILL -x boxcrane-docker; pkill -KILL -x boxcrane-digger; true")
                p.wait(20)
                self.answers()
                if self.docker("images", "-q", name).strip():
                    self.assertEqual(self.docker("run", "--rm", name, "/busybox", "cat", "/name"), name[-7:])
            for name in names:
                self.run_docker("rmi", name)
        for _ in range(50):
            if self.stored() == before:
                return
            time.sleep(.1)
        self.assertEqual(self.stored(), before)

    def answers(self):
        for _ in range(200):
            if self.run_docker("version").returncode == 0:
                return
            time.sleep(.05)
        self.fail(self.guest("tail -n 5 /var/log/boxcrane-docker.log"))

    def test_large_requests_on_a_connection_that_was_used(self):
        for size in (60_000, 66_000, 70_000, 131_072, 200_000, 1_000_000, 4_000_000):
            for chunked in (False, True):
                with socket.socket(socket.AF_UNIX) as s:
                    s.settimeout(5)
                    s.connect(self.socket)
                    s.sendall(b"GET /_ping HTTP/1.1\r\nHost: d\r\n\r\n")
                    self.assertTrue(s.recv(1000).endswith(b"OK"))
                    time.sleep(.02)  # the engine sleeps by now
                    body = json.dumps({"Image": "nobody-has-this", "Labels": {"a": "b" * size}}).encode()
                    if chunked:
                        body = b"".join(b"%x\r\n%b\r\n" % (len(x), x) for x in [body[k:k + 5000] for k in range(0, len(body), 5000)]) + b"0\r\n\r\n"
                    s.sendall(b"POST /containers/create HTTP/1.1\r\nHost: d\r\n" + (b"Transfer-Encoding: chunked\r\n\r\n" if chunked else b"Content-Length: %d\r\n\r\n" % len(body)) + body)
                    self.assertIn(b"No such image", s.recv(1000), (size, chunked))

    def test_many_fields(self):
        """Work that grows with the square of what a client sends would hold up everybody for a minute."""
        t = time.time()
        more = {str(k): 0 for k in range(300_000)}
        self.assertEqual(self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "Again": 1, **more})[0], 501)
        self.assertEqual(self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {**more, "Again": 1}})[0], 501)
        self.assertEqual(self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"Tmpfs": {f"/{k}": "" for k in range(200_000)}, "Again": 1}})[0], 501)
        self.assertLess(time.time() - t, 5)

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

    def test_restart_and_stop_and_remove_at_once(self):
        """Whoever asks last is right, and everybody gets an answer."""
        late = ("sh", "-c", "trap 'sleep 1; exit 0' TERM; echo up; while :; do sleep .05; done")

        def begin(*args):
            return subprocess.Popen([DOCKER, *args], env=self.cli, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        for what, code, status in ((("restart", "busy"), 0, "running"), (("stop", "busy"), 1, "exited"), (("rm", "-f", "busy"), 1, "")):
            self.docker("run", "-d", "--name", "busy", ALPINE, *late)
            self.addCleanup(self.run_docker, "rm", "-f", "busy")
            time.sleep(.3)
            first = begin("restart", "busy")
            time.sleep(.3)
            second = begin(*what)
            for p, wanted in ((second, 0), (first, code)):
                out = p.communicate(timeout=10)
                self.assertEqual(p.returncode, wanted, (what, out))
            time.sleep(.3)
            self.assertEqual(self.run_docker("inspect", "-f", "{{.State.Status}}", "busy").stdout.decode().strip(), status, what)
            self.run_docker("rm", "-f", "busy")
        # Right at the start. Whatever comes first, it does not run in the end.
        self.docker("create", "--name", "busy", ALPINE, "sleep", "99")
        for k in range(60):
            codes = {}
            both = [threading.Thread(target=lambda: codes.update(start=self.api("POST", "/containers/busy/start")[0])),
                    threading.Thread(target=lambda: (time.sleep(k % 12 * .0001), codes.update(stop=self.api("POST", "/containers/busy/stop?t=5")[0])))]
            for t in both:
                t.start()
            for t in both:
                t.join()
            self.assertIn(codes["stop"], (204, 304))
            status = self.api("GET", "/containers/busy/json")[1]["State"]["Status"]
            # 304: it did not run yet. Then the start came after that.
            self.assertIn(status, ("exited",) if codes["stop"] == 204 else ("running", "created", "exited"), codes)
            self.api("POST", "/containers/busy/stop?t=0")
        self.docker("rm", "-f", "busy")
        # While what the last run has left is cleared away
        self.docker("run", "-d", "--name", "busy", ALPINE, "sleep", "99")
        for _ in range(15):
            self.docker("stop", "busy")
            all = [begin("start", "busy"), begin("restart", "busy"), begin("start", "busy")]
            for p in all:
                p.communicate(timeout=10)
            self.assertIn(0, [p.returncode for p in all])
            self.assertEqual(self.docker("exec", "busy", "echo", "here"), "here\n")

    def test_logs_of_a_container_that_is_gone(self):
        """Another one gets its place in the engine, and a slow reader of its log must not get to see that."""
        self.docker("run", "-d", "--name", "first", ALPINE, "sh", "-c", "yes first | head -c 30000000; sleep 99")
        self.addCleanup(self.run_docker, "rm", "-f", "first")
        for _ in range(100):
            if int(self.guest("cat /var/lib/boxcrane/docker/containers/*/log | wc -c")) >= 30_000_000:
                break
            time.sleep(.05)
        reader = subprocess.Popen([DOCKER, "logs", "-f", "first"], env=self.cli, stdout=subprocess.PIPE)
        reader.stdout.read(1000)
        self.docker("rm", "-f", "first")
        self.container("--name", "second", command=("sh", "-c", "while :; do echo second; sleep .01; done"))
        out = reader.stdout.read()
        self.assertEqual(reader.wait(20), 0)
        reader.stdout.close()
        self.assertNotIn(b"second", out)

    def test_a_terminal_from_the_first_moment(self):
        """What is typed, and how large the window is, also counts if it comes before the terminal is there."""
        c = self.container()
        for k in range(40):
            e = self.api("POST", f"/containers/{c}/exec", {"Cmd": ["sh"], "Tty": True, "AttachStdin": True, "AttachStdout": True})[1]["Id"]
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(10)
                s.connect(self.socket)
                self.assertEqual(self.api("POST", f"/exec/{e}/resize?h={k + 10}&w=77")[0], 200)
                s.sendall(f"POST /exec/{e}/start HTTP/1.1\r\nHost: d\r\nContent-Length: 14\r\n\r\n{{\"Tty\": true}} stty size; echo typed-$((k+{k})); exit\n".encode())
                out = b""
                while piece := s.recv(4096):
                    out += piece
            self.assertIn(f"typed-{k}".encode(), out)
            self.assertIn(f"{k + 10} 77".encode(), out)

    def test_exit_codes_of_many_commands(self):
        c = self.container()
        all = []
        for k in range(700):
            e = self.api("POST", f"/containers/{c}/exec", {"Cmd": ["sh", "-c", f"exit {k % 7}"]})[1]["Id"]
            self.api("POST", f"/exec/{e}/start", {"Detach": True})
            all.append(e)
        time.sleep(.5)
        for k, e in enumerate(all):
            status, found = self.api("GET", f"/exec/{e}/json")
            self.assertEqual((status, found.get("ExitCode"), found.get("Running")), (200, k % 7, False), k)

    def test_commands_that_find_no_memory(self):
        """Linux ends them before they begin. The engine has to notice, also if nobody ever starts them."""
        c = self.container("--memory", "8m")
        time.sleep(1)
        before = self.left()["files"]
        all = [self.api("POST", f"/containers/{c}/exec", {"Cmd": ["true"], "AttachStdout": True}) for _ in range(400)]
        # Linux can also end the first process of the container.
        self.assertLessEqual({status for status, _ in all}, {201, 409})
        for e in [found["Id"] for status, found in all if status == 201][::40]:
            # One that Linux has ended says why, and the others work.
            self.assertIn(self.api("POST", f"/exec/{e}/start", {"Detach": False})[0], (200, 400, 409))
        time.sleep(3)
        self.assertLessEqual(self.left()["files"], before + 24)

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
own = [p[:-5] for p in glob.glob("/proc/[0-9]*/comm") if open(p).read().strip() in ["boxcrane-" + n for n in ("keeper", "docker", "maker", "digger", "porter", "scribe", "logger")] and ") Z " not in open(p[:-4] + "stat").read()]
print(json.dumps({"groups": len(glob.glob("/sys/fs/cgroup/docker/*/")), "folders": len(os.listdir("/var/lib/boxcrane/docker/containers")), "cables": len(glob.glob("/sys/class/net/veth*")), "files": sum(len(os.listdir(p + "/fd")) for p in own), "processes": len(own), "mounts": open("/proc/self/mountinfo").read().count(chr(10))}))'"""))

    def test_nothing_is_left(self):
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(1)
        before = self.left()
        for network in ("bridge", "none"):
            with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
                for code in pool.map(lambda i: self.run_docker("run", "--rm", "--network", network, ALPINE, "sh", "-c", f"exit {i % 5}").returncode - i % 5, range(60)):
                    self.assertEqual(code, 0)
        for _ in range(100):
            time.sleep(.1)
            after = self.left()
            if all(after[k] <= before[k] + (12 if k == "files" else 1) for k in before):
                return
        self.fail(f"before {before}, after {after}")

    def test_container_removal_is_quick(self):
        """As the test of that name in machine_test.py: the end of a network must not hold anybody up."""
        def run(network):
            t = time.monotonic()
            self.docker("run", "--rm", "--network", network, ALPINE, "true")
            return time.monotonic() - t

        without, bridge = (min(t) for t in zip(*[(run("none"), run("bridge")) for _ in range(12)]))
        self.assertLess(bridge, 2.5 * without)
        self.assertLess(bridge, .1)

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
        self.assertLessEqual(self.left()["files"], before["files"] + 24)

    def test_requests_without_a_pause(self):
        """Many requests on one connection are all answered, in order, also if the client says at once that this was all.
        Whoever sends without end and reads nothing holds up nobody."""
        ask = b"".join(f"GET /containers/x{k}/json HTTP/1.1\r\n\r\n".encode() for k in range(5000))
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(self.socket)
            sender = threading.Thread(target=lambda: (s.sendall(ask), s.shutdown(socket.SHUT_WR)))
            sender.start()
            out = b""
            while piece := s.recv(1 << 20):
                out += piece
            sender.join()
        self.assertEqual([int(x) for x in re.findall(rb"No such container: x(\d+)", out)], list(range(5000)))
        ask = b"GET /info HTTP/1.1\r\n\r\n"
        deaf = {}
        for _ in range(20):
            s = socket.socket(socket.AF_UNIX)
            self.addCleanup(s.close)
            s.connect(self.socket)
            s.setblocking(False)
            deaf[s] = 0
        engine = self.processes()["docker"]
        for _ in range(30):
            for s, sent in deaf.items():
                try:
                    # It goes on where it had to stop.
                    deaf[s] = sent + s.send((ask * 20001)[sent % len(ask):])
                except BlockingIOError:
                    pass
            t = time.time()
            self.docker("version")
            self.assertLess(time.time() - t, .5)
        self.assertLess(int(self.guest(f"grep VmRSS /proc/{engine}/status").split()[1]), 60000)

    def test_whoever_no_longer_waits(self):
        c = self.container()
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(1)
        before = self.left()["files"]
        all = [subprocess.Popen([DOCKER, "wait", c], env=self.cli, stdout=subprocess.DEVNULL) for _ in range(20)]
        time.sleep(1)
        self.assertGreaterEqual(self.left()["files"], before + 16)
        for p in all:
            p.kill()
            p.wait()
        time.sleep(.5)
        self.assertLessEqual(self.left()["files"], before + 8)
        # Whoever only sends no more still gets the answer.
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(self.socket)
            s.sendall(f"POST /containers/{c}/wait HTTP/1.1\r\nHost: d\r\n\r\n".encode())
            s.shutdown(socket.SHUT_WR)
            time.sleep(.5)
            self.docker("kill", c)
            out = b""
            while piece := s.recv(4096):
                out += piece
        self.assertIn(b'{"StatusCode":137}', out)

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

    def test_a_reader_that_is_always_behind(self):
        """What it has taken needs no memory any more, although there is always something left."""
        engine = self.processes()["docker"]
        p = subprocess.Popen([DOCKER, "run", "--rm", ALPINE, "sh", "-c", "yes | head -c 400000000"], env=self.cli, stdout=subprocess.PIPE)
        most = n = 0
        while piece := os.read(p.stdout.fileno(), 1 << 20):
            n += len(piece)
            if n // 40_000_000 != (n - len(piece)) // 40_000_000:
                most = max(most, int(self.guest(f"grep VmRSS /proc/{engine}/status").split()[1]))
        self.assertEqual((n, p.wait(20)), (400_000_000, 0))
        p.stdout.close()
        self.assertLess(most, 40000)

    @unittest.skipUnless(APPLE, "only a VM of Apple's has so few places")
    def test_more_clients_than_places(self):
        """Some of them hear that there are too many, but nobody waits for ever."""
        all = [subprocess.Popen([DOCKER, "run", "--rm", ALPINE, "sleep", "4"], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) for _ in range(20)]
        ends = [(p.communicate(timeout=60)[1], p.returncode) for p in all]
        self.assertGreater(len([1 for _, code in ends if code == 0]), 4, ends)
        for said, code in ends:
            self.assertTrue(code == 0 or "talk to Docker in this workspace already" in said, said)
        self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "fine"), "fine\n")
        for c in self.docker("ps", "-aq", "--filter", "status=created").split():
            self.docker("rm", "-f", c)

    def test_output_without_end_holds_up_nobody(self):
        for k in range(3):
            # Not as the first process of the container: that one gets no signal from inside, and would go on for ever.
            self.docker("run", "-d", "--rm", "--name", f"endless{k}", ALPINE, "sh", "-c", "timeout 4 yes; true")
        time.sleep(.5)
        longest = 0
        for _ in range(20):
            t = time.time()
            self.docker("ps")
            longest = max(longest, time.time() - t)
        self.assertLess(longest, .5)
        time.sleep(4)
        for _ in range(100):
            if "endless" not in self.docker("ps", "-a"):
                break
            time.sleep(.1)
        self.assertNotIn("endless", self.docker("ps", "-a"))

    # ---- When a part of the engine ends

    def end(self, name, also=""):
        """Kills one of the engine's processes, and waits until there is an engine again."""
        old = self.processes()
        self.guest(f"kill -KILL {old[name]}{also}")
        for _ in range(200):
            now = self.processes()
            if all(now.values()) and now["docker"] != old["docker"] and self.run_docker("version").returncode == 0:
                self.assertEqual(now["keeper"] == old["keeper"], name != "keeper")
                return now
            time.sleep(.05)
        self.fail(f"{old}, {self.processes()}, {self.guest('tail -n 5 /var/log/boxcrane-docker.log')}")

    def test_containers_survive_the_engine(self):
        count = "i=0; while :; do echo line $i; i=$((i+1)); sleep .02; done"
        self.container("--name", "counts", command=("sh", "-c", count))
        self.container("--name", "echoes", "-i", command=("cat",))
        self.container("--name", "terminal", "-t", command=("sh", "-c", "trap 'echo bye; exit 5' TERM; while :; do sleep .05; done"))
        self.container("--name", "goes", "--rm", command=("sleep", "9999"))
        self.docker("create", "--name", "waits", ALPINE, "echo", "at last")
        self.addCleanup(self.run_docker, "rm", "-f", "waits")
        look = ("inspect", "-f", "{{.Id}} {{.State.Pid}} {{.State.StartedAt}} {{.NetworkSettings.Networks.bridge.IPAddress}}", "counts", "echoes", "terminal", "goes")
        before = self.docker(*look)
        for name in ("docker", "maker", "digger", "porter", "scribe", "logger", "docker"):
            self.end(name)
            # The same processes, not new ones.
            self.assertEqual(self.docker(*look), before, name)
            self.assertEqual(sorted(self.docker("ps", "--format", "{{.Names}}").split()), ["counts", "echoes", "goes", "terminal"])
            self.assertEqual(self.docker("exec", "counts", "echo", "still here"), "still here\n")
            self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "new"), "new\n")
        # What it has printed is all there, in order, and goes on.
        self.assertEqual(self.run_docker("exec", "counts", "ping", "-c1", "-W2", "172.17.0.1").returncode, 0)
        lines = [int(x.split()[1]) for x in self.docker("logs", "counts").splitlines()]
        self.assertEqual(lines, list(range(len(lines))))
        time.sleep(.3)
        self.assertGreater(len(self.docker("logs", "counts").splitlines()), len(lines) + 5)
        # Its input is still open, and so is the terminal.
        p = subprocess.Popen([DOCKER, "attach", "--sig-proxy=false", "echoes"], env=self.cli, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdin.write(b"hello\n")
        p.stdin.flush()
        self.assertEqual(p.stdout.readline(), b"hello\n")
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()
        self.docker("stop", "terminal")
        self.assertEqual(self.docker("inspect", "-f", "{{.State.ExitCode}}", "terminal"), "5\n")
        self.assertIn("bye", self.docker("logs", "terminal"))
        self.assertEqual(self.docker("start", "-a", "waits"), "at last\n")
        t = time.time()
        self.docker("stop", "goes", "counts")
        self.assertLess(time.time() - t, 3)
        self.assertNotIn("goes", self.docker("ps", "-a"))
        self.assertEqual(self.docker("inspect", "-f", "{{.State.ExitCode}}", "counts"), "137\n")
        self.docker("start", "counts")
        self.assertEqual(self.docker("exec", "counts", "echo", "again"), "again\n")

    def test_sandboxes_that_end(self):
        """Linux ends some process when memory runs out, and that can be one that waits for a container."""
        for _ in range(3):
            self.docker("run", "--rm", ALPINE, "true")
            time.sleep(.4)
            self.assertGreater(int(self.guest("pkill -c -KILL -x boxcrane-spare")), 0)
            for k in range(6):
                self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "here"), "here\n")

    def test_what_was_removed_stays_away(self):
        """The answer comes before its files are gone, and then the engine and whoever deletes them end."""
        for k in range(4):
            self.docker("run", "--name", "removed", ALPINE, "sh", "-c", "mkdir /d; cd /d; for i in $(seq 3000); do echo $i >f$i; done")
            c = self.docker("inspect", "-f", "{{.Id}}", "removed").strip()
            self.docker("rm", "removed")
            self.guest("pkill -KILL -x boxcrane-digger; pkill -KILL -x boxcrane-docker; true")
            self.answers()
            self.assertNotIn("removed", self.docker("ps", "-a", "--format", "{{.Names}}"))
            for _ in range(100):
                if not self.guest(f"ls -d /var/lib/boxcrane/docker/containers/{c} 2>/dev/null || true"):
                    break
                time.sleep(.05)
            else:
                self.fail("its folder is still there")

    def test_what_ends_while_there_is_no_engine(self):
        self.container("--name", "seven", command=("sh", "-c", "echo last words; sleep 1; echo really; exit 7"))
        self.container("--name", "shot", command=("sleep", "9999"))
        self.container("--name", "thrown-away", "--rm", command=("sleep", "1"))
        now = self.processes()
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "shot").strip()
        # The keeper cannot start another engine before it goes on.
        self.guest(f"kill -STOP {now['keeper']}; kill -KILL {now['docker']}; sleep .5; kill -KILL {pid}; sleep 1; kill -CONT {now['keeper']}")
        self.assertEqual(self.docker("wait", "seven", "shot"), "7\n137\n")
        self.assertEqual(self.docker("logs", "seven"), "last words\nreally\n")
        self.assertNotIn("thrown-away", self.docker("ps", "-a"))

    def test_an_engine_that_ends_again_and_again(self):
        """Also in the middle of its work. Nothing stays behind, and no container is lost."""
        self.docker("run", "--rm", ALPINE, "true")
        self.container("--name", "steady")
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "steady")
        time.sleep(1.5)
        before = self.left()
        stop = time.time() + 12
        done = []

        def work(k):
            while time.time() < stop:
                p = self.run_docker("run", "--rm", "--network", ("none", "bridge")[k % 2], ALPINE, "sh", "-c", "exit 3")
                # Whoever asks at the wrong moment hears of an error, but never of a wrong result.
                self.assertIn(p.returncode, (3, 125, 126, 1), p)
                done.append(p.returncode == 3)

        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(work, k) for k in range(4)]
            kills = 0
            while time.time() < stop - 1:
                time.sleep(.35 + kills % 7 * .06)
                self.guest("pkill -KILL -x " + ("boxcrane-docker", "boxcrane-docker", "boxcrane-digger", "boxcrane-maker", "boxcrane-porter", "boxcrane-scribe")[kills % 6] + " || true")
                kills += 1
            for j in jobs:
                j.result()
        self.assertGreater(sum(done), 20)
        self.assertGreater(kills, 5)
        # After many in a row, the next one waits for up to 5 s.
        for _ in range(100):
            if self.run_docker("version").returncode == 0:
                break
            time.sleep(.1)
        self.assertEqual(self.docker("exec", "steady", "echo", "here", timeout=30), "here\n")
        self.assertEqual(self.docker("inspect", "-f", "{{.State.Pid}}", "steady"), pid)
        # A client that was cut off has left a container that it never started, as with Docker.
        for c in self.docker("ps", "-aq", "--filter", "status=created", "--filter", "status=exited").split():
            self.docker("rm", "-f", c)
        self.docker("run", "--rm", ALPINE, "true")
        for _ in range(100):
            time.sleep(.1)
            after = self.left()
            if all(after[k] <= before[k] + (12 if k == "files" else 1) for k in before):
                return
        self.fail(f"before {before}, after {after}")

    def test_the_end_of_the_keeper(self):
        """Nobody has the ends of the containers then. So they end, and all begins anew."""
        self.container("--name", "orphan")
        self.container("--name", "orphan-too", "--rm")
        self.end("keeper")
        self.assertRegex(self.docker("ps", "-a", "--filter", "name=orphan", "--format", "{{.Status}}"), r"Exited \(137\)")
        self.assertNotIn("orphan-too", self.docker("ps", "-a"))
        self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "new"), "new\n")
        self.docker("start", "orphan")
        self.assertEqual(self.docker("exec", "orphan", "echo", "again"), "again\n")

    def test_stop_after_the_engine_has_ended(self):
        """`bx stop` ends all containers, whatever has happened to the engine, and the disk is whole."""
        for how in ("engine", "engine that hangs", "all"):
            self.docker("run", "-d", "--name", "writes", ALPINE, "sh", "-c", "trap 'echo end >/end; exit 0' TERM; while :; do echo x >>/file; sleep .01; done")
            now = self.processes()
            if how == "engine":
                self.end("docker")
            elif how == "all":
                self.guest(f"kill -KILL {now['keeper']} {now['docker']}")
            else:
                self.guest(f"kill -STOP {now['docker']}")
            t = time.time()
            self.machine("stop")
            took = time.time() - t
            self.assertLess(took, 14 if how == "engine that hangs" else 5, how)
            self.start()
            self.assertRegex(self.docker("ps", "-a", "--filter", "name=writes", "--format", "{{.Status}}"), "Exited", how)
            self.docker("start", "writes")
            self.assertEqual(self.docker("exec", "writes", "sh", "-c", "test -s /file; echo $?"), "0\n")
            if how == "engine":
                self.assertEqual(self.docker("exec", "writes", "cat", "/end"), "end\n")
            self.docker("rm", "-f", "writes")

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
