"""Boxcrane's own engine for containers, from the Mac, with the real `docker` command and Docker's API.

    DOCKER=/path/to/docker python3 engine/containers_test.py [-k NAME]

Needs Docker Hub. All tests share one workspace, which is made in a HOME of its own. TEST_HOME keeps it for the next run."""
import concurrent.futures
import contextlib
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import struct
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
    unlink("/tmp/gpu"); unlink("/tmp/card"); unlink("/tmp/gpu2"); TRY("mknod_gpu", mknod("/tmp/gpu", S_IFCHR | 0666, makedev(226, 128))); TRY("open_gpu", open("/tmp/gpu", O_RDWR));
    TRY("mknod_card", mknod("/tmp/card", S_IFCHR | 0666, makedev(226, 0))); TRY("open_card", open("/tmp/card", O_RDWR));
    TRY("mknod_gpu2", mknod("/tmp/gpu2", S_IFCHR | 0666, makedev(226, 129))); TRY("open_gpu2", open("/tmp/gpu2", O_RDWR));
    TRY("null", open("/dev/null", O_RDWR)); TRY("write_sysctl", open("/proc/sys/kernel/core_pattern", O_WRONLY)); TRY("sysrq", open("/proc/sysrq-trigger", O_WRONLY));
    TRY("write_cgroup", open("/sys/fs/cgroup/cgroup.procs", O_WRONLY)); TRY("write_sysfs", open("/sys/kernel/mm/transparent_hugepage/enabled", O_WRONLY));
    TRY("init_exe", open("/proc/1/exe", O_WRONLY)); for (char **f = (char *[]){"/tmp/disk", "/tmp/mem", "/tmp/gpu", "/tmp/card", "/tmp/gpu2", 0}; *f; f++) unlink(*f);
    return 0;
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


# A server of names: 7.7.7.7 for everything, 200 addresses for long.test, which only TCP can carry, and for lies.test
# three false answers before the right one.
NAMES = r"""
import socket, struct, sys, threading
def answer(q, all, number=None, name=None):
    end = q.index(b"\0", 12) + 5; head = q[12:end] if name is None else name + q[end - 4:end]
    return (number or q[:2]) + struct.pack(">HHHHH", 0x8180, 1, len(all), 0, 0) + head + b"".join(b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 1, 4) + bytes(a) for a in all)
def records(q): return [(8, 8, i // 250, i % 250 + 1) for i in range(200)] if b"\4long" in q and q[q.index(b"\0", 12) + 2] == 1 else [(7, 7, 7, 7)] if q[q.index(b"\0", 12) + 2] == 1 else []
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind((sys.argv[1], 53)); t = socket.create_server((sys.argv[1], 53))
def tcp():
    while True:
        c, _ = t.accept(); n = struct.unpack(">H", c.recv(2))[0]; q = c.recv(n); a = answer(q, records(q)); c.sendall(struct.pack(">H", len(a)) + a); c.close()
threading.Thread(target=tcp, daemon=True).start()
while True:
    q, who = u.recvfrom(4096); all = records(q)
    if b"\4lies" in q:
        for false in (answer(q, [(6, 6, 6, 6)], number=bytes([q[0] ^ 1, q[1]])), answer(q, [(6, 6, 6, 6)], name=b"\5other\4test\0"), b"nonsense"): u.sendto(false, who)
    if len(all) > 20: a = bytearray(answer(q, [])); a[2] |= 2; u.sendto(a, who)
    else: u.sendto(answer(q, all), who)
"""


class HelloFromTheMac(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"the Mac says hello")

    def log_message(self, *a):
        pass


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
        cls.env = {"HOME": str(cls.home), "PATH": "/usr/bin:/bin", "BOXCRANE_NO_AUTO_INIT": "1", "BOXCRANE_VM": os.environ.get("BOXCRANE_VM", "")}
        # A new home shows that nobody has to choose this engine. One that is kept may have data of Docker's from a run before.
        if kept:
            cls.env["BOXCRANE_DOCKER"] = "native"
        if not cls.env["BOXCRANE_VM"]:
            del cls.env["BOXCRANE_VM"]
        cls.addClassCleanup(lambda: cls.machine("stop", check=False))
        cls.start()
        # What a run before this has left in a HOME that is kept.
        for c in cls.docker("ps", "-aq").split():
            cls.docker("rm", "-f", c)
        cls.docker("network", "prune", "-f")
        cls.docker("volume", "prune", "-af")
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
        return r.status, json.loads(text) if text[:1] in b"{[" and text and not path.startswith("/events") else text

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
        self.no_way_out()

    def no_way_out(self, *more, gpu="EPERM"):
        """`gpu`: what Linux says to a container with these options that opens a device which it has made for the GPU."""
        major, minor = self.guest("stat -Lc '%t %T' /dev/vda").split()
        program = self.compile("escape", ESCAPE, f"-DMAJOR={int(major, 16)}", f"-DMINOR={int(minor, 16)}")
        # As user 1000, by a copy that belongs to root and says so.
        raised = "cp /escape /tmp/e && chmod 4755 /tmp/e && exec setpriv --reuid 1000 --regid 1000 --clear-groups /tmp/e"
        for options, fixed in (more, 0), ((*more, "--security-opt", "no-new-privileges"), 1):
            c = self.container(*options, "-v", program, image=UBUNTU)
            for how, out in (("run", self.docker("run", "--rm", *options, "-v", program, UBUNTU, "/escape")), ("exec", self.docker("exec", c, "/escape")),
                             ("run setuid", self.docker("run", "--rm", *options, "-v", program, UBUNTU, "sh", "-c", raised)), ("exec setuid", self.docker("exec", c, "sh", "-c", raised))):
                how = (how, *options)
                got = dict(line.split() for line in out.splitlines())
                user = 1000 if fixed and "setuid" in how[0] else 0
                self.assertEqual((int(got.pop("no_new_privs")), int(got.pop("user"))), (fixed, user), how)
                for name in ("clone_plain", "inet", "null"):
                    self.assertEqual(got.pop(name), "OK", (how, name))
                for name in ("mknod_disk", "mknod_mem", "mknod_gpu", "mknod_card", "mknod_gpu2"):
                    self.assertEqual(got.pop(name), "EPERM" if user else "OK", (how, name))
                self.assertEqual({got.pop("vsock"), got.pop("vsock_high_bits")}, {"EAFNOSUPPORT"}, how)
                self.assertEqual(got.pop("clone3"), "ENOSYS", how)
                # Our kernel has no sysrq.
                self.assertIn(got.pop("sysrq"), ("EROFS", "ENOENT"), how)
                for name in ("write_sysctl", "write_cgroup", "write_sysfs"):
                    self.assertIn(got.pop(name), ("EROFS", "EACCES") if user else ("EROFS",), (how, name))
                self.assertIn(got.pop("init_exe"), ("ETXTBSY", "EACCES"), how)
                self.assertEqual(got.pop("open_gpu"), "ENOENT" if user else gpu, how)
                if user:
                    self.assertEqual({got.pop(name) for name in ("read_disk", "read_mem", "open_card", "open_gpu2")}, {"ENOENT"}, how)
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

    def spied_on(self, out, engine):
        """How many processes of the engine a spy has seen. None may have had more than its container has. `engine`: its processes."""
        caught = 0
        # Where things are in the engine's memory would help whoever wants to attack that.
        stacks = [x[:12] for x in self.guest(f"grep -h stack /proc/{engine['docker']}/maps /proc/{engine['keeper']}/maps").split("\n")]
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
            self.assertNotIn(seen["stack"], stacks, line)
        return caught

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
            caught += self.spied_on(out, before)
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
        # A folder in place of /etc: the container's own files come on top, and nothing in there is taken away for them.
        self.guest("rm -rf /srv/etc && mkdir -p /srv/etc/sub && ln -s ../run/nowhere/resolv.conf /srv/etc/resolv.conf && echo mine > /srv/etc/sub/file")
        for mode in ("ro", "rw"):
            self.assertEqual(self.docker("run", "--rm", "-v", f"/srv/etc:/etc:{mode}", ALPINE, "cat", "/etc/sub/file"), "mine\n")
        self.assertIn("localhost", self.docker("run", "--rm", "-v", "/srv/etc:/etc", ALPINE, "cat", "/etc/hosts"))
        self.assertEqual(self.guest("readlink /srv/etc/resolv.conf; cat /srv/etc/hosts"), "../run/nowhere/resolv.conf\n")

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
        for args in (["-p", "80:80/sctp"], ["--volume-driver", "nfs", "-v", "name:/data"], ["--pid", "host"]):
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
def read(p):
    # Others can end just now.
    try: return open(p).read()
    except OSError: return ""
own = [p[:-5] for p in glob.glob("/proc/[0-9]*/comm") if read(p).strip() in ["boxcrane-" + n for n in ("keeper", "docker", "maker", "digger", "porter", "scribe", "logger")] and ") Z " not in read(p[:-4] + "stat")]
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

    # ---- Networks of users

    def network(self, name, *args):
        self.run_docker("network", "rm", name)
        self.docker("network", "create", *args, name)
        self.addCleanup(self.run_docker, "network", "rm", name)
        return name

    def server(self, name, *args, says=None, port="80"):
        return self.container("--name", name, *args, command=("nc", "-lk", "-p", port, "-e", "echo", says or f"this is {name}"))

    def address(self, name, network):
        return self.docker("inspect", "-f", '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % network, name).strip()

    def says(self, name, script, *args):
        """What a shell in a container prints, also if it fails."""
        return self.run_docker("exec", *args, name, "sh", "-c", script).stdout.decode(errors="replace")

    def test_networks(self):
        self.assertEqual(sorted(self.docker("network", "ls", "--format", "{{.Name}} {{.Driver}}").splitlines()), ["bridge bridge", "host host", "none null"])
        self.network("shop", "--label", "team=a")
        self.network("fixed", "--subnet", "10.81.0.0/24", "--gateway", "10.81.0.254", "--ip-range", "10.81.0.64/26")
        for args, why in ((["shop"], "already exists"), (["--subnet", "10.81.0.128/25", "other"], "overlaps"), (["--subnet", "172.17.0.0/24", "other"], "overlaps"), (["-d", "macvlan", "other"], "does not know"), (["--ipv6", "other"], "IPv6"), (["../x"], "invalid"), (["bridge"], "already exists")):
            p = self.run_docker("network", "create", *args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(why, p.stderr.decode(), args)
        self.server("web", "--network", "shop", "--network-alias", "www", "--hostname", "front")
        self.server("db", "--network", "fixed", "--ip", "10.81.0.9")
        self.server("both", "--network", "shop")
        self.docker("network", "connect", "--alias", "bridgehead", "fixed", "both")
        self.assertEqual((self.address("db", "fixed"), self.address("both", "fixed")), ("10.81.0.9", "10.81.0.64"))
        one = json.loads(self.docker("network", "inspect", "fixed"))[0]
        self.assertEqual(one["IPAM"]["Config"], [{"Subnet": "10.81.0.0/24", "IPRange": "10.81.0.64/26", "Gateway": "10.81.0.254"}])
        self.assertEqual(sorted((c["Name"], c["IPv4Address"]) for c in one["Containers"].values()), [("both", "10.81.0.64/24"), ("db", "10.81.0.9/24")])
        # Both directions, by every name, and the short number.
        short = self.docker("inspect", "-f", "{{.Id}}", "web")[:12]
        for name in ("web", "www", "front", short, "WEB", "web.shop"):
            self.assertEqual(self.says("both", f"nc -w 3 {name} 80"), "this is web\n", name)
        self.assertEqual(self.says("both", "nc -w 3 db 80"), "this is db\n")
        self.assertEqual(self.says("db", "nc -w 3 bridgehead 80; nc -w 3 both 80"), "this is both\n" * 2)
        self.assertIn("web.shop", self.says("both", f"nslookup {self.address('web', 'shop')}"))
        # Everybody may ping, and use low ports.
        self.assertIn(" 0% packet loss", self.says("both", "ping -c1 -W2 db", "-u", "1000"))
        self.docker("run", "--rm", "--network", "shop", "-u", "1000", ALPINE, "sh", "-c", "nc -l -p 80 & sleep .2; echo | nc -w 2 127.0.0.1 80")
        # Who leaves is gone, there and in the names, and has its other network.
        self.docker("network", "disconnect", "fixed", "both")
        self.assertEqual(self.says("both", "ls /sys/class/net | tr '\\n' ' '"), "eth0 lo ")
        self.assertEqual(self.says("db", "nc -w 2 both 80; echo end"), "end\n")
        self.docker("network", "connect", "--ip", "10.81.0.70", "fixed", "both")
        self.assertEqual(self.says("db", "nc -w 3 both 80"), "this is both\n")
        # The first one goes, and the second leads out.
        self.docker("network", "disconnect", "shop", "both")
        self.assertIn("default via 10.81.0.254", self.says("both", "ip route"))
        # From the usual network to others and back.
        self.server("plain")
        self.docker("network", "connect", "shop", "plain")
        self.assertEqual(self.says("plain", "nc -w 3 web 80"), "this is web\n")
        self.docker("network", "disconnect", "bridge", "plain")
        self.assertEqual(self.says("web", "nc -w 3 plain 80"), "this is plain\n")
        self.assertIn("<", self.says("plain", "wget -qO- -T 10 http://example.com"))
        for args, why in ((["rm", "shop"], "active endpoints"), (["rm", "bridge"], "pre-defined"), (["connect", "shop", "web"], "already exists"), (["disconnect", "fixed", "web"], "not connected"), (["connect", "nowhere", "web"], "not found"), (["connect", "host", "web"], "cannot be connected"), (["connect", "--ip", "10.81.0.9", "fixed", "web"], "in use"), (["connect", "--ip", "10.82.0.9", "fixed", "web"], "no configured subnet")):
            p = self.run_docker("network", *args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(why, p.stderr.decode(), args)
        self.assertEqual(self.docker("network", "ls", "-q", "--filter", "label=team=a", "--filter", "name=sho").count("\n"), 1)
        self.docker("rm", "-f", "web", "db", "both", "plain")
        self.assertEqual(sorted(self.docker("network", "prune", "-f").split()[-2:]), ["fixed", "shop"])
        self.assertEqual(self.guest("ls /sys/class/net | grep -c ^br- || true").strip(), "0")

    def test_container_starts_again_on_its_networks(self):
        self.network("again", "--subnet", "10.83.0.0/24")
        self.network("more")
        self.server("stays", "--network", "again", "--ip", "10.83.0.50")
        self.docker("network", "connect", "more", "stays")
        self.server("looks", "--network", "more")
        for _ in range(3):
            self.docker("restart", "-t", "0", "stays")
            self.assertEqual(self.address("stays", "again"), "10.83.0.50")
            self.assertEqual(self.says("looks", "nc -w 3 stays 80"), "this is stays\n")
        # Its address is kept for it while it does not run.
        self.docker("stop", "-t", "0", "stays")
        self.assertIn("in use", self.run_docker("run", "--rm", "--network", "again", "--ip", "10.83.0.50", ALPINE, "true").stderr.decode())
        self.assertEqual(self.says("looks", "nc -w 2 stays 80; echo end"), "end\n")
        # A network goes although a container that does not run was on it. Then that cannot start.
        self.docker("network", "rm", "again")
        self.assertIn("not found", self.run_docker("start", "stays").stderr.decode())

    def test_the_network_of_another_container(self):
        self.network("shared")
        self.server("owner", "--network", "shared", "--hostname", "theirs")
        self.assertEqual(self.docker("run", "--rm", "--network", "container:owner", ALPINE, "sh", "-c", "hostname; nc -w 2 127.0.0.1 80; nc -w 2 owner 80"), "theirs\n" + "this is owner\n" * 2)
        self.assertIn("conflicting", self.run_docker("run", "--rm", "--network", "container:owner", "-p", "80", ALPINE, "true").stderr.decode())
        self.assertIn("No such container", self.run_docker("run", "--rm", "--network", "container:nobody", ALPINE, "true").stderr.decode())
        # It counts whose network it is at the start, and not when the container was made a moment before.
        look = ("sh", "-c", "for i in $(seq 40); do nc -w 2 127.0.0.1 80 && exit; sleep .05; done; echo nobody")
        for name in ("joins1", "joins2"):
            self.docker("create", "--name", name, "--network", "container:owner", ALPINE, *look)
            self.addCleanup(self.run_docker, "rm", "-f", name)
        self.docker("restart", "-t", "0", "owner")
        self.assertEqual(self.docker("start", "-a", "joins1"), "this is owner\n")
        self.docker("rm", "joins2")
        self.docker("create", "--name", "joins2", "--network", "container:owner", ALPINE, *look)
        self.docker("stop", "-t", "0", "owner")
        self.assertIn("non running", self.run_docker("start", "joins2").stderr.decode())
        self.assertIn("non running", self.run_docker("run", "--rm", "--network", "container:owner", ALPINE, "true").stderr.decode())

    def test_nobody_gets_onto_a_network_without_walls(self):
        """Somebody else has the table of the rules. Then the engine cannot put up its own, and says so instead of going on without."""
        self.server("gives", "-p", "18217:80")
        self.container("--name", "stays")
        self.network("bare")
        self.server("near", "--network", "bare")
        self.container("--name", "asks", "--network", "bare")
        self.network("empty")
        self.guest("cat > /srv/owner.py", data=b"""
import os, socket, struct
s = socket.socket(16, 3, 12); s.bind((0, 0))
def say(kind, flags, body): return struct.pack("=LHHLL", 16 + len(body), kind, flags, 1, 0) + body
def text(kind, data): return struct.pack("=HH", 4 + len(data), kind) + data + bytes(-len(data) % 4)
batch, table = struct.pack(">BBH", 0, 0, 10), struct.pack(">BBH", 2, 0, 0) + text(1, b"boxcrane" + bytes(1))
s.send(say(16, 1, batch) + say(0xA02, 1, table) + say(0xA00, 0x405, table + text(2, struct.pack(">L", 2))) + say(17, 1, batch))
code = struct.unpack("=l", s.recv(4096)[16:20])[0]; assert code == 0, code
open("/srv/owner.ready", "w").close(); import time; time.sleep(60)
""")
        self.addCleanup(self.guest, "pkill -f '^python3 /srv/owner[.]py'; rm -f /srv/owner.ready")
        self.guest("rm -f /srv/owner.ready; (setsid python3 /srv/owner.py >/srv/owner.log 2>&1 </dev/null &); for i in $(seq 60); do [ -e /srv/owner.ready ] && exit; sleep .05; done; cat /srv/owner.log; exit 1")
        try:
            engine = self.end("docker")["docker"]
            self.assertIn("cannot separate", self.run_docker("run", "--rm", ALPINE, "true").stderr.decode())
            for network in ("bare", "empty"):
                self.assertIn("cannot separate", self.run_docker("run", "--rm", "--network", network, ALPINE, "true").stderr.decode())
            self.docker("run", "--rm", "--network", "none", ALPINE, "true")
            self.docker("exec", "stays", "true")
        finally:
            self.guest("pkill -f '^python3 /srv/owner[.]py'; sleep .1; true")
        # The same engine puts them up with the next container on any network, for those that were there before as well.
        self.docker("run", "--rm", "--network", "empty", ALPINE, "true")
        self.assertEqual(self.says("asks", "nc -w 3 near 80"), "this is near\n")
        self.assertEqual(self.says("stays", "nc -w 3 172.17.0.1 18217"), "this is gives\n")
        self.assertEqual(self.docker("run", "--rm", ALPINE, "nc", "-w", "3", "172.17.0.1", "18217"), "this is gives\n")
        self.assertEqual(self.processes()["docker"], engine)
        self.guest(": > /var/log/boxcrane-docker.log")

    def test_walls_between_networks(self):
        """Somebody in one network tries to reach another one, with all rights that a container can have over its own."""
        self.network("red", "--subnet", "10.91.0.0/24")
        self.network("blue", "--subnet", "10.92.0.0/24")
        self.network("inner", "--internal", "--subnet", "10.93.0.0/24")
        self.server("victim", "--network", "blue", "--ip", "10.92.0.10", "-p", "127.0.0.1:18091:80")
        self.server("hidden", "--network", "inner", "--ip", "10.93.0.10")
        self.server("usual")
        usual = self.address("usual", "bridge")
        targets = ["10.92.0.10", "10.93.0.10", usual]
        attack = ("--privileged", "--network", "red", "--ip", "10.91.0.66")
        self.server("evil", *attack)
        self.server("friend", "--network", "red", "--ip", "10.91.0.10")
        self.server("eviluser")  # On the usual network, against those of users.
        self.assertEqual(self.says("evil", "nc -w 2 10.91.0.10 80"), "this is friend\n")
        check = "".join(f"nc -w 1 {t} 80 && echo REACHED {t}; ping -c1 -W1 {t} >/dev/null && echo PINGED {t}; " for t in targets)
        self.assertEqual(self.says("evil", check), "")
        self.assertEqual(self.says("eviluser", check.replace(usual, "10.91.0.10")), "")
        for name in ("victim", "hidden", "usual", "victim.blue"):
            self.assertEqual(self.says("evil", f"nslookup {name} >/dev/null 2>&1 && echo KNOWN"), "", name)
        for t in targets[:2]:
            self.assertNotIn("name =", self.says("evil", f"nslookup {t}"))
        # Ways of its own: a route for the other range, the other gateway as a neighbour, and a false sender from there.
        for way in ("ip route add 10.92.0.0/24 via 10.91.0.1", "ip addr add 10.92.0.77/24 dev eth0", "ip route add 10.92.0.1 dev eth0; ip route replace 10.92.0.0/24 via 10.92.0.1 dev eth0", "ip route replace default via 10.91.0.1; ip addr add 10.92.0.10/32 dev lo"):
            self.assertEqual(self.says("evil", f"({way}) >/dev/null 2>&1; nc -w 1 10.92.0.10 80 | grep victim; ip route flush 10.92.0.0/24; ip addr del 10.92.0.77/24 dev eth0 2>/dev/null; ip addr del 10.92.0.10/32 dev lo 2>/dev/null; true"), "", way)
        # Nothing of it arrives there, either: neither calls nor answers. The counter of the victim's cable says so.
        count = lambda: int(self.docker("exec", "victim", "cat", "/sys/class/net/eth0/statistics/rx_packets"))
        before = count()
        self.says("evil", "ip route add 10.92.0.0/24 via 10.91.0.1; for i in 1 2 3 4 5 6 7 8 9; do ping -c1 -W1 -w1 10.92.0.10 >/dev/null; done")
        self.assertLess(count() - before, 5)
        # What the workspace has at 127.0.0.1, SSH for example, although a port is published there (CVE-2020-8558).
        for port in (22, 18091):
            self.assertEqual(self.says("evil", f"echo 1 >/proc/sys/net/ipv4/conf/all/route_localnet; ip addr del 127.0.0.1/8 dev lo; ip route add 127.0.0.1/32 via 10.91.0.1 dev eth0; nc -w 1 127.0.0.1 {port} </dev/null; ip route del 127.0.0.1/32; ip addr add 127.0.0.1/8 dev lo"), "", port)
        # An internal network: not the world, not by name, not with a route of its own, and not from outside.
        self.server("prisoner", "--privileged", "--network", "inner")
        self.assertEqual(self.says("prisoner", "nc -w 2 hidden 80"), "this is hidden\n")
        self.assertEqual(self.says("prisoner", "nslookup example.com >/dev/null 2>&1 && echo KNOWN; nslookup host.docker.internal >/dev/null 2>&1 && echo KNOWN; ip route add default via 10.93.0.1; nc -w 2 1.1.1.1 80 </dev/null && echo OUT; ping -c1 -W1 1.1.1.1 >/dev/null && echo PINGED"), "")
        self.assertIn("<", self.says("friend", "wget -qO- -T 10 http://example.com"))
        # Who is in both can still not be used as a way through.
        self.docker("network", "connect", "red", "victim")
        self.assertEqual(self.says("evil", "nc -w 2 victim 80"), "this is victim\n")
        self.assertEqual(self.says("evil", "nc -w 1 10.92.0.10 80; true"), "")

    def test_walls_after_a_new_engine(self):
        self.network("left", "--subnet", "10.94.0.0/24")
        self.network("right", "--subnet", "10.95.0.0/24")
        self.server("aa", "--network", "left")
        self.server("bb", "--network", "right", "--ip", "10.95.0.10", "-p", "127.0.0.1:18092:80")
        self.server("cc", "--network", "left")
        self.assertEqual(self.ask(18092), b"this is bb\n")
        self.end("docker")
        self.assertEqual(self.says("aa", "nc -w 1 10.95.0.10 80; nc -w 2 cc 80"), "this is cc\n")
        self.assertEqual(self.says("bb", "nslookup aa >/dev/null 2>&1 || echo unknown"), "unknown\n")
        self.assertEqual(self.ask(18092), b"this is bb\n")
        self.assertEqual(self.guest("/opt/boxcrane/busybox nc -w 2 127.0.0.1 18092 </dev/null"), "this is bb\n")
        self.docker("rm", "-f", "bb")
        self.assertIsNone(self.ask(18092))
        # What an engine has made and not noted down any more: a cable, and a bridge whose network is gone.
        bridge = "br-" + self.docker("network", "inspect", "-f", "{{.Id}}", "left")[:12]
        before = self.guest(f"ls /sys/class/net/{bridge}/brif")
        self.guest(f"ip link add vethlost type veth peer name vethlost2 && ip link set vethlost master {bridge} up && ip link add br-lost type bridge && ip link set br-lost group 45252")
        self.end("docker")
        self.assertEqual(self.guest(f"ls /sys/class/net/{bridge}/brif; ls -d /sys/class/net/br-lost 2>/dev/null || true"), before)
        self.assertEqual(self.says("aa", "nc -w 2 cc 80"), "this is cc\n")
        # Names follow at once when somebody gets another one.
        self.docker("rename", "cc", "dd")
        self.assertEqual(self.says("aa", "nc -w 2 dd 80; nc -w 2 cc 80 2>/dev/null || echo gone"), "this is cc\ngone\n")

    # ---- Names

    def test_names(self):
        self.network("names")
        # At 0.0.0.0 of the Mac a test could open it to others. The Mac has this address only towards its VMs.
        mac = self.guest("/opt/boxcrane/busybox ip route show default").split()[2]
        self.assertIn("Address: " + mac, self.docker("run", "--rm", "--network", "names", ALPINE, "nslookup", "host.docker.internal"))
        with http.server.ThreadingHTTPServer((mac, 0), HelloFromTheMac) as s:
            threading.Thread(target=s.serve_forever, daemon=True).start()
            for args in ((), ("--network", "names"), ("--network", "host"), ("--network", "names", "--add-host", "mymac:host-gateway")):
                name = "mymac" if "--add-host" in args else "host.docker.internal"
                self.assertEqual(self.docker("run", "--rm", *args, ALPINE, "wget", "-qO-", "-T", "5", f"http://{name}:{s.server_port}/"), "the Mac says hello", args)
            s.shutdown()
        out = self.docker("run", "--rm", "--network", "names", "--add-host", "there:1.2.3.4", "--add-host", "six:[::2]", ALPINE, "cat", "/etc/hosts", "/etc/resolv.conf")
        for line in ("1.2.3.4\tthere", "::2\tsix", "nameserver 127.0.0.11"):
            self.assertIn(line, out)
        # Many of one name share it, and nothing is lost among many questions at once.
        for i in range(3):
            self.server(f"twin{i}", "--network", "names", "--network-alias", "twins")
        seen = {self.docker("run", "--rm", "--network", "names", ALPINE, "sh", "-c", "nc -w 2 twins 80") for _ in range(20)}
        self.assertGreater(len(seen), 1)
        script = "for i in $(seq 40); do (nslookup twin1 >/dev/null 2>&1 && nslookup -type=a example.com >/dev/null 2>&1 && echo ok) & done; wait"
        self.assertEqual(self.docker("run", "--rm", "--network", "names", ALPINE, "sh", "-c", script).split().count("ok"), 40)
        # A server of names of one's own, over UDP and, for what is too long, TCP. It is in the container that asks.
        self.guest(f"cat > /srv/names.py && chmod 644 /srv/names.py", data=NAMES.encode())
        answer = self.guest("""docker network inspect names -f '{{(index .IPAM.Config 0).Gateway}}'""").strip()
        self.guest(f"(setsid python3 /srv/names.py {answer} >/dev/null 2>&1 </dev/null &)")
        self.addCleanup(self.guest, "pkill -f [/]srv/names.py || true")
        time.sleep(.5)
        self.assertIn("7.7.7.7", self.docker("run", "--rm", "--network", "names", "--dns", answer, ALPINE, "nslookup", "-type=a", "anything.test"))
        self.container("--name", "asker", "--network", "names", "--dns", answer, image=UBUNTU)
        self.assertEqual(self.docker("exec", "asker", "bash", "-c", "getent ahostsv4 long.test | grep -c STREAM"), "200\n")
        self.assertEqual(self.docker("exec", "asker", "bash", "-c", "getent hosts twin1 | wc -l"), "1\n")
        # One that moves from the usual network to this one while it runs knows the names from then on.
        self.container("--name", "moved")
        self.docker("network", "disconnect", "bridge", "moved")
        self.docker("network", "connect", "names", "moved")
        self.assertEqual(self.docker("exec", "moved", "nc", "-w", "3", "twin1", "80"), "this is twin1\n")
        # Answers that nobody has asked for, for another name, or with another number do not count.
        self.assertIn("7.7.7.7", self.docker("run", "--rm", "--network", "names", "--dns", answer, ALPINE, "nslookup", "-type=a", "lies.test"))
        # Whoever asks a server directly gets its answer, also after a move and with a new engine.
        self.docker("network", "disconnect", "names", "asker")
        self.docker("network", "connect", "names", "asker")
        self.end("docker")
        ask = f"import socket; s = socket.socket(2, 2); s.settimeout(5); s.sendto(b'\\x12\\x34\\1\\0\\0\\1\\0\\0\\0\\0\\0\\0\\5twin1\\0\\0\\1\\0\\1', ('{answer}', 53)); print(s.recv(500)[-4:])"
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "asker").strip()
        self.assertEqual(self.guest(f"nsenter -t {pid} -n python3 -c \"{ask}\""), "b'\\x07\\x07\\x07\\x07'\n")
        self.assertEqual(self.docker("exec", "moved", "nc", "-w", "3", "twin1", "80"), "this is twin1\n")

    def test_nonsense_for_the_names(self):
        """Whatever a container sends to the server of its names, that goes on."""
        self.network("noise")
        self.container("--name", "noisy", "--network", "noise")
        self.server("quiet", "--network", "noise")
        engine = self.processes()["docker"]
        self.says("noisy", "for i in $(seq 200); do head -c $((i * 7)) /dev/urandom | nc -u -w 1 127.0.0.11 53 & done; for i in $(seq 40); do head -c $((i * 3000)) /dev/urandom | nc -w 1 127.0.0.11 53 >/dev/null & done; wait")
        # Those that say nothing hold up nobody.
        self.says("noisy", "for i in $(seq 30); do (sleep 5 | nc 127.0.0.11 53 >/dev/null) & done; sleep .3")
        self.assertEqual(self.says("noisy", "nc -w 3 quiet 80"), "this is quiet\n")
        self.assertEqual(self.processes()["docker"], engine)
        self.docker("run", "--rm", ALPINE, "true")

    # ---- Volumes

    def volume(self, *args):
        name = self.docker("volume", "create", *args).strip()
        self.addCleanup(self.run_docker, "volume", "rm", "-f", name)
        return name

    def test_volumes(self):
        self.docker("volume", "prune", "-af")
        self.volume("data")
        self.volume("--label", "team=a", "tagged")
        self.docker("run", "--rm", "-v", "data:/d", ALPINE, "sh", "-c", "echo kept > /d/file")
        self.assertEqual(self.docker("run", "--rm", "--mount", "type=volume,source=data,target=/d", ALPINE, "cat", "/d/file"), "kept\n")
        self.assertIn(b"Read-only", self.run_docker("run", "--rm", "-v", "data:/d:ro", ALPINE, "touch", "/d/no").stderr)
        self.assertIn("nameserver", self.docker("run", "--rm", "--network", "none", ALPINE, "cat", "/etc/resolv.conf"))
        self.assertIn(b"Read-only", self.run_docker("run", "--rm", "--mount", "type=volume,source=data,target=/d,readonly", ALPINE, "rm", "/d/file").stderr)
        one = json.loads(self.docker("volume", "inspect", "data"))[0]
        self.assertEqual(self.guest(f"cat {one['Mountpoint']}/file"), "kept\n")
        # An empty one gets what the image has, with owners, rights and links. One with something in it does not.
        before = self.docker("run", "--rm", ALPINE, "sh", "-c", "cd /etc && find . -exec stat -c '%n %a %u %g %s %F' {} + | grep -v -e '^. ' -e hosts -e hostname -e resolv.conf -e mtab | sort")
        for args in (("-v", "copy:/etc2"), ("-v", "copy:/etc")):
            self.docker("run", "--rm", *args, ALPINE, "true")
        self.addCleanup(self.run_docker, "volume", "rm", "copy")
        after = self.docker("run", "--rm", "-v", "copy:/v", ALPINE, "sh", "-c", "cd /v && find . -exec stat -c '%n %a %u %g %s %F' {} + | grep -v -e '^. ' -e hosts -e hostname -e resolv.conf -e mtab | sort")
        self.assertEqual(after, before)
        # Also the folder itself.
        self.assertEqual(self.docker("run", "--rm", "-v", "sticky:/tmp", ALPINE, "stat", "-c", "%a", "/tmp"), "1777\n")
        self.addCleanup(self.run_docker, "volume", "rm", "sticky")
        self.docker("run", "--rm", "-v", "data:/etc", ALPINE, "true")
        self.assertEqual(self.docker("run", "--rm", "-v", "data:/v", ALPINE, "ls", "/v"), "file\nhostname\nhosts\nresolv.conf\n")
        self.docker("run", "--rm", "-v", "bare:/etc:nocopy", ALPINE, "true")
        self.addCleanup(self.run_docker, "volume", "rm", "bare")
        self.assertNotIn("passwd", self.docker("run", "--rm", "-v", "bare:/v", ALPINE, "ls", "/v"))
        # Without a name: it goes with a throwaway container, or with `rm -v`, and else stays.
        count = lambda: len(self.docker("volume", "ls", "-q").split())
        known = count()
        self.docker("run", "--rm", "-v", "/x", ALPINE, "touch", "/x/y")
        self.assertEqual(count(), known)
        for flags, more in ((("-f",), 1), (("-fv",), 0)):
            c = self.container("-v", "/x", "-v", "data:/d")
            self.assertEqual(sorted(m["Type"] + m["Destination"] for m in json.loads(self.docker("inspect", c))[0]["Mounts"]), ["volume/d", "volume/x"])
            self.assertIn("in use", self.run_docker("volume", "rm", "data").stderr.decode())
            # What is refused changes nothing: a later removal without -v leaves the volume.
            self.assertIn("is running", self.run_docker("rm", "-v", c).stderr.decode())
            self.docker("rm", *flags, c)
            self.assertEqual(count(), known + more)
            self.docker("volume", "prune", "-f")
            self.assertEqual(count(), known)
        self.assertEqual(self.docker("volume", "ls", "-q", "--filter", "label=team=a"), "tagged\n")
        # A tmpfs, and a folder that is not there: -v makes it, --mount does not.
        self.assertIn("size=1024k", self.docker("run", "--rm", "--mount", "type=tmpfs,target=/t,tmpfs-size=1m", ALPINE, "grep", " /t ", "/proc/mounts"))
        # One place in another one, whatever kind they are and in whatever order they come.
        for args in (("--tmpfs", "/work", "-v", "data:/work/data"), ("-v", "data:/work/data", "--mount", "type=tmpfs,target=/work")):
            self.docker("run", "--rm", *args, ALPINE, "sh", "-c", "echo deep > /work/data/deep; echo gone > /work/gone")
            self.assertEqual(self.docker("run", "--rm", "-v", "data:/d", ALPINE, "sh", "-c", "cat /d/deep; rm /d/deep; ls /d/gone 2>&1 | wc -l"), "deep\n1\n")
        self.docker("run", "--rm", "--tmpfs", "/d/cache", "-v", "data:/d", ALPINE, "touch", "/d/cache/lost", "/d/found")
        self.assertEqual(self.docker("run", "--rm", "-v", "data:/d", ALPINE, "sh", "-c", "ls /d/cache; rmdir /d/cache; rm /d/found"), "")
        self.assertIn("127.0.0.1", self.docker("run", "--rm", "--tmpfs", "/etc", ALPINE, "cat", "/etc/hosts"))
        # The same with a sandbox that was ready before and with a new one, which each start after the first gets. The next
        # one is made for a container like the last.
        self.docker("rm", self.docker("create", ALPINE, "true").strip())
        time.sleep(.5)
        self.until(lambda: int(self.guest("pgrep -xc boxcrane-spare || true")) > 0)
        size = ("sh", "-c", "df -k /work/cache /work | awk 'NR > 1 {print $2}'")
        c = self.docker("create", "--mount", "type=tmpfs,target=/work/cache,tmpfs-size=1m", "--mount", "type=tmpfs,target=/work,tmpfs-size=16m", ALPINE, *size).strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        for _ in range(3):
            self.assertEqual(self.docker("start", "-a", c), "1024\n16384\n")
        self.guest("rm -rf /srv/new /srv/missing")
        self.docker("run", "--rm", "-v", "/srv/new/dir:/n", ALPINE, "touch", "/n/f")
        self.guest("test -f /srv/new/dir/f")
        self.assertNotEqual(self.run_docker("run", "--rm", "--mount", "type=bind,source=/srv/missing,target=/m", ALPINE, "true").returncode, 0)

    def test_volumes_that_lead_elsewhere(self):
        self.guest("mkdir -p /srv/hidden && echo secret > /srv/hidden/file; ls /var/lib/boxcrane/docker | sort > /tmp/before")
        for name in ("../x", "..", ".", "a/b", "../../../../srv/hidden", "/etc", ".hidden", "a\nb", "-x"):
            status, _ = self.api("POST", "/v1.44/volumes/create", {"Name": name})
            self.assertEqual(status, 400, name)
            status, _ = self.api("POST", "/v1.44/containers/create", {"Image": ALPINE, "HostConfig": {"Mounts": [{"Type": "volume", "Source": name, "Target": "/v"}]}})
            self.assertEqual(status, 400, name)
        for path in ("..", "%2e%2e", "%2e%2e%2fcontainers", "..%2f..%2f..%2f..%2fsrv%2fsecret", "a%00b"):
            for method in ("GET", "DELETE"):
                self.assertEqual(self.api(method, f"/v1.44/volumes/{path}")[0], 404, path)
        # A link in a volume where another container expects a folder, and one in an image that leads out of the volume.
        self.volume("trap")
        self.docker("run", "--rm", "-v", "trap:/v", ALPINE, "sh", "-c", "ln -s /srv/hidden /v/x509; ln -s /srv/hidden /v/ssl; mkfifo /v/pipe")
        self.docker("run", "--rm", "-v", "trap:/etc/ssl", ALPINE, "true", timeout=20)
        self.assertEqual(self.guest("ls /srv/hidden; cat /srv/hidden/file; ls /var/lib/boxcrane/docker | sort | diff /tmp/before - && echo same"), "file\nsecret\nsame\n")

    # ---- Ports of the Mac

    def ask(self, port, host="127.0.0.1", data=b"", udp=False, whole=False):
        """What a server says. None if nobody listens on the Mac. A container runs for a moment before its server listens."""
        end = time.time() + 3
        while True:
            with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM) as s:
                s.settimeout(5)
                try:
                    s.connect((host, port))
                    s.sendall(data)
                    said = s.recv(65536)
                    while whole and (more := s.recv(65536)):
                        said += more
                except ConnectionRefusedError:
                    return None
                except ConnectionResetError:
                    said = b""
            if said or time.time() > end:
                return said
            time.sleep(.02)

    def vm_files(self):
        """Open sockets and pipes of the process that owns the VM, and the ports on which it listens."""
        pid = subprocess.run(["pgrep", "-f", f"^{BOX.parent}/boxcrane-vm --serve start {NAME}"], capture_output=True, text=True).stdout.split()[0]
        lines = subprocess.run(["lsof", "-nP", "-a", "-p", pid], capture_output=True, text=True).stdout.splitlines()
        return len(lines), sorted(set(re.findall(r"[*\]\d]:(\d+) \(LISTEN\)", "\n".join(lines))))

    def test_ports(self):
        self.server("web", "-p", "127.0.0.1:18080:80", "-p", "18081:80", "-p", "80", "--expose", "9999")
        said = self.docker("port", "web").splitlines()
        self.assertIn("80/tcp -> 127.0.0.1:18080", said)
        self.assertIn("80/tcp -> 0.0.0.0:18081", said)
        ports = json.loads(self.docker("inspect", "web"))[0]["NetworkSettings"]["Ports"]
        self.assertIsNone(ports["9999/tcp"])
        chosen = next(int(p["HostPort"]) for p in ports["80/tcp"] if p["HostPort"] not in ("18080", "18081"))
        for port, host in ((18080, "127.0.0.1"), (18081, "127.0.0.1"), (18081, "::1"), (chosen, "127.0.0.1")):
            self.assertEqual(self.ask(port, host), b"this is web\n", (port, host))
        self.assertIn("127.0.0.1:18080->80/tcp", self.docker("ps", "--format", "{{.Ports}}"))
        # Programs in the workspace, and in containers by the workspace's address.
        for at in ("127.0.0.1 18080", "127.0.0.1 18081", "172.17.0.1 18081"):
            self.assertEqual(self.guest(f"/opt/boxcrane/busybox nc -w 2 {at} </dev/null"), "this is web\n", at)
        self.assertEqual(self.docker("run", "--rm", ALPINE, "nc", "-w", "2", "172.17.0.1", "18081"), "this is web\n")
        self.assertIn("in use", self.guest("python3 -c 'import socket; socket.socket().bind((\"127.0.0.1\", 18080))' 2>&1 || true"))
        # What cannot be had says so, and leaves nothing behind.
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            theirs = taken.getsockname()[1]
            for publish, why in ((f"127.0.0.1:{theirs}:80", "already allocated"), (f"{theirs}:80", "already allocated"), ("127.0.0.1:18080:80", "already allocated"), ("18080:80", "already allocated"), ("192.0.2.1:18089:80", "cannot assign"), ("127.0.0.1:443:80", "permission denied")):
                for more in ((), ("-p", "18088:80")):
                    p = self.run_docker("run", "--name", "refused", *more, "-p", publish, ALPINE, "true")
                    self.assertIn(why, p.stderr.decode(), publish)
                    # The docker command makes 126 of every "permission denied".
                    self.assertEqual(p.returncode, 126 if "permission" in why else 125, publish)
                    self.docker("rm", "refused")
            self.assertIsNone(self.ask(18088))
            taken.settimeout(.2)
            self.assertRaises(OSError, taken.accept)
        # Free on the Mac, but a program in the workspace has it.
        self.guest("(setsid python3 -m http.server 18089 --bind 127.0.0.1 >/dev/null 2>&1 </dev/null &); sleep .4")
        self.assertIn("by a program in the workspace", self.run_docker("run", "--rm", "-p", "127.0.0.1:18089:80", ALPINE, "true").stderr.decode())
        self.guest("pkill -f 'http.server 18089'")
        self.assertIsNone(self.ask(18089))
        # A range: the first that is free.
        self.server("range", "-p", "127.0.0.1:18080-18085:80")
        self.assertEqual(self.docker("port", "range"), "80/tcp -> 127.0.0.1:18082\n")
        self.server("workspace", "--network", "host", "-p", "127.0.0.1:18086:8086", port="8086")
        self.assertEqual(self.ask(18086), b"this is workspace\n")
        self.network("ports")
        self.server("user", "--network", "ports", "-p", "127.0.0.1:18087:80")
        self.assertEqual(self.ask(18087), b"this is user\n")
        self.assertEqual(self.guest("/opt/boxcrane/busybox nc -w 2 127.0.0.1 18087 </dev/null"), "this is user\n")
        # It moves on with its container to another network.
        self.docker("network", "connect", "bridge", "user")
        self.docker("network", "disconnect", "ports", "user")
        self.assertEqual(self.ask(18087), b"this is user\n")

    def test_ports_are_free_at_once(self):
        # Ports that were open before this are others' affair.
        self.docker("run", "--rm", "-p", "18100:80", ALPINE, "true")
        time.sleep(.5)
        files, before = self.vm_files()
        for turn in range(4):
            for how in (("stop", "-t", "0"), ("kill",), ("rm", "-f"), ("restart", "-t", "0")):
                self.server("short", "-p", "127.0.0.1:18100:80", "-p", "18101:80", "-p", "18102:53/udp")
                self.assertEqual(self.ask(18100), b"this is short\n")
                held = socket.create_connection(("127.0.0.1", 18101))
                self.docker(*how, "short")
                if how[0] == "restart":
                    self.assertEqual(self.ask(18100), b"this is short\n")
                    self.docker("rm", "-f", "short")
                self.assertIsNone(self.ask(18100), how)
                for kind, port in ((socket.SOCK_STREAM, 18100), (socket.SOCK_STREAM, 18101), (socket.SOCK_DGRAM, 18102)):
                    with socket.socket(socket.AF_INET, kind) as s:
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        s.bind(("0.0.0.0", port))
                held.close()
                self.run_docker("rm", "-f", "short")
        # One that ends by itself.
        self.docker("run", "--rm", "-p", "127.0.0.1:18100:80", ALPINE, "true")
        self.assertIsNone(self.ask(18100))
        # The engine ends, and meanwhile a container with ports as well.
        self.server("lives", "-p", "127.0.0.1:18103:80")
        self.server("dies", "-p", "127.0.0.1:18104:80")
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "dies").strip()
        self.end("docker", f" {pid}")
        self.assertEqual(self.ask(18103), b"this is lives\n")
        for _ in range(100):
            if self.ask(18104) is None:
                break
            time.sleep(.05)
        self.assertIsNone(self.ask(18104))
        self.assertEqual(self.docker("port", "lives"), "80/tcp -> 127.0.0.1:18103\n")
        self.docker("rm", "-f", "lives", "dies")
        self.end("keeper")
        for _ in range(60):
            now, listens = self.vm_files()
            if now <= files + 20 and listens == before:
                break
            time.sleep(.1)
        self.assertEqual(listens, before)
        self.assertLessEqual(now, files + 20)

    def test_streams_through_ports(self):
        """Long ones go through memory that the VM lends to the Mac. Every byte has to be right, in both directions and at once."""
        size = 300_000_000
        self.container("--name", "big", "-p", "127.0.0.1::80", "-p", "127.0.0.1::81", command=("sh", "-c", f"head -c {size} /dev/urandom > /f; nc -lk -p 81 -e sha256sum & exec nc -lk -p 80 -e cat /f"))
        for _ in range(100):
            if self.says("big", f"stat -c %s /f; grep -c ':0050 ' /proc/net/tcp*").startswith(f"{size}\n"):
                break
            time.sleep(.1)
        down, up = (int(self.docker("port", "big", p).split(":")[1]) for p in ("80", "81"))
        want = self.docker("exec", "big", "sha256sum", "/f").split()[0]

        # nc lets only one client wait. When several come at the same moment, Linux can lose one of them there, and on this side
        # nobody hears of that. So they come one after the other.
        def fetch(i):
            time.sleep(i * .05)
            h = hashlib.sha256()
            with socket.create_connection(("127.0.0.1", down), 20) as s:
                while data := s.recv(1 << 20):
                    h.update(data)
            return h.hexdigest()

        def send(i):
            data = os.urandom(1 << 20) * (size >> 20) + b"x" * i
            time.sleep(i * .05)
            with socket.create_connection(("127.0.0.1", up), 20) as s:
                s.sendall(data)
                s.shutdown(socket.SHUT_WR)
                return s.recv(1000).split()[0].decode() == hashlib.sha256(data).hexdigest()

        time.sleep(.3)
        self.assertEqual(fetch(0), want)
        self.assertTrue(send(1))
        if not APPLE:
            self.assertNotEqual(self.guest("cat /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages").strip(), "0")
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            self.assertEqual(set(pool.map(fetch, range(4))), {want})
            self.assertTrue(all(pool.map(send, range(4))))
        # Many short ones at once, more than there are places. Not to nc, which lets hardly anybody wait.
        self.container("--name", "small", "-p", "127.0.0.1::80")
        port = int(self.docker("port", "small", "80").split(":")[1])
        self.guest("cat > /srv/small.py", data=b"import socket\ns = socket.create_server(('', 80), backlog=1024)\nwhile True: c, _ = s.accept(); c.sendall(b'this is small\\n'); c.close()\n")
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "small").strip()
        self.addCleanup(self.guest, "pkill -f '^python3 /srv/small[.]py' || true")
        self.guest(f"(setsid nsenter -t {pid} -n python3 /srv/small.py >/dev/null 2>&1 </dev/null &); sleep .4")
        with concurrent.futures.ThreadPoolExecutor(64) as pool:
            self.assertEqual(set(pool.map(lambda _: self.ask(port), range(600))), {b"this is small\n"})

    def test_datagrams_through_ports(self):
        self.container("--name", "echo", "-p", "127.0.0.1:18110:53/udp", "-p", "18111:53/udp", "-v", "/srv/udp:/s", image=UBUNTU)
        self.guest("cat > /srv/udp/echo.py", data=b"""
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", 53)); seen = {}
while True:
    d, a = s.recvfrom(65535); seen.setdefault(a, len(seen)); s.sendto(b"%d:" % seen[a] + d, a)
""")
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", "echo").strip()
        self.addCleanup(self.guest, "pkill -f '^python3 /srv/udp/echo[.]py' || true")
        self.guest(f"(setsid nsenter -t {pid} -n python3 /srv/udp/echo.py >/dev/null 2>&1 </dev/null &)")
        time.sleep(.4)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as a, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b, socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as c:
            for s, to in ((a, ("127.0.0.1", 18110)), (b, ("127.0.0.1", 18110)), (c, ("::1", 18111))):
                s.settimeout(5)
                s.connect(to)
            numbers = set()
            for s in (a, b, c):
                for data in (b"x", b"", os.urandom(1400), os.urandom(9000)):
                    s.send(data)
                    number, _, back = s.recv(65535).partition(b":")
                    self.assertEqual(back, data)
                numbers.add(number)
            # The server can tell them apart.
            self.assertEqual(len(numbers), 3)
        self.docker("rm", "-f", "echo")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 18110))

    def in_network_of(self, name, script, *args):
        """Runs a Python program of the workspace in the network of a container, because the images have none."""
        pid = self.docker("inspect", "-f", "{{.State.Pid}}", name).strip()
        self.guest(f"cat > /srv/{name}.py", data=script.encode())
        self.guest(f"(setsid nsenter -t {pid} -n python3 /srv/{name}.py {' '.join(args)} >/dev/null 2>&1 </dev/null &)")
        # It would outlive its container, and keep the network of that with it.
        self.addCleanup(self.guest, f"pkill -f '^python3 /srv/{name}[.]py' || true")
        # Until it listens. On a busy Mac that can take a while.
        self.guest(f"for i in $(seq 100); do [ -n \"$(nsenter -t {pid} -n ss -Hlnut)\" ] && exit; sleep .05; done; exit 1")

    def test_an_address_that_somebody_still_has(self):
        """Processes of the workspace keep the networks of containers that are gone. After an engine has ended, the next one
        must not give the same addresses to others, who would then hear nothing, neither at the start nor later."""
        address = lambda c, network="bridge": self.docker("inspect", "-f", '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % network, c).strip()
        self.network("old")
        self.network("inner", "--internal")
        # An engine that begins in the same place each time gives the first ones out now, and again after its end.
        self.end("docker")
        self.addCleanup(self.guest, "pkill -f '^sleep 987' || true")
        old = set()
        for k in range(4):
            for network in ("bridge", "old"):
                self.container("--name", "gone", "--network", network)
                pid = self.docker("inspect", "-f", "{{.State.Pid}}", "gone").strip()
                old.add(address("gone", network))
                self.guest(f"(setsid nsenter -t {pid} -n sleep 987 >/dev/null 2>&1 </dev/null &); sleep .1")
                self.docker("rm", "-f", "gone")
        self.end("docker")
        self.assertIn("veth", self.guest("ls /sys/class/net/docker0/brif"))
        for k in range(5):
            self.server(f"new{k}", "-p", f"127.0.0.1:{18190 + k}:80", "--network", ("bridge", "old", "inner")[k % 3])
            if k % 3 == 2:
                self.docker("network", "connect", ("bridge", "old")[k % 2], f"new{k}")
            now = {n: address(f"new{k}", n) for n in json.loads(self.docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", f"new{k}"))}
            # On other networks the new engine has taken the old cables away.
            self.assertNotIn(now.get("bridge"), old)
            t = time.time()
            self.assertEqual(self.ask(18190 + k), b"this is new%d\n" % k)
            self.assertLess(time.time() - t, 1)

    def test_an_address_goes_on_at_once(self):
        """Many containers have the same address one after the other, and with it the same hardware address. The others in
        the network reach the one that is there, and Linux takes the cables of those before away in the end."""
        self.network("turns", "--subnet", "10.95.0.0/24")
        self.container("--name", "asks", "--network", "turns")
        cables = "ls /sys/class/net | grep -c '^veth'"
        before = int(self.guest(cables))
        for k in range(20):
            # Now and then a process of the workspace holds the old network for a while.
            if k % 5 == 4:
                pid = self.docker("inspect", "-f", "{{.State.Pid}}", f"turn{k - 1}").strip()
                self.guest(f"(setsid nsenter -t {pid} -n sleep 2 >/dev/null 2>&1 </dev/null &); sleep .1")
            self.run_docker("rm", "-f", f"turn{k - 1}")
            # Some choose their hardware address, and the others know another one by then.
            self.server(f"turn{k}", "--network", "turns", "--ip", "10.95.0.9", "-p", "127.0.0.1:18199:80", *(["--mac-address", f"02:42:0a:5f:77:{k:02x}"] if k % 3 == 1 else []))
            t = time.time()
            said = self.says("asks", "for i in 1 2 3 4 5 6 7 8 9; do nc -w 1 10.95.0.9 80 && break; sleep .02; done")
            self.assertEqual(said, f"this is turn{k}\n")
            self.assertEqual(self.ask(18199), b"this is turn%d\n" % k)
            self.assertLess(time.time() - t, .9)
        self.docker("rm", "-f", "turn19")
        # An engine has given out a hardware address, and the next one does not know which.
        self.server("odd", "--network", "turns", "--ip", "10.95.0.9", "--mac-address", "02:42:0a:5f:77:99")
        self.assertEqual(self.says("asks", "nc -w 1 10.95.0.9 80"), "this is odd\n")
        self.end("docker")
        self.docker("rm", "-f", "odd")
        self.server("even", "--network", "turns", "--ip", "10.95.0.9")
        t = time.time()
        self.assertEqual(self.says("asks", "for i in 1 2 3; do nc -w 1 10.95.0.9 80 && break; sleep .02; done"), "this is even\n")
        self.assertLess(time.time() - t, .9)
        self.docker("rm", "-f", "even")
        for _ in range(60):
            if (now := int(self.guest(cables))) <= before:
                break
            time.sleep(.1)
        self.assertLessEqual(now, before)

    def test_udp_ports_that_the_mac_chooses(self):
        """At all addresses and at one. A program of the Mac that has a port at one address keeps it."""
        self.container("--name", "picks", "-p", "53/udp", "-p", "127.0.0.1::53/udp")
        self.container("--name", "every", "-P", "--expose", "53/udp")
        for name, many in (("picks", 2), ("every", 1)):
            self.in_network_of(name, "import socket\ns = socket.socket(2, 2); s.bind(('', 53))\nwhile True: d, a = s.recvfrom(9999); s.sendto(b'back ' + d, a)")
            ports = [p["HostPort"] for p in json.loads(self.docker("inspect", name))[0]["NetworkSettings"]["Ports"]["53/udp"]]
            self.assertEqual(len(set(ports)), many)
            for port in set(ports):
                for family, at in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
                    if at == "::1" and ports.count(port) == 1:
                        continue
                    with socket.socket(family, socket.SOCK_DGRAM) as s:
                        s.settimeout(5)
                        s.sendto(b"there", (at, int(port)))
                        self.assertEqual(s.recv(100), b"back there")
        self.docker("run", "--rm", "--expose", "5060/sctp", ALPINE, "true")
        self.assertIn("SCTP", self.run_docker("run", "--rm", "-P", "--expose", "5060/sctp", ALPINE, "true").stderr.decode())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 18216))
            self.assertIn("allocated", self.run_docker("run", "--rm", "-p", "18216:53/udp", ALPINE, "true").stderr.decode())

    def test_a_container_from_an_engine_before(self):
        """That took something without a word which this one refuses. The container stays, and its start says what it is."""
        names = "older", "other", "third"
        for name in names:
            self.container("--name", name, "--label", "team=a", "--restart", "always", command=("sleep", "77"))
            self.docker("stop", "-t", "0", name)
        ids = self.docker("ps", "-aq", "--no-trunc", "--filter", "label=team=a").split()
        image = self.docker("commit", "--change", "VOLUME data", "other").strip()
        self.addCleanup(self.run_docker, "rmi", "-f", image)
        self.guest("python3 -", data=f"""
import json
for id, wish in zip({[self.docker("inspect", "-f", "{{.Id}}", n).strip() for n in names]!r}, ("mount", "sctp", "image")):
    path = "/var/lib/boxcrane/docker/containers/" + id + "/state.json"; v = json.load(open(path)); r = json.loads(v["request"])
    if wish == "mount": r["HostConfig"]["Mounts"] = [dict(Type="bind", Source="/srv", Target="/data", BindOptions=dict(Propagation="rslave"))]
    elif wish == "sctp": r["ExposedPorts"] = {{"5060/sctp": {{}}}}
    else: v["image_id"] = "{image}"
    v["request"] = json.dumps(r); json.dump(v, open(path, "w"))
""".encode())
        self.machine("stop")
        self.start()
        for _ in range(2):
            self.assertEqual(sorted(self.docker("ps", "-aq", "--no-trunc", "--filter", "label=team=a").split()), sorted(ids))
            for name in names:
                self.assertEqual(self.docker("inspect", "-f", "{{.Path}} {{.Args}} {{.Config.Labels.team}} {{.HostConfig.RestartPolicy.Name}}", name), "sleep [77] a always\n")
            self.assertIn("rslave", self.docker("inspect", "older"))
            self.assertIn("propagation rslave", self.run_docker("start", "older").stderr.decode())
            self.assertIn("invalid volume: data", self.run_docker("start", "third").stderr.decode())
            self.end("docker")
        self.docker("start", "other")
        self.docker("rm", "-f", *names)

    def test_an_address_rests_no_longer_than_it_has_to(self):
        """One of two ports for the same server is taken on the Mac. The other one has been open for a moment."""
        self.network("rests", "--subnet", "10.94.0.0/24")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 18215))
            for _ in range(3):
                p = self.run_docker("run", "-d", "--name", "both", "--network", "rests", "--ip", "10.94.0.9", "-p", "127.0.0.1:18214:53/udp", "-p", "127.0.0.1:18215:53/udp", ALPINE, "sleep", "999")
                self.assertNotEqual(p.returncode, 0)
                begin = time.time()
                self.docker("rm", "both")
                self.docker("run", "--rm", "--network", "rests", "--ip", "10.94.0.9", ALPINE, "true")
                self.assertLess(time.time() - begin, 3)

    def test_ports_follow_their_container(self):
        """Never to somebody else, who may have its address by now."""
        self.network("here", "--subnet", "10.97.0.0/24")
        self.network("there")
        self.server("moves", "--network", "here", "--ip", "10.97.0.10", "-p", "127.0.0.1:18140:80")
        self.assertEqual(self.ask(18140), b"this is moves\n")
        self.docker("network", "disconnect", "here", "moves")
        self.server("heir", "--network", "here", "--ip", "10.97.0.10")
        inside = "/opt/boxcrane/busybox nc -w 1 127.0.0.1 18140 </dev/null || true"
        self.assertEqual((self.ask(18140), self.guest(inside), self.docker("port", "moves")), (b"", "", ""))
        # Still its own.
        self.assertIn("already allocated", self.run_docker("run", "--rm", "-p", "18140:80", ALPINE, "true").stderr.decode())
        self.docker("network", "connect", "there", "moves")
        self.assertEqual((self.ask(18140), self.guest(inside)), (b"this is moves\n", "this is moves\n"))
        self.end("docker")
        self.assertEqual(self.ask(18140), b"this is moves\n")
        self.docker("rm", "-f", "moves", "heir")
        # One that nobody outside can reach has no ports, until it gets a network that leads there.
        self.network("inside", "--internal")
        self.server("late", "--network", "inside", "-p", "127.0.0.1:18142:80", "-p", "127.0.0.1:18143:80")
        self.assertEqual((self.ask(18142), self.docker("port", "late")), (None, ""))
        with socket.create_server(("127.0.0.1", 18143)):
            p = self.run_docker("network", "connect", "there", "late")
            self.assertIn(b"already allocated", p.stderr)
        self.assertEqual((self.ask(18142), self.docker("port", "late")), (None, ""))
        self.assertEqual(self.says("late", "ls /sys/class/net | tr '\\n' ' '"), "eth0 lo ")
        self.docker("network", "connect", "there", "late")
        self.assertEqual((self.ask(18142), self.ask(18143)), (b"this is late\n", b"this is late\n"))
        self.assertEqual(len(self.docker("port", "late").splitlines()), 2)
        self.end("docker")
        self.assertEqual(self.ask(18142), b"this is late\n")
        self.docker("rm", "-f", "late")
        self.assertIsNone(self.ask(18142))
        # Whoever is still on the way when a container ends does not arrive at the next one with that address.
        self.container("--name", "full", "--network", "here", "--ip", "10.97.0.10", "-p", "127.0.0.1:18141:80")
        self.in_network_of("full", "import socket, time\ns = socket.socket(); s.setsockopt(1, 2, 1); s.bind(('', 80)); s.listen(0); time.sleep(999)\n")
        held = [socket.create_connection(("127.0.0.1", 18141)) for _ in range(4)]
        time.sleep(.3)
        self.docker("rm", "-f", "full")
        self.server("heir", "--network", "here", "--ip", "10.97.0.10")
        for s in held:
            s.settimeout(4)
            with contextlib.suppress(ConnectionResetError):
                self.assertEqual(s.recv(100), b"")
            s.close()

    def test_ports_that_others_have(self):
        lan = next((a for a in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", subprocess.run(["ifconfig"], capture_output=True, text=True).stdout) if not a.startswith("127.")), None)
        def refused(*args):
            p = self.run_docker("run", "--rm", *args, ALPINE, "true")
            self.assertIn(b"already allocated", p.stderr, args)
        # A program with a certain address of the Mac, however it has asked for that.
        for options in ((), (socket.SO_REUSEADDR,), (socket.SO_REUSEPORT,), (socket.SO_REUSEADDR, socket.SO_REUSEPORT)):
            for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::"), *([(socket.AF_INET, lan)] if lan else [])):
                with socket.socket(family) as s:
                    for o in options:
                        s.setsockopt(socket.SOL_SOCKET, o, 1)
                    s.bind((host, 0))
                    s.listen()
                    refused("-p", f"{s.getsockname()[1]}:80")
        # Two containers.
        for one, two in (("18150:80", "127.0.0.1:18150:80"), ("127.0.0.1:18150:80", "18150:80"), ("127.0.0.1:18150:80", "127.0.0.1:18150:80"), *([(f"{lan}:18150:80", "18150:80"), ("18150:80", f"{lan}:18150:80")] if lan else [])):
            self.server("first", "-p", one)
            refused("-p", two)
            self.docker("rm", "-f", "first")
        # Different ones, so that is fine.
        self.server("first", "-p", "127.0.0.1:18150:80")
        self.server("second", "-p", "[::1]:18150:80")
        self.assertEqual((self.ask(18150), self.ask(18150, "::1")), (b"this is first\n", b"this is second\n"))
        # bx forward does not take it away, either.
        self.server("third", "-p", "18151:80")
        p = subprocess.run([*self.machine_command("forward"), "18151:22"], env=self.env, capture_output=True, timeout=20)
        self.assertIn(b"in use", p.stderr)
        self.assertEqual(self.ask(18151), b"this is third\n")
        # Nor a container what a forward has, as long as that runs.
        p = subprocess.Popen([*self.machine_command("forward"), "18152:22"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.until(lambda: (self.ask(18152) or b"").startswith(b"SSH"))
            for wish in ("18152:80", "127.0.0.1:18152:80"):
                refused("-p", wish)
            self.assertTrue(self.ask(18152).startswith(b"SSH"))
        finally:
            p.terminate()
            p.wait(10)

    def test_very_many_datagram_ports(self):
        """Ranges for voice and video. They take nothing from anybody else, also if each of them is used."""
        self.server("web", "-p", "127.0.0.1:18160:80")
        self.docker("run", "-d", "--name", "range0", "-p", "127.0.0.1:21000-21249:21000-21249/udp", ALPINE, "sleep", "999")
        self.docker("run", "-d", "--name", "range1", "-p", "127.0.0.1:22000-22249:21000-21249/udp", ALPINE, "sleep", "999")
        self.addCleanup(self.run_docker, "rm", "-f", "range0", "range1")
        self.in_network_of("range0", "import select, socket\nall = []\nfor p in range(21000, 21250): s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(('', p)); all.append(s)\nwhile True:\n    for s in select.select(all, [], [])[0]: d, a = s.recvfrom(65535); s.sendto(b'%d ' % s.getsockname()[1] + d * 2, a)\n")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(5)
            for option in (socket.SO_RCVBUF, socket.SO_SNDBUF):
                s.setsockopt(socket.SOL_SOCKET, option, 1 << 20)
            for p in range(21000, 21250):
                s.sendto(b"x", ("127.0.0.1", p + 1000))
                s.sendto(b"x", ("127.0.0.1", p))
                self.assertEqual(s.recvfrom(100), (b"%d xx" % p, ("127.0.0.1", p)))
            for size in (4000, 9000, 30000):
                s.sendto(b"y" * size, ("127.0.0.1", 21000))
                self.assertEqual(len(s.recv(65535)), 2 * size + 6)
        # More clients than a process of the guest can have sockets. The last ones are served as well.
        for _ in range(1100):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(5)
                s.sendto(b"z", ("127.0.0.1", 21001))
                self.assertEqual(s.recv(100), b"21001 zz")
        self.assertEqual(self.ask(18160), b"this is web\n")
        t = time.time()
        self.assertEqual(self.guest("echo hi"), "hi\n")
        self.assertLess(time.time() - t, 1)

    def test_very_many_clients_of_a_port(self):
        """Whoever finds no place waits for one, and does not keep others from theirs."""
        self.container("--name", "keeps", "-p", "127.0.0.1:18170:80")
        self.server("web", "-p", "127.0.0.1:18171:80")
        self.in_network_of("keeps", "import socket\ns = socket.create_server(('', 80), backlog=4096); all = []\nwhile True: c, _ = s.accept(); c.sendall(b'hi'); all.append(c)\n")
        each = 32 if APPLE else 192
        held = []
        for _ in range(each + 100):
            s = socket.create_connection(("127.0.0.1", 18170), 5)
            held.append(s)
        self.addCleanup(lambda: [s.close() for s in held])
        for s in held[:each]:
            s.settimeout(5)
            self.assertEqual(s.recv(10), b"hi")
        self.assertEqual(select.select(held[each:], [], [], .3)[0], [])
        self.assertEqual(self.ask(18171), b"this is web\n")
        self.assertEqual(self.guest("echo hi"), "hi\n")
        self.docker("rm", "-f", "keeps")
        for s in held[each:]:
            s.settimeout(5)
            with contextlib.suppress(ConnectionResetError):
                self.assertEqual(s.recv(10), b"")

    def test_a_server_that_hangs_keeps_nobody_from_others(self):
        """More clients than may wait at all come to a port whose server never takes them."""
        self.server("web", "-p", "127.0.0.1:18180:80")
        self.container("--name", "hangs", "-p", "127.0.0.1:18181:80", "-p", "127.0.0.1:18182:81")
        self.in_network_of("hangs", "import socket, time\nall = [socket.create_server(('', p), backlog=0) for p in (80, 81)]\ntime.sleep(9999)\n")
        held = []
        self.addCleanup(lambda: [s.close() for s in held])
        for k in range(700):
            for port in (18181, 18182):
                s = socket.socket()
                s.setblocking(False)
                s.connect_ex(("127.0.0.1", port))
                held.append(s)
        for k in range(20):
            t = time.time()
            try:
                said = self.ask(18180)
            except OSError as e:
                said = repr(e)
            took = time.time() - t
            if said != b"this is web\n" or took > 1:
                pid = self.docker("inspect", "-f", "{{.State.Pid}}", "web").strip()
                here = self.guest(f"cat /proc/loadavg; ps -eo stat,wchan:20,args | grep -c '/init'; ss -tnp state syn-sent | grep -v ':8[01] ' | head -3; ip neigh | grep 172.17; bridge fdb show br docker0 2>/dev/null | grep -v permanent; nsenter -t {pid} -n ss -tna")
                self.fail(f"question {k}: {said} after {took:.1f} s, {self.vm_files()[0]} files. {here}")
        # Those who reset while they wait or upload do not stay. macOS loses some of these resets, and only asks after 30 s.
        for s in held:
            # Those who found no room to wait, not even with macOS, which has 128 places for each port, were reset by it.
            with contextlib.suppress(OSError):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
            s.close()
        for _ in range(100):
            if self.vm_files()[0] < 300:
                break
            time.sleep(.5)
        self.assertLess(self.vm_files()[0], 300)

    def test_a_client_that_is_cut_off_or_leaves_early(self):
        """What a client has sent before it closed all arrives, and half an upload does not look like a whole one."""
        self.container("--name", "late", "-p", "127.0.0.1:18183:80")
        self.in_network_of("late", """
import socket, threading, time
s = socket.create_server(("", 80), backlog=64); said = {}
def serve(c):
    name = c.recv(1); n = 1; time.sleep(1.5)
    try:
        while d := c.recv(1 << 16): n += len(d)
        said[name] = f"{n} end"
    except ConnectionResetError: said[name] = "reset"
    c.close()
while True:
    c, _ = s.accept()
    if c.recv(1, socket.MSG_PEEK) == b"?": c.recv(1); c.sendall(repr(said).encode()); c.close()
    else: threading.Thread(target=serve, args=(c,)).start()
""")
        for name, size, reset in ((b"a", 1_500_000, False), (b"b", 1_500_000, True), (b"c", 30_000_000, True)):
            s = socket.create_connection(("127.0.0.1", 18183), 5)
            s.settimeout(.5)
            with contextlib.suppress(socket.timeout):
                s.sendall(name * size)
            if reset:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
            s.close()
        # macOS loses a reset now and then, and only asks after 30 s whether a silent client is still there.
        for _ in range(100):
            said = eval(self.ask(18183, data=b"?"))
            if len(said) == 3:
                break
            time.sleep(.5)
        self.assertEqual(said, {b"a": "1500000 end", b"b": "reset", b"c": "reset"})

    def test_a_server_that_ends_its_side_first(self):
        """`nc -l > file` does, because nothing comes from its stdin. It still gets all of an upload, however slowly it reads."""
        self.container("--name", "file", "-p", "127.0.0.1:18190:80", command=("sh", "-c", "nc -l -p 80 > /tmp/file; wc -c < /tmp/file; sleep 999"))
        self.docker("exec", "file", "sh", "-c", "until netstat -ln | grep -q :80; do sleep .05; done")
        self.container("--name", "half", "-p", "127.0.0.1:18191:80")
        self.in_network_of("half", """
import socket, threading, time
s = socket.create_server(("", 80), backlog=64); said = {}
def serve(c):
    name = c.recv(1); n = 1
    if name == b"b": time.sleep(1.5)
    c.shutdown(socket.SHUT_WR)
    if name == b"b": time.sleep(1.5)
    try:
        while d := c.recv(1 << 16): n += len(d); time.sleep(.002)
        said[name] = f"{n} end"
    except ConnectionResetError: said[name] = "reset"
    c.close()
while True:
    c, _ = s.accept()
    if c.recv(1, socket.MSG_PEEK) == b"?": c.recv(1); c.sendall(repr(said).encode()); c.close()
    else: threading.Thread(target=serve, args=(c,)).start()
""")

        def upload(port, data, reset=False):
            with socket.create_connection(("127.0.0.1", port), 5) as s:
                s.settimeout(30)
                s.sendall(data)
                if reset:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
                else:
                    s.shutdown(socket.SHUT_WR)
                    self.assertEqual(s.recv(1), b"")

        upload(18190, bytes(60_000_000))
        # The second client has finished before the server ends its side, and the third is cut off after that.
        for name, size, reset in ((b"a", 20_000_000, False), (b"b", 1_500_000, False), (b"c", 20_000_000, True)):
            upload(18191, name * size, reset)
        for _ in range(100):
            said, file = eval(self.ask(18191, data=b"?")), self.docker("logs", "file").strip()
            if len(said) == 3 and file:
                break
            time.sleep(.5)
        self.assertEqual((said, file), ({b"a": "20000000 end", b"b": "1500000 end", b"c": "reset"}, "60000000"))

    def test_datagrams_that_wait_do_not_reach_the_next(self):
        """The workspace is slow to take the Mac's call. Meanwhile the container is gone, and another one has its address."""
        slow = self.guest("""python3 - <<'E'
import ctypes, os, socket
libc = ctypes.CDLL(None)
for p in filter(str.isdigit, os.listdir("/proc")):
    try: k, all = os.pidfd_open(int(p)), os.listdir(f"/proc/{p}/fd")
    except OSError: continue
    for fd in (libc.syscall(438, k, int(n), 0) for n in all):
        if fd < 0: continue
        try:
            with socket.socket(fileno=fd) as s:
                if s.family == socket.AF_VSOCK and s.getsockopt(1, 30) and s.getsockname()[1] == 1025: print(p)
        except OSError: pass
    os.close(k)
E""").split()[-1]
        self.network("next", "--subnet", "10.97.0.0/24")
        self.container("--name", "first", "--network", "next", "--ip", "10.97.0.10", "-p", "127.0.0.1:18192:53/udp")
        self.guest(f"(setsid sh -c 'kill -STOP {slow}; sleep 3; kill -CONT {slow}' >/dev/null 2>&1 </dev/null &); sleep .3")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for k in range(20):
                s.sendto(b"secret %d\n" % k, ("127.0.0.1", 18192))
                time.sleep(.005)
        # In a VM of Apple's this waits as well, because Docker's socket goes the same way.
        self.docker("rm", "-f", "first")
        self.container("--name", "second", "--network", "next", "--ip", "10.97.0.10", command=("nc", "-ul", "-p", "53"))
        time.sleep(3.5)
        self.assertEqual(self.docker("logs", "second"), "")
        self.docker("rm", "-f", "second")
        # And once the call is there, but whoever has it in the workspace is slow.
        self.container("--name", "loud", "--network", "next", "-p", "127.0.0.1:18193:53/udp")
        self.container("--name", "first", "--network", "next", "--ip", "10.97.0.10", "-p", "127.0.0.1:18192:53/udp", command=("nc", "-ul", "-p", "53"))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"hello\n", ("127.0.0.1", 18192))
            for _ in range(50):
                if self.docker("logs", "first") == "hello\n":
                    break
                time.sleep(.1)
            slow = self.guest("ss -Hunp dst 10.97.0.10 | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2").strip()
            self.guest(f"(setsid sh -c 'kill -STOP {slow}; sleep 2; kill -CONT {slow}' >/dev/null 2>&1 </dev/null &); sleep .3")
            for k in range(20):
                s.sendto(b"secret %d\n" % k, ("127.0.0.1", 18192))
            # Others have much more to say meanwhile, so all is full.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            for _ in range(60):
                s.sendto(bytes(60_000), ("127.0.0.1", 18193))
                time.sleep(.002)
        self.docker("rm", "-f", "first")
        self.container("--name", "second", "--network", "next", "--ip", "10.97.0.10", "-p", "127.0.0.1:18192:53/udp", command=("nc", "-ul", "-p", "53"))
        time.sleep(2.5)
        self.assertEqual(self.docker("logs", "second"), "")
        # Nothing answers for long, and nobody else says anything to the engine: the address does not rest for ever.
        self.docker("rm", "-f", "second")
        self.container("--name", "first", "--network", "next", "--ip", "10.97.0.10", "-p", "127.0.0.1:18192:53/udp", command=("nc", "-ul", "-p", "53"))
        self.guest(f"(setsid sh -c 'kill -STOP {slow}; sleep 9; kill -CONT {slow}' >/dev/null 2>&1 </dev/null &); sleep .3")
        self.docker("rm", "-f", "first")
        t = time.time()
        self.container("--name", "second", "--network", "next", "--ip", "10.97.0.10", "-p", "127.0.0.1:18192:53/udp", command=("nc", "-ul", "-p", "53"))
        self.assertLess(time.time() - t, 6.5)
        time.sleep(4)
        # It gets its own all the same.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"for you\n", ("127.0.0.1", 18192))
        time.sleep(.5)
        self.assertEqual(self.docker("logs", "second"), "for you\n")

    def test_the_port_for_the_mac_is_taken(self):
        """Somebody with root has the port at which the Mac calls the engine. A start with a port fails soon, and says why."""
        self.guest("cat > /srv/squat.py", data=b"""import socket, time
while True:
    s = socket.socket(40, 1)
    try: s.bind((0xFFFFFFFF, 1000)); s.listen(); break
    except OSError: s.close()
print("mine", flush=True); time.sleep(999)
""")
        end = "pkill -f '^python3 /srv/squat[.]py' || true"
        self.addCleanup(self.guest, end)
        self.guest("(setsid python3 /srv/squat.py >/srv/squat.log 2>&1 </dev/null &); sleep .3")
        for _ in range(8):
            self.end("docker")
            if self.guest("cat /srv/squat.log"):
                break
        else:
            self.fail("the engine was always faster")
        t = time.time()
        p = self.run_docker("run", "-d", "--rm", "--name", "refused", "-p", "127.0.0.1:18193:80", ALPINE, "sleep", "99", timeout=20)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"port 1000", p.stderr)
        self.assertLess(time.time() - t, 8)
        self.docker("inspect", "refused", code=1)
        self.docker("run", "--rm", ALPINE, "true")
        # A container that runs gets its first network that leads outside, and meanwhile the engine ends.
        self.network("inside", "--internal")
        self.network("outside")
        self.server("late", "--network", "inside", "-p", "127.0.0.1:18196:80")
        self.server("noted", "--network", "inside", "-p", "127.0.0.1:18194:80", "-p", "127.0.0.1:18195:80")
        both = [threading.Thread(target=self.run_docker, args=("network", "connect", "outside", c)) for c in ("late", "noted")]
        for t in both:
            t.start()
        time.sleep(1)
        # With this, all of it is noted down as it is just now, so the next engine goes on from there by itself.
        self.docker("rename", "noted", "known")
        self.end("docker")
        for t in both:
            t.join()
        self.guest(end)
        for port in (18194, 18195):
            self.until(lambda: self.ask(port))
            self.assertEqual(self.ask(port), b"this is noted\n")
        if "outside" not in self.docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", "late"):
            self.docker("network", "connect", "outside", "late")
        for _ in range(50):
            if self.ask(18196):
                break
            time.sleep(.1)
        self.assertEqual(self.ask(18196), b"this is late\n")
        self.server("again", "-p", "127.0.0.1:18193:80")
        self.assertEqual(self.ask(18193), b"this is again\n")

    def test_half_of_something_does_not_look_whole(self):
        """Clients that reset while their stream moves to a ring, which is after 2 MB, and a server that resets a download."""
        self.container("--name", "cut", *(x for k in range(3) for x in ("-p", f"127.0.0.1:{18194 + k}:{80 + k}")))
        self.in_network_of("cut", """
import socket, struct, threading
ends = []
def up(c):
    n = 0
    try:
        while d := c.recv(1 << 16): n += len(d)
        ends.append(n)
    except ConnectionResetError: ends.append(-1)
    c.close()
def down(c): c.sendall(b"d" * 5_000_000); c.setsockopt(1, 13, struct.pack("ii", 1, 0)); c.close()
def tell(c): c.sendall(repr(ends).encode()); c.close()
def listen(port, what):
    s = socket.create_server(("", port), backlog=128)
    while True: c, _ = s.accept(); threading.Thread(target=what, args=(c,), daemon=True).start()
for port, what in ((82, tell), (81, down)): threading.Thread(target=listen, args=(port, what)).start()
listen(80, up)
""")
        end = time.time() + 20

        def upload(k):
            if time.time() > end:
                return
            with socket.create_connection(("127.0.0.1", 18194), 10) as s:
                # Whoever finds no place for so long is reset like the others.
                with contextlib.suppress(ConnectionError, socket.timeout):
                    s.sendall(bytes(2_050_000 + 850_000 * (k * 7 % 200) // 200))
                with contextlib.suppress(OSError):
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")

        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(upload, range(200)))
        # macOS loses some of these resets, and finds that out after 30 s. In a VM of Apple's these soon have most of its few
        # places.
        time.sleep(1)
        self.until(lambda: len(eval(self.ask(18196))) > (25 if APPLE else 60), 45)
        ends = eval(self.ask(18196))
        self.assertEqual([n for n in ends if n >= 0], [])
        # The same for one with the network of the workspace.
        self.container("--name", "cuthost", "--network", "host", "-p", "127.0.0.1:18197:9080", "-p", "127.0.0.1:18198:9082")
        self.in_network_of("cuthost", """
import socket, threading
ends = []
def up(c):
    try:
        while c.recv(1 << 16): pass
        ends.append(1)
    except ConnectionResetError: ends.append(-1)
    c.close()
def tell(c): c.sendall(repr(ends).encode()); c.close()
def listen(port, what):
    s = socket.create_server(("127.0.0.1" if port == 9080 else "::1", port), family=socket.AF_INET if port == 9080 else socket.AF_INET6, backlog=128)
    while True: c, _ = s.accept(); threading.Thread(target=what, args=(c,), daemon=True).start()
threading.Thread(target=listen, args=(9082, tell)).start(); listen(9080, up)
""")
        for k in range(16):
            with socket.create_connection(("127.0.0.1", 18197), 10) as s:
                s.sendall(bytes(300_000 * (k % 8 + 1)))
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
        # Those that macOS has lost are found out after 30 s.
        for _ in range(80):
            if len(ends := eval(self.ask(18198))) > 4:
                break
            time.sleep(.5)
        self.assertGreater(len(ends), 4)
        self.assertEqual(set(ends), {-1})
        for _ in range(20):
            got = 0
            with socket.create_connection(("127.0.0.1", 18195), 10) as s:
                try:
                    while d := s.recv(1 << 16):
                        got += len(d)
                    self.assertEqual(got, 5_000_000)
                except ConnectionResetError:
                    pass

    def test_whoever_leaves_makes_room(self):
        """As many clients as a port may have leave in the middle of a download, or read nothing and their server is gone. The
        next ones do not wait for those. And a server that answers before it has read all, and closes, is still heard."""
        many = 32 if APPLE else 192
        self.container("--name", "gives", *(x for k in range(3) for x in ("-p", f"127.0.0.1:{18200 + k}:{80 + k}")))
        self.in_network_of("gives", """
import socket, struct, threading
def small(c): c.sendall(b"here"); c.close()
def give(c):
    word = c.recv(1)
    if word == b"?": return small(c)
    try:
        for _ in range(60 if word == b"r" else 100000): c.sendall(b"g" * (1 << 20))
    except OSError: pass
    if word == b"r": c.setsockopt(1, 13, struct.pack("ii", 1, 0))
    c.close()
def reset(c):
    word = c.recv(1)
    if word == b"?": return small(c)
    c.settimeout(1)
    try:
        while True: c.sendall(b"g" * (1 << 20))
    except OSError: pass
    c.setsockopt(1, 13, struct.pack("ii", 1, 0)); c.close()
def early(c):
    if c.recv(1000)[:1] == b"L": c.sendall(b"l" * 1_200_000)
    else: c.sendall(b"413 too large")
    c.close()
def listen(port, what):
    s = socket.create_server(("", port), backlog=512)
    while True: c, _ = s.accept(); threading.Thread(target=what, args=(c,), daemon=True).start()
for port, what in ((82, early), (81, reset)): threading.Thread(target=listen, args=(port, what)).start()
listen(80, give)
""")

        def called(port, word):
            s = socket.create_connection(("127.0.0.1", port), 20)
            self.addCleanup(s.close)
            s.sendall(word)
            return s

        def next_ones(port, limit):
            def ask(_):
                with socket.create_connection(("127.0.0.1", port), limit) as s:
                    s.sendall(b"?")
                    return s.recv(100)

            t = time.time()
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                self.assertEqual(set(pool.map(ask, range(16))), {b"here"})
            self.assertLess(time.time() - t, limit)

        all = [called(18200, b"d") for _ in range(many)]
        for s in all:
            s.settimeout(20)
            self.assertEqual(s.recv(1), b"g")
        for k, s in enumerate(all):
            if k % 2:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
            s.close()
        next_ones(18200, 3)
        # These still have what macOS has taken for them, so they may keep their places for about 15 seconds, but no longer.
        all = [called(18201, b"r") for _ in range(many)]
        time.sleep(1.5)
        next_ones(18201, 18)
        # What they were sent before is there, and then they hear of it.
        self.assertGreater(len(all[0].recv(1000)), 0)
        with self.assertRaises(ConnectionResetError):
            while all[0].recv(1 << 20):
                pass
        heard = []
        for _ in range(20):
            with socket.create_connection(("127.0.0.1", 18202), 5) as s:
                s.settimeout(5)
                with contextlib.suppress(ConnectionError):
                    s.sendall(bytes(5_000_000))
                with contextlib.suppress(ConnectionError):
                    heard.append(s.recv(100))
        self.assertEqual(heard, [b"413 too large"] * 20)
        # Linux throws away what is still in the server's own buffer. Then it must not look whole. For all that Linux has
        # confirmed see test_the_last_of_an_answer_arrives.
        for k in range(20):
            with socket.create_connection(("127.0.0.1", 18202), 5) as s:
                got = 0
                with contextlib.suppress(ConnectionError):
                    s.sendall(b"L" * 3000)
                    time.sleep(.05 * (k % 3))
                    while d := s.recv(1 << 16):
                        got += len(d)
                    self.assertEqual(got, 1_200_000)

    def test_the_last_of_an_answer_arrives(self):
        """Servers close with something unread, which is a reset for Linux. What Linux had confirmed to them reaches the client
        all the same, and if the server had finished before, the client hears an end as usual."""
        self.container("--name", "last", *(x for k in range(3) for x in ("-p", f"127.0.0.1:{18210 + k}:{80 + k}")))
        self.in_network_of("last", """
import fcntl, socket, struct, threading, time
def left(c): return struct.unpack("i", fcntl.ioctl(c, 0x5411, bytes(4)))[0]
def serve(c, kind):
    n = struct.unpack(">Q", c.recv(8, socket.MSG_WAITALL))[0]
    if kind == 2: c.recv(1, socket.MSG_PEEK); c.sendall(b"E" * n); c.shutdown(1); c.close(); return
    sent, end = 0, time.time() + 40; c.setblocking(False)
    while sent < n and time.time() < end:
        try: sent += c.send(b"E" * min(65536, n - sent))
        except BlockingIOError: time.sleep(.001)
    if kind == 1: c.shutdown(1)
    # Until Linux has confirmed all of it, also the end.
    while left(c) and time.time() < end: time.sleep(.0005)
    c.close()
def listen(port, kind):
    s = socket.create_server(("", port), backlog=256)
    while True: c, _ = s.accept(); threading.Thread(target=serve, args=(c, kind), daemon=True).start()
for kind in (1, 2): threading.Thread(target=listen, args=(80 + kind, kind)).start()
listen(80, 0)
""")

        def ask(kind, n, rate=0, small=0, upload=0, pause=0):
            """How many bytes came, and whether they had an end as usual."""
            with socket.socket() as s:
                if small:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, small)
                s.settimeout(60)
                s.connect(("127.0.0.1", 18210 + kind))
                s.sendall(struct.pack(">Q", n) + bytes(1000))
                if upload:
                    def send():
                        with contextlib.suppress(OSError):
                            s.sendall(bytes(upload))
                    threading.Thread(target=send, daemon=True).start()
                    time.sleep(1)
                time.sleep(pause)
                got, begin = 0, time.time()
                try:
                    while d := s.recv(8192 if rate else 1 << 18):
                        got += len(d)
                        if rate:
                            time.sleep(max(0, begin + got / rate - time.time()))
                except ConnectionResetError:
                    return got, False
                return got, True

        with concurrent.futures.ThreadPoolExecutor(24) as pool:
            # These never pause, and take longer than nothing may move.
            slow = [(n, pool.submit(ask, 0, n, rate, small)) for n, rate, small in ((3_000_000, 200_000, 65536), (5_000_000, 400_000, 0), (5_000_000, 350_000, 0))]
            # These read nothing for a while, and then all.
            slow += [(n, pool.submit(ask, 0, n, pause=5)) for n in (400_000, 1_200_000, 3_000_000) for _ in range(4)]
            # 2 MB is where a stream moves to the shared memory.
            for n, times in ((2_800_000, 100), (3_000_000, 60), (900_000, 20), (6_000_000, 20)):
                self.assertEqual({ask(0, n) for _ in range(times)}, {(n, False)})
            self.assertEqual({ask(2, 13) for _ in range(40)}, {(13, True)})
            self.assertEqual({ask(1, 3_000_000) for _ in range(20)}, {(3_000_000, True)})
            # It reads late, and what it sends meanwhile meets a server that is gone.
            for n in (900_000, 2_000_000):
                self.assertEqual({got for got, _ in pool.map(lambda _: ask(1, n, upload=30_000_000), range(16))}, {n})
            for n, f in slow:
                self.assertEqual(f.result(), (n, False))

    def test_every_question_of_a_connection_is_answered(self):
        """Thousands are asked in one go, and the answers are read late, in small pieces and with pauses."""
        self.network("many")
        self.container("--name", "asks", "--network", "many")
        self.in_network_of("asks", """
import socket, struct, time
q = b"\\x12\\x34\\1\\0\\0\\1\\0\\0\\0\\0\\0\\0\\4asks\\0\\0\\1\\0\\1"; q = struct.pack(">H", len(q)) + q; said = []
for turn in range(6):
    s = socket.socket(); s.setsockopt(1, 8, 4096); s.connect(("127.0.0.11", 53)); s.settimeout(4); s.sendall(q * 3000)
    if turn % 2: s.shutdown(1)
    b = b""; time.sleep(.2)
    try:
        while len(b) < 3000 * (len(q) + 16) and (d := s.recv(1000 + 3000 * turn)):
            b += d
            if len(b) // 65000 != (len(b) - len(d)) // 65000: time.sleep(.02)
    except OSError: pass
    said.append(len(b) / (len(q) + 16))
open("/srv/asks.txt", "w").write(repr(said))
""")
        for _ in range(100):
            said = self.guest("cat /srv/asks.txt 2>/dev/null || true")
            if said:
                break
            time.sleep(.3)
        self.guest("rm -f /srv/asks.txt")
        self.assertEqual(eval(said), [3000] * 6)

    def test_names_over_connections_hold_up_nobody(self):
        self.network("busy")
        self.container("--name", "asks", "--network", "busy")
        self.in_network_of("asks", """
import socket, struct, threading, time
q = b"\\x12\\x34\\1\\0\\0\\1\\0\\0\\0\\0\\0\\0\\4asks\\0\\0\\1\\0\\1"; q = (struct.pack(">H", len(q)) + q) * 4000
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("", 9999))
def drain(s):
    while s.recv(1 << 16): pass
def ask():
    while True:
        try:
            s = socket.create_connection(("127.0.0.11", 53)); threading.Thread(target=drain, args=(s,), daemon=True).start()
            while True: s.sendall(q)
        except OSError: time.sleep(.01)
for _ in range(8): threading.Thread(target=ask).start()
""")
        times = []
        for _ in range(50):
            t = time.time()
            self.assertEqual(self.api("GET", "/_ping")[0], 200)
            times.append(time.time() - t)
        self.assertLess(sorted(times)[25], .02)
        self.assertLess(max(times), .3)

    def test_a_network_that_was_half_connected(self):
        """The engine ends while it connects a container. The next one takes the cable away, and it can be done again."""
        self.network("half")
        self.server("wire", "--network", "half")
        for turn in range(6):
            t = threading.Thread(target=lambda: self.run_docker("network", "connect", "bridge", "wire"))
            t.start()
            time.sleep(.004 + .003 * turn)
            self.end("docker")
            t.join()
            self.run_docker("network", "disconnect", "bridge", "wire")
            self.assertEqual(self.says("wire", "ls /sys/class/net | tr '\\n' ' '"), "eth0 lo ")
        self.docker("network", "connect", "bridge", "wire")

    def test_only_the_mac_opens_ports(self):
        """The line on which ports are opened belongs to the Mac, and not to a program in the workspace."""
        said = self.guest("""python3 -c '
import os, socket
for cid in (1, 3, 0xffffffff):
    s = socket.socket(socket.AF_VSOCK); s.settimeout(1)
    try: s.connect((cid, 1000)); print(s.recv(100))
    except OSError: pass
os.setuid(65534)
try: socket.socket(socket.AF_VSOCK).bind((0xffffffff, 1000)); print("anybody can take it")
except PermissionError: pass
'""")
        self.assertEqual(said.replace("b''\n", ""), "")
        self.server("still", "-p", "127.0.0.1:18120:80")
        self.assertEqual(self.ask(18120), b"this is still\n")

    def test_a_network_that_an_engine_before_has_used(self):
        """Its bridge goes with it, or nobody could have the same range again."""
        for _ in range(2):
            self.docker("network", "create", "--subnet", "10.94.0.0/24", "again")
            self.docker("run", "--rm", "--network", "again", ALPINE, "true")
            self.end("docker")
            self.docker("network", "rm", "again")
            self.assertNotIn("10.94.0", self.guest("ip -4 address"))
        # But not one that somebody else has made meanwhile, and nobody uses that for a network either.
        self.addCleanup(self.guest, "ip link del mine1 2>/dev/null || true")
        self.docker("network", "create", "-o", "com.docker.network.bridge.name=mine1", "again")
        self.guest("ip link add mine1 type bridge")
        # Always for this reason. Now and then it was another one: what was made ahead of the start was cleared away twice, and
        # the second time together with what the start had made.
        for _ in range(40):
            self.assertIn(b"not of this network", self.run_docker("run", "--rm", "--network", "again", ALPINE, "true").stderr)
        self.docker("network", "rm", "again")
        self.assertIn("mine1", self.guest("ip link show mine1"))

    def test_networks_and_volumes_after_a_power_cut(self):
        """Whoever has heard that a network or a volume is there, or gone, finds it so, however soon the power goes."""
        nets = lambda: self.docker("network", "ls", "--format", "{{.Name}}").split()
        volumes = lambda *f: self.docker("volume", "ls", "-q", *f).split()
        on = lambda: self.docker("inspect", "-f", "{{range $n, $_ := .NetworkSettings.Networks}}{{$n}} {{end}}", "member").split()
        self.addCleanup(self.run_docker, "network", "rm", "cut-a", "cut-b")
        self.addCleanup(self.run_docker, "volume", "rm", "cut-c", "cut-d")
        self.docker("network", "create", "cut-b")
        self.docker("volume", "create", "cut-d")
        self.docker("create", "--name", "member", "-v", "/own", ALPINE, "true")
        self.addCleanup(self.run_docker, "rm", "-fv", "member")
        for method, path, body, fine in (
            ("POST", "/networks/create", {"Name": "cut-a", "Labels": {"team": "a"}}, lambda: "cut-a" in nets()),
            ("POST", "/volumes/create", {"Name": "cut-c", "Labels": {"team": "c"}}, lambda: "cut-c" in volumes("--filter", "label=team=c")),
            ("POST", "/networks/cut-a/connect", {"Container": "member"}, lambda: sorted(on()) == ["bridge", "cut-a"]),
            ("POST", "/networks/cut-a/disconnect", {"Container": "member"}, lambda: on() == ["bridge"]),
            ("DELETE", "/networks/cut-b", None, lambda: "cut-b" not in nets()),
            ("DELETE", "/volumes/cut-d", None, lambda: "cut-d" not in volumes()),
        ):
            status, said = self.api(method, path, body)
            self.pull_the_plug()
            self.assertEqual(status // 100, 2, (path, said))
            self.start()
            self.assertTrue(fine(), (path, nets(), volumes(), on()))
        self.docker("start", "-a", "member")

    def test_volumes_that_cannot_go_or_come(self):
        """Something is mounted at the place of one, or the disk is full: whoever asks hears that, and nobody waits for ever."""
        self.volume("busy")
        at = "/var/lib/boxcrane/docker/volumes/busy"
        self.docker("run", "--rm", "-v", "busy:/b", ALPINE, "touch", "/b/before")
        self.guest(f"mount --bind {at} {at}")
        self.addCleanup(self.guest, f"umount {at} 2>/dev/null || true")
        self.assertIn(b"another way", self.run_docker("volume", "rm", "busy").stderr)
        self.assertIn("busy", self.docker("volume", "ls", "-q").split())
        self.assertEqual(self.docker("run", "--rm", "-v", "busy:/b", ALPINE, "ls", "/b"), "before\n")
        # A prune leaves it out as well.
        self.docker("volume", "create", "free")
        said = self.docker("volume", "prune", "-af")
        self.assertIn("free", said.split())
        self.assertNotIn("busy", said.split())
        self.assertIn("busy", self.docker("volume", "ls", "-q").split())
        self.guest(f"umount {at}")
        self.docker("volume", "rm", "busy")
        self.docker("volume", "create", "busy")
        self.assertEqual(self.docker("run", "--rm", "-v", "busy:/b", ALPINE, "ls", "/b"), "")
        # All of them are on a disk of their own.
        self.guest("mkdir -p /srv/elsewhere && mount --bind /srv/elsewhere /var/lib/boxcrane/docker/volumes")
        try:
            for name in ("away1", "away2"):
                self.docker("volume", "create", name)
                self.docker("run", "--rm", "-v", f"{name}:/a", ALPINE, "touch", "/a/file")
                self.docker("volume", "rm", name)
            self.until(lambda: self.guest("ls -A /srv/elsewhere") == "")
        finally:
            self.guest("umount /var/lib/boxcrane/docker/volumes")
        self.addCleanup(self.run_docker, "volume", "rm", "late")
        nameless = self.docker("volume", "create").strip()
        self.fill()
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            for p in pool.map(lambda _: self.run_docker("volume", "create", "late", timeout=10), range(18)):
                self.assertIn(b"disk of the workspace is full", p.stderr)
        # That is nothing to those whose own volumes can go.
        self.assertIn(nameless, self.docker("volume", "prune", "-f"))
        self.guest("rm -f /fill")
        self.docker("volume", "create", "late")
        self.pull_the_plug()
        self.start()
        self.assertIn("late", self.docker("volume", "ls", "-q").split())

    def test_ports_with_the_workspace(self):
        """Once `bx start` is done, containers that start with the workspace can be reached."""
        self.network("early")
        self.server("comes", "--restart", "always", "--network", "early", "-p", "127.0.0.1:18197:80")
        for _ in range(2):
            self.machine("stop")
            self.start()
            with socket.create_connection(("127.0.0.1", 18197), 2) as s:
                s.settimeout(2)
                self.assertEqual(s.recv(100), b"this is comes\n")
        # The VM crashes, and the process that had the port on the Mac may still be there for a moment.
        self.pull_the_plug()
        self.start()
        self.until(lambda: self.ask(18197))
        # It ends by itself and comes back, with its port.
        self.guest(f"kill -9 {self.docker('inspect', '-f', '{{.State.Pid}}', 'comes').strip()}")
        for _ in range(60):
            if self.ask(18197):
                break
            time.sleep(.1)
        self.assertEqual(self.ask(18197), b"this is comes\n")
        self.assertEqual(self.docker("inspect", "-f", "{{.RestartCount}}", "comes"), "1\n")

    def test_copies_into_volumes(self):
        """`docker cp` before the first start: the volume has what the image has there, and what was copied."""
        self.volume("seeds")
        self.guest("mkdir -p /srv/seeds && echo mine > /srv/seeds/mine")
        mine = self.home / "mine"
        mine.write_text("mine\n")
        self.docker("create", "--name", "sown", "-v", "seeds:/etc/apk", "-v", "/etc/apk/keys", ALPINE, "sh", "-c", "cat /etc/apk/mine; ls /etc/apk; ls /etc/apk/keys | wc -l")
        self.addCleanup(self.run_docker, "rm", "-fv", "sown")
        self.docker("cp", str(mine), "sown:/etc/apk/mine")
        said = self.docker("start", "-a", "sown").split()
        self.assertEqual(said[0], "mine")
        self.assertLessEqual({"arch", "keys", "mine", "repositories", "world"}, set(said))
        self.assertGreater(int(said[-1]), 1)
        self.docker("cp", "sown:/etc/apk/mine", str(self.home / "back"))
        self.assertEqual((self.home / "back").read_text(), "mine\n")
        self.docker("create", "--name", "locked", "-v", "seeds:/etc/apk:ro", ALPINE, "true")
        self.addCleanup(self.run_docker, "rm", "-f", "locked")
        self.assertNotEqual(self.run_docker("cp", str(mine), "locked:/etc/apk/other").returncode, 0)
        self.assertNotIn("other", self.docker("run", "--rm", "-v", "seeds:/s", ALPINE, "ls", "/s").split())

    def test_events_of_networks_and_volumes(self):
        since = self.guest("date +%s.%N").strip()
        self.docker("network", "create", "told")
        self.docker("volume", "create", "told")
        c = self.container("--name", "listens")
        self.docker("network", "connect", "told", "listens")
        self.docker("network", "disconnect", "told", "listens")
        self.docker("network", "rm", "told")
        self.docker("volume", "rm", "told")
        until = self.guest("date +%s.%N").strip()
        seen = lambda kind: self.docker("events", "--since", since, "--until", until, "--filter", f"type={kind}", "--format", "{{.Action}} {{.Actor.Attributes.name}} {{.Actor.Attributes.container}}").splitlines()
        self.assertEqual(seen("network"), ["create told <no value>", f"connect bridge {c}", f"connect told {c}", f"disconnect told {c}", "destroy told <no value>"])
        self.assertEqual([x.split()[0] for x in seen("volume")], ["create", "destroy"])
        since = self.guest("date +%s.%N").strip()
        self.docker("run", "--rm", "--name", "uses", "--network", "none", "-v", "told:/a:ro", ALPINE, "true")
        until = self.guest("date +%s.%N").strip()
        self.assertEqual(self.docker("events", "--since", since, "--until", until, "--filter", "type=volume", "--format", '{{.Action}} {{.Actor.ID}} {{index .Actor.Attributes "destination"}} {{index .Actor.Attributes "read/write"}}').split(), ["create", "told", "mount", "told", "/a", "false", "unmount", "told"])
        self.docker("volume", "rm", "told")

    def test_networks_volumes_and_ports_after_a_restart(self):
        self.network("lasting", "--subnet", "10.96.0.0/24")
        self.volume("treasure")
        self.docker("run", "--rm", "-v", "treasure:/t", ALPINE, "sh", "-c", "echo gold > /t/chest")
        self.container("--name", "comes", "--network", "lasting", "--network-alias", "back", "--ip", "10.96.0.40", "-v", "treasure:/t", "-v", "/own", "-p", "127.0.0.1:18130:80", command=("sh", "-c", "echo run >> /own/runs; exec nc -lk -p 80 -e cat /t/chest /own/runs"))
        first = self.ask(18130, whole=True)
        self.machine("stop")
        self.assertIsNone(self.ask(18130))
        self.start()
        self.assertIn("lasting", self.docker("network", "ls", "--format", "{{.Name}}").split())
        self.docker("start", "comes")
        time.sleep(.2)
        self.assertEqual((first, self.ask(18130, whole=True)), (b"gold\nrun\n", b"gold\nrun\nrun\n"))
        self.assertEqual(self.address("comes", "lasting"), "10.96.0.40")
        self.assertEqual(self.docker("run", "--rm", "--network", "lasting", ALPINE, "sh", "-c", "nc -w 2 back 80").splitlines()[0], "gold")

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
