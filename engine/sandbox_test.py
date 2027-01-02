"""Light sandboxes on real VMs. Run after agents.sh on Apple silicon. No access to the user's VM store."""
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import socket
import struct
import subprocess
import tempfile
import time
import unittest

import smoke
from smoke import BOX, CHOICE, read_slowly

CARDS = "ls /sys/class/net"


class Sandbox(smoke.Case):
    def setUp(self):
        # Short, so that the path of the socket fits and commands take the direct way.
        temp = tempfile.TemporaryDirectory(prefix="sbx", dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.addCleanup(smoke.end_rest)
        self.home = Path(temp.name)
        self.store = self.home / "Library/Application Support/boxcrane"
        self.env = {"HOME": temp.name, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", **CHOICE}
        self.addCleanup(lambda: self.call("sandbox", "rm", "--all", code=None))

    def call(self, *args, code=0, data=b"", timeout=180):
        p = subprocess.run([BOX, *args], input=data, env=self.env, capture_output=True, timeout=timeout)
        if code is not None:
            self.assertEqual(p.returncode, code, p.stdout[-2000:] + p.stderr)
        return (p.stdout or p.stderr).decode(errors="replace")

    def box(self, *args, **kw):
        return self.call("sandbox", *args, **kw)

    def create(self, *args):
        return json.loads(self.box("create", "--json", "--cpus", "2", "--memory", "1G", *args))

    def inside(self, name, line, **kw):
        return self.box("exec", name, "--", "sh", "-c", line, **kw)

    def running(self):
        rows = json.loads(self.call("machine", "list", "--json"))
        return [r["name"] for r in rows if r["state"] == "running"]

    def test_offline_by_default(self):
        made = self.create("--name", "quiet")
        self.assertTrue(made["offline"])
        self.assertEqual(self.inside("quiet", CARDS), "lo\n")
        self.inside("quiet", "curl -s -m 3 http://1.1.1.1", code=7)
        folder = self.store / "machines/quiet"
        self.assertEqual((folder / "sandbox.mode").read_text(), "offline")
        for file in ("identity", "identity.pub", "ssh_config", "known_hosts"):
            self.assertFalse((folder / file).exists(), file)
        self.assertEqual(self.inside("quiet", "pgrep sshd || echo none; id -u; hostname; grep ' / ' /proc/mounts | cut -d' ' -f3"), "none\n0\nquiet\next4\n")
        self.assertIn("no SSH", self.call("machine", "config", "quiet", code=125))
        self.assertEqual(self.box("run", "--offline", "--", "ls", "/sys/class/net"), "lo\n")
        self.box("create", "--offline", "--net", code=2)

    def test_network_on_request(self):
        made = self.create("--name", "online", "--net")
        self.assertFalse(made["offline"])
        self.assertEqual(self.inside("online", CARDS), "eth0\nlo\n")
        self.assertIn("default via", self.inside("online", "ip route"))
        self.assertIn("nameserver", self.inside("online", "cat /etc/resolv.conf"))
        # Questions wait only until the DNS server of macOS answers.
        self.inside("online", "for i in $(seq 80); do ip rule | grep -q dport || exit 0; sleep .1; done; exit 1")
        # A snapshot does not carry the network along.
        self.box("snapshot", "online", "kept")
        self.assertEqual(self.box("run", "--image", "kept", "--", "ls", "/sys/class/net"), "lo\n")
        self.box("rm", "online")
        self.assertEqual(self.running(), [])

    def test_full_sandbox(self):
        self.assertIn("--net", self.box("create", "--full", code=2))
        made = self.create("--name", "whole", "--full", "--net")
        self.assertFalse(made["offline"])
        self.assertTrue((self.store / "machines/whole/ssh_config").exists())
        self.assertEqual(self.inside("whole", "pgrep -o sshd >/dev/null && id -u"), "0\n")

    def test_removal_ends_at_once(self):
        self.create("--name", "busy")
        self.inside("busy", "setsid sh -c 'trap \"\" TERM; sleep 1000' >/dev/null 2>&1 &")
        waiting = subprocess.Popen([BOX, "sandbox", "exec", "busy", "--", "sleep", "1000"], env=self.env, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(.3)
        began = time.monotonic()
        self.box("rm", "busy")
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(waiting.wait(10), 255)
        waiting.stderr.close()
        self.assertEqual(list((self.store / "machines/busy").iterdir()), [])
        # The same name again, at once.
        self.create("--name", "busy")
        self.call("machine", "stop", "busy")
        self.assertIn("has ended", self.box("exec", "busy", "--", "true", code=1))
        self.call("machine", "start", "busy", code=125)

    def test_time_is_kept_outside(self):
        began = time.monotonic()
        self.create("--name", "brief", "--ttl", "4s")
        # Setting the clock of the guest back does not help.
        self.inside("brief", "date -s 2001-01-01 >/dev/null")
        self.assertEqual(self.running(), ["brief"])
        for _ in range(100):
            if not self.running():
                break
            time.sleep(.1)
        else:
            self.fail("the sandbox runs on after its time")
        self.assertGreater(time.monotonic() - began, 3.5)
        self.assertIn("time of this sandbox is up", (self.store / "machines/brief/boot.log").read_text())

    def test_closed_output(self):
        line = "head -c 3000000 /dev/zero; touch /done; exit 7"
        self.create("--name", "pipe")
        p = self.start("exec", "pipe", "--", line)
        self.assertTrue(p.stdout.read(1))
        p.stdout.close()
        self.assertEqual(p.wait(20), 7)
        self.inside("pipe", "test -e /done")
        self.box("rm", "pipe")
        p = self.start("run", "--", line)
        self.assertTrue(p.stdout.read(1))
        p.stdout.close()
        self.assertEqual(p.wait(20), 7)
        self.assertEqual(self.running(), [])
        self.assertEqual(list((self.store / "machines").glob("*/root.img")), [])

    def test_commands(self):
        # The second name makes the path of the socket too long, so boxcrane-vm carries the commands.
        for name in ("c", "c" * 41):
            self.create("--name", name, "--env", "WORD=it's")
            self.assertEqual(self.inside(name, 'echo "$WORD"; exit 7', code=7), "it's\n")
            self.assertEqual(self.box("exec", name, "--workdir", "/etc", "--env", "WORD=x", "--", "sh", "-c", 'pwd; echo $WORD'), "/etc\nx\n")
            data = os.urandom(6 << 20)
            p = subprocess.run([BOX, "sandbox", "exec", name, "--", "cat"], input=data, env=self.env, capture_output=True, timeout=60)
            self.assertEqual(p.stdout, data)
            said = json.loads(self.box("exec", name, "--json", "--", "echo out; echo err >&2; exit 3", code=3))
            self.assertEqual((said["stdout"], said["stderr"], said["exitCode"]), ("out\n", "err\n", 3))
            code, out = read_slowly([BOX, "sandbox", "exec", name, "--", "head -c 2000000 /dev/zero"], "stdout", env=self.env, stdin=subprocess.DEVNULL)
            self.assertEqual((code, len(out)), (0, 2000000))
            self.box("exec", name, "--timeout", "1s", "--", "sleep 777", code=124)
            self.assertEqual(self.inside(name, "pgrep -x sleep || echo none"), "none\n")
            # Ctrl-C ends the command.
            p = subprocess.Popen([BOX, "sandbox", "exec", name, "--", "sleep 778"], env=self.env, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
            time.sleep(.5)
            p.send_signal(signal.SIGINT)
            self.assertIn(b"cancelled", p.communicate(timeout=15)[1])
            self.assertEqual(self.inside(name, "pgrep -x sleep || echo none"), "none\n")
            self.box("rm", name)

    def start(self, *args, **kw):
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **kw}
        p = subprocess.Popen([BOX, "sandbox", *args], env=self.env, **kw)
        for clean in (p.stdout.close, p.stderr.close, p.wait, p.kill):
            self.addCleanup(clean)
        return p

    def test_input_that_breaks_off(self):
        self.create("--name", "in")
        folder = os.open("/", os.O_RDONLY)
        self.addCleanup(os.close, folder)
        with socket.socket() as lonely:
            for bad in (folder, lonely):
                p = self.start("exec", "in", "--", "touch", "/ran", stdin=bad)
                self.assertIn(b"cannot read the input", p.communicate(timeout=20)[1])
                self.assertEqual(p.returncode, 125)
        self.inside("in", "test ! -e /ran")
        with socket.create_server(("127.0.0.1", 0)) as server, socket.create_connection(server.getsockname()) as far:
            near, _ = server.accept()
            with near:
                p = self.start("exec", "in", "--", "cat >/part && mv /part /all", stdin=near)
            far.sendall(b"half")
            self.inside("in", "for i in $(seq 400); do test -s /part && exit; sleep .01; done; exit 1")
            far.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.assertIn(b"cannot read the input", p.communicate(timeout=20)[1])
        self.assertEqual(p.returncode, 125)
        self.inside("in", "sleep .2; test ! -e /all")
        near, far = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with near, far:
            for text in (b"one ", b"two", b""):
                far.send(text)
            self.assertEqual(self.start("exec", "in", "--", "cat", stdin=near).communicate(timeout=20)[0], b"one two")
        self.box("write", "in", "/whole", data=b"whole")
        self.assertEqual(self.inside("in", "cat /whole"), "whole")

    def test_named_pipe_as_input(self):
        self.create("--name", "fifo")
        fifo = self.home / "fifo"
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        p = self.start("write", "fifo", "/got", stdin=reader)
        os.close(reader)
        time.sleep(.3)
        with open(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK), "wb", buffering=0) as writer:
            writer.write(b"late")
            self.inside("fifo", "for i in $(seq 400); do test -s /got && exit; sleep .01; done; exit 1")
        p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.inside("fifo", "cat /got"), "late")

    def test_unread_output_keeps_limits(self):
        self.create("--name", "full")
        p = self.start("exec", "full", "--timeout", "1s", "--", "head -c 2000000 /dev/zero")
        self.assertEqual(p.wait(20), 124)
        p = self.start("exec", "full", "--", "cat /dev/zero")
        self.assertTrue(p.stdout.read(1))
        time.sleep(.3)
        p.send_signal(signal.SIGINT)
        self.assertNotEqual(p.wait(20), 0)
        self.assertIn(b"cancelled", p.stderr.read())

    def test_shared_output_keeps_each_limit(self):
        self.create("--name", "shared")
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        os.set_blocking(writer, False)
        for size in (4096, 1):
            try:
                while True:
                    os.write(writer, bytes(size))
            except BlockingIOError:
                pass
        os.set_blocking(writer, True)
        both = []
        for limit in ("1s", "2s"):
            p = subprocess.Popen([BOX, "sandbox", "exec", "shared", "--timeout", limit, "--", "head -c 100000 /dev/zero"],
                                 env=self.env, stdin=subprocess.DEVNULL, stdout=writer, stderr=subprocess.DEVNULL)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            both.append(p)
            time.sleep(.3)
        self.assertEqual([p.wait(15) for p in both], [124, 124])
        self.assertFalse(fcntl.fcntl(writer, fcntl.F_GETFL) & os.O_NONBLOCK)
        # The same without a descriptor for signals, as `sandbox run` waits.
        p = subprocess.Popen([BOX, "sandbox", "run", "--timeout", "1s", "--", "head -c 100000 /dev/zero"],
                             env=self.env, stdin=subprocess.DEVNULL, stdout=writer, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(p.wait(20), 124)

    def test_few_open_files(self):
        p = subprocess.run(["/bin/bash", "-c", 'ulimit -n 2048; exec "$0" sandbox create --name few', BOX], env=self.env, capture_output=True, timeout=60)
        if p.returncode == 0:
            self.inside("few", "true")
            self.box("rm", "few")
        else:
            self.assertIn(b"open files", p.stderr)
            self.assertEqual(list((self.store / "machines/few").iterdir()), [])
        self.assertEqual(self.running(), [])

    def test_shell(self):
        self.create("--name", "term")
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(BOX, [str(BOX), "sandbox", "shell", "term"], self.env)
        seen, typed = b"", False
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if select.select([fd], [], [], 1)[0]:
                try:
                    part = os.read(fd, 4096)
                except OSError:
                    break
                if not part:
                    break
                seen += part
                if not typed and b"# " in seen:
                    os.write(fd, b"tty; exit 5\n")
                    typed = True
        os.close(fd)
        self.assertIn(b"/dev/pts/", seen)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 5)

    def test_forward_and_snapshot(self):
        self.create("--name", "web")
        self.inside("web", "mkdir /srv/www && echo hello >/srv/www/index.html && (setsid python3 -m http.server 8000 -d /srv/www >/dev/null 2>&1 &)")
        self.call("wait", "web", "--port", "8000", "--timeout", "10s")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        forward = subprocess.Popen([BOX, "machine", "forward", "web", f"{port}:8000"], env=self.env, stderr=subprocess.PIPE)
        self.addCleanup(forward.kill)
        self.assertIn(b"Forwarding", forward.stderr.readline())
        self.assertEqual(subprocess.run(["curl", "-s", f"http://127.0.0.1:{port}/"], capture_output=True).stdout, b"hello\n")
        self.box("snapshot", "web", "site")
        self.box("rm", "web")
        forward.wait(10)
        forward.stderr.close()
        self.assertEqual(self.box("run", "--image", "site", "--", "cat", "/srv/www/index.html"), "hello\n")

    def test_snapshots(self):
        self.create("--name", "src")
        self.inside("src", "echo one >/srv/f; (setsid sh -c 'while :; do date >>/srv/log; done' >/dev/null 2>&1 &)")
        both = [subprocess.Popen([BOX, "sandbox", "snapshot", "src", n], env=self.env, stdout=subprocess.DEVNULL) for n in ("s1", "s2")]
        self.assertEqual([p.wait(30) for p in both], [0, 0])
        # While another copy is under way, boxcrane-vm makes this one, and freezes the disk too.
        (self.store / "machines/.copy-other").mkdir()
        self.box("snapshot", "src", "s0")
        (self.store / "machines/.copy-other").rmdir()
        for n in ("s0", "s1", "s2"):
            with open(self.store / f"machines/{n}/root.img", "rb") as f:
                f.seek(1024 + 0x60)
                self.assertFalse(f.read(1)[0] & 4, f"the journal of {n} needs recovery")
        self.inside("src", "echo two >/srv/f")
        self.box("snapshot", "src", "s3")
        self.assertEqual(list((self.store / "machines").glob(".copy-*")), [])
        with open(self.store / "machines/s3/root.img", "rb") as f:
            f.seek(1024 + 0x60)
            self.assertFalse(f.read(1)[0] & 4, "the journal of the snapshot needs recovery")
        many = [subprocess.Popen([BOX, "sandbox", "run", "--image", "s3", "--", "cat /srv/f"], env=self.env, stdout=subprocess.PIPE) for _ in range(4)]
        self.assertEqual([p.communicate(timeout=60)[0] for p in many], [b"two\n"] * 4)
        self.assertEqual(self.box("run", "--image", "s1", "--", "cat /srv/f"), "one\n")
        # A workspace that starts on the snapshot does not change what a sandbox made from it reads.
        self.create("--name", "reader", "--image", "s3")
        self.call("machine", "start", "s3")
        self.addCleanup(lambda: self.call("machine", "stop", "s3", code=None))
        self.call("machine", "exec", "s3", "--", "sudo", "sh", "-c", "echo three >/srv/f; sync")
        self.assertEqual(self.inside("reader", "cat /srv/f"), "two\n")
        self.assertIn("in use", self.box("create", "--name", "late", "--image", "s3", code=1))
        self.assertFalse((self.store / "machines/late/root.img").exists())
        self.call("machine", "stop", "s3")

    def test_given_up_start_leaves_nothing(self):
        for delay in (0.002, 0.006, 0.01, 0.014):
            p = subprocess.Popen([BOX, "sandbox", "create", "--name", "gone"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(delay)
            p.send_signal(signal.SIGINT)
            if p.wait(20) == 0:
                self.box("rm", "gone")
            time.sleep(.2)
            self.assertEqual(self.running(), [])
            self.assertFalse((self.store / "machines/gone/root.img").exists())

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs Docker Hub")
    def test_image_is_kept(self):
        image = "nginxinc/nginx-unprivileged:alpine"
        self.create("--name", "one", "--image", image)
        disks = list((self.store / "images").glob("*/root.img"))
        self.assertEqual(len(disks), 1)
        before = disks[0].stat()
        self.assertEqual(self.inside("one", f"id -u; {CARDS}; echo $NGINX_VERSION | cut -c1"), "101\nlo\n1\n")
        # Linux has no inode tables to fill with zeros.
        self.assertLess(int(self.inside("one", "sleep 1; cat /sys/block/vda/stat").split()[6]), 20000)
        self.inside("one", "echo kept >/tmp/x; echo kept >/var/cache/nginx/x")
        self.box("snapshot", "one", "two")
        # A snapshot keeps the user and the variables of the image.
        self.assertEqual(self.box("run", "--image", "two", "--", "id -u; cat /var/cache/nginx/x; echo $NGINX_VERSION | cut -c1"), "101\nkept\n1\n")
        # /tmp is the folder on the disk of the image.
        self.assertEqual(self.box("run", "--image", "two", "--", "cat /tmp/x"), "kept\n")
        work = self.home / "work"
        work.mkdir()
        (work / "f").write_text("f")
        began = time.monotonic()
        self.assertEqual(self.box("run", "--image", image, "--mount", str(work), "--", "cat f; ls /var/cache/nginx"), "f")
        self.assertLess(time.monotonic() - began, 5)
        after = disks[0].stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertIn("default via", self.box("run", "--image", image, "--net", "--", "/.boxcrane/busybox ip route"))


if __name__ == "__main__":
    smoke.main()
