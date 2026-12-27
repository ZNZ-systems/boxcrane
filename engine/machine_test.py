"""Run after agents.sh on Apple silicon. No access to the user's VM store."""
import concurrent.futures
import contextlib
import fcntl
import json
import os
from pathlib import Path
import resource
import re
import signal
import socket
import statistics
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request

from smoke import add_dead_blocks, allocated

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"
PANIC = """echo 2 >/proc/sys/vm/panic_on_oom
cd /sys/fs/cgroup; echo +memory >cgroup.subtree_control; mkdir small
echo 4M >small/memory.max; echo $$ >small/cgroup.procs; tail /dev/zero"""

# For each line with a number N it replies with N small writes. Python leaves Nagle on.
PIECES = b"""import socketserver
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            for _ in range(int(line)):
                self.wfile.write(b"x")
socketserver.ThreadingTCPServer(("127.0.0.1", 8889), Handler).serve_forever()
"""


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="agent test ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {"HOME": temp.name, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color"}
        self.addCleanup(self.shutdown)

    def machine(self, *args, data=None, code=0):
        p = subprocess.run([BOX, "machine", *args], input=data, capture_output=True,
                           env=self.env, timeout=90)
        if code is None:
            self.assertNotEqual(p.returncode, 0, p.stdout)
        else:
            self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout

    def guest(self, *args, name="dev", **kw):
        return self.machine("exec", name, "--", *args, **kw)

    def shutdown(self):
        for line in self.machine("list").decode().splitlines():
            name, state, *_ = line.split()
            if state == "running":
                self.machine("stop", name)

    def test_lifecycle(self):
        m = self.machine
        m("start", "../bad", code=125)
        m("start", "dev", "--cpus", "0", code=125)
        m("start", "dev", "--cpus", "2", "--memory", "3072")
        m("start", "dev", code=125)
        log = Path(m("config", "dev").decode().strip()).with_name("boot.log").read_text()
        self.assertIn("PIPE 262144\n", log, "libboxcrane.dylib is not in effect")
        m("rm", "dev", "--yes", code=125)
        self.assertEqual(self.guest("id", "-un"), b"agent\n")
        self.assertEqual(self.guest("uname", "-m"), b"aarch64\n")
        words = ["a' b", "", "$(id)", "a\nb"]
        self.assertEqual(self.guest("printf", "<%s>", *words), "".join(f"<{w}>" for w in words).encode())
        self.guest("sh", "-c", "exit 42", code=42)
        data = bytes(range(256)) * 1024
        self.assertEqual(self.guest("cat", data=data), data)
        self.guest("tmux", "new-session", "-d", "-s", "build", "sleep .3 && echo saved > work")
        self.guest("sh", "-c", "for i in $(seq 50); do test -s work && exit 0; sleep .1; done; exit 1")
        m("fork", "dev", "copy")
        m("fork", "dev", "copy", code=125)
        m("start", "copy", "--memory", "2048")
        self.assertEqual(self.guest("cat", "work", name="copy"), b"saved\n")
        self.guest("rm", "work", name="copy")
        for file in ("identity.pub", "known_hosts"):
            def key(name):
                return Path(m("config", name).decode().strip()).with_name(file).read_text().split()[-2 if file == "identity.pub" else -1]
            self.assertNotEqual(key("dev"), key("copy"))
        m("stop", "copy")
        m("rm", "copy", code=125)
        m("rm", "copy", "--yes")
        m("stop", "dev")
        m("start", "dev")
        self.assertEqual(self.guest("cat", "work"), b"saved\n")
        self.assertEqual(self.guest("nproc"), b"2\n")
        self.assertIn(b"dev  running  2 CPU  3072 MiB", m("list"))
        self.assertEqual(json.loads(m("list", "--json")), [
            {"name": "dev", "state": "running", "settings": {"cpus": 2, "memory": 3072, "docker": False}}])
        m("stop", "dev")
        m("rm", "dev", "--yes")
        self.assertEqual(m("list"), b"")

    def test_messages(self):
        folder = self.home / "Library/Application Support/boxcrane/machines/dev"
        folder.mkdir(parents=True, mode=0o700)
        (folder / "root.img").write_bytes(b"not started here")

        def says(code, message, *args):
            for name, env in (("bx", {**self.env, "BOXCRANE_BX": "1"}), ("boxcrane machine", self.env)):
                p = subprocess.run([BOX, "machine", *args], capture_output=True, env=env, timeout=10)
                self.assertEqual((p.returncode, p.stderr.decode()), (code, message.replace("BX", name) + "\n"))

        says(125, "engine: dev is stopped. Run BX start dev", "exec", "dev", "--", "true")
        says(125, "engine: use BX rm dev --yes to delete dev and its disk", "rm", "dev")
        says(125, "engine: no machine named nope", "stop", "nope")
        says(125, 'engine: "Dev" is not a machine name. Use 1–48 lowercase letters, numbers or hyphens', "stop", "Dev")
        says(125, "engine: use BX fork FROM TO, with a new lowercase name for TO", "fork", "dev", "Copy")
        says(2, 'boxcrane: unknown command "strat"\nDid you mean: BX start', "strat", "dev")
        says(2, "boxcrane: usage: BX stop NAME", "stop")
        says(2, 'boxcrane: unknown ws command "bogus"\nSee: BX ws --help', "ws", "bogus")

    def test_network_address(self):
        m = self.machine
        small = ("--cpus", "1", "--memory", "512")

        def address(name):
            show = "cat /sys/class/net/eth0/address; ip -4 -o addr show eth0 | awk '{print $4}'"
            return self.guest("sh", "-c", show, name=name).decode().split()

        # Every new MAC takes one of macOS's 253 addresses for an hour.
        m("start", "dev", *small)
        first = address("dev")
        self.assertEqual(len(first), 2, "no network address, see /var/db/dhcpd_leases")
        self.assertEqual(int(first[0][:2], 16) & 3, 2, "want a locally administered unicast MAC")
        m("fork", "dev", "copy")
        m("start", "copy", *small)
        for mine, other in zip(first, address("copy")):
            self.assertNotEqual(mine, other)

        # Requests of this size cannot leave, as if macOS did not answer. The
        # script is on the disk, so this also covers disks with an old one.
        self.guest("sudo", "sed", "-i", r"s#^exec#ip link set eth0 mtu 100\nexec#", "/opt/boxcrane/network")
        m("stop", "dev")
        m("stop", "copy")
        p = subprocess.run([BOX, "machine", "start", "dev"], capture_output=True, env=self.env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, b"dev is ready.\n")
        self.assertEqual(p.stderr.count(b"\n"), 1, p.stderr)
        self.assertIn(b"no network address", p.stderr)
        self.assertEqual(address("dev"), first[:1])
        self.guest("sudo", "ip", "link", "set", "eth0", "mtu", "1500")
        for _ in range(150):
            if len(address("dev")) == 2:
                break
            time.sleep(.1)
        self.assertEqual(address("dev"), first)

    def test_agent_roundtrip(self):
        m = self.machine
        m("start", "dev", "--memory", "3072")
        repo = self.home / "repo's work"
        repo.mkdir()

        def git(*args, data=None):
            return subprocess.run(["git", *args], cwd=repo, env=self.env, check=True,
                                  input=data, capture_output=True).stdout

        git("init", "-q")
        (repo / "main.py").write_text("print(1)\n")
        git("add", "main.py")
        git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "init")
        (repo / ".env").write_text("ignored")
        m("import", "dev", repo)
        m("import", "dev", repo, code=1)
        self.guest("test", "!", "-e", "project/.env")
        self.guest("bash", "-ec", "cd project && codex sandbox -- touch denied", code=1)
        edit = """cd project
codex sandbox -c 'sandbox_mode="workspace-write"' -- bash -ec '
    echo "print(42)" >main.py
    python3 main.py
    head -c 512 /dev/zero >bin
'
"""
        self.assertEqual(self.guest("bash", "-ec", edit), b"42\n")
        self.assertEqual(m("run", "dev", "--", "python3", "main.py"), b"42\n")
        patch = m("diff", "dev")
        git("apply", "--check", "-", data=patch)
        git("apply", "-", data=patch)
        self.assertEqual((repo / "main.py").read_bytes(), b"print(42)\n")
        self.assertEqual((repo / "bin").read_bytes(), bytes(512))
        self.guest("git", "-C", "project", "diff", "--cached", "--exit-code")

    @contextlib.contextmanager
    def forward(self, guest_port):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with subprocess.Popen([BOX, "machine", "forward", "dev", f"{port}:{guest_port}"], env=self.env,
                              stderr=subprocess.PIPE) as p:
            silent = threading.Timer(10, p.kill)
            silent.start()
            try:
                self.assertEqual(p.stderr.readline().decode(),
                                 f"Forwarding 127.0.0.1:{port} to port {guest_port} in dev. Press Ctrl-C to stop.\n")
                silent.cancel()
                socket.create_connection(("127.0.0.1", port), timeout=5).close()  # it is really open
                yield port
            finally:
                silent.cancel()
                p.terminate()
                p.wait(timeout=5)

    def test_forward(self):
        self.machine("start", "dev", "--memory", "2048")
        self.machine("forward", "dev", "8000:65536", code=125)
        # A port in use is no success, so there must be no such line.
        with socket.create_server(("127.0.0.1", 0)) as taken:
            p = subprocess.run([BOX, "machine", "forward", "dev", f"{taken.getsockname()[1]}:8888"],
                               env=self.env, capture_output=True, timeout=10)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn(b"Forwarding", p.stderr)
        self.guest("tmux", "new", "-d", "echo hello > index.html && python3 -m http.server 8888 --bind 127.0.0.1")
        with self.forward(8888) as port:
            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as res:
                        self.assertEqual(res.read(), b"hello\n")
                        break
                except OSError:
                    time.sleep(.1)
            else:
                self.fail("no answer from Linux")
        with self.assertRaises(OSError):
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass

        # Replies in small writes cross two guest sockets, server to sshd and sshd to the
        # relay. Neither may wait 40 ms or more for a delayed ACK.
        self.guest("sh", "-c", "cat > pieces.py", data=PIECES)
        self.guest("tmux", "new", "-d", "python3 pieces.py")
        with self.forward(8889) as port:
            for _ in range(50):
                try:
                    s = socket.create_connection(("127.0.0.1", port), timeout=5)
                    s.sendall(b"1\n")
                    if s.recv(1) == b"x":
                        break
                    s.close()
                except OSError:
                    pass
                time.sleep(.1)
            else:
                self.fail("no answer from Linux")
            took = {1: [], 3: []}
            with s:
                for i in range(40):
                    pieces = 3 if i % 2 else 1
                    t0 = time.monotonic()
                    s.sendall(b"%d\n" % pieces)
                    got = b""
                    while len(got) < pieces:
                        got += s.recv(8) or self.fail("connection closed")
                    took[pieces].append(time.monotonic() - t0)
        one, three = (statistics.median(took[n]) * 1000 for n in (1, 3))
        self.assertLess(three, one + 20, f"one write {one:.1f} ms, three writes {three:.1f} ms")

    def test_stop_ends_everything(self):
        """Whoever owns it. Whatever goes on writing keeps the disk busy, and the stop would be unclean."""
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "512")
        self.guest("sudo", "bash", "-c", """cd /root
            setsid bash -c 'trap "" TERM HUP; while :; do echo x >>stubborn; sleep .05; done' >out 2>&1 </dev/null &
            setsid bash -c 'exec 5>>polite; trap "echo bye >&5; exit" TERM; while :; do sleep .05; done' >out2 2>&1 </dev/null &
            install -o nobody -m 600 /dev/null other; sudo -u nobody setsid sleep 700 >>other 2>&1 </dev/null &
            setsid sleep 701 >>paused 2>&1 </dev/null & sleep .3; kill -STOP $(pgrep -xf 'sleep 701')""")
        # Its main thread has ended (Linux calls it a zombie), and one that is never the same process for long.
        half_dead = """import ctypes, threading, time
f = open("half_dead", "a")
def work():
    while True: f.write("x"); f.flush(); time.sleep(.01)
threading.Thread(target=work).start(); time.sleep(.1); ctypes.CDLL(None).syscall(93, 0)"""
        restless = """import os, time
f = open("restless", "a")
while True:
    if os.fork(): os._exit(0)
    os.setsid(); f.write("x"); f.flush(); time.sleep(.002)"""
        for sudo, script in ((), half_dead), (("sudo",), half_dead), ((), restless):
            self.guest(*sudo, "sh", "-c", 'mkdir -p "$0"; cd "$0"; nohup python3 -c "$1" >/dev/null 2>&1 </dev/null &', "/var/tmp/" + "".join(sudo), script)
        self.guest("sudo", "sh", "-c", "umask 077; dd if=/dev/zero of=/swap bs=1M count=16 status=none && mkswap /swap >/dev/null && swapon /swap && sleep .3")
        port = int(re.search(r"Port (\d+)", Path(m("config", "dev").decode().strip()).read_text())[1])
        with contextlib.ExitStack() as silent:
            for _ in range(40):
                silent.enter_context(socket.create_connection(("127.0.0.1", port), timeout=5))
            self.guest("sh", "-c", "for i in $(seq 100); do test $(pgrep -fc 'sshd.*accepted') -ge 40 && exit; sleep .05; done; exit 1")
            began = time.monotonic()
            m("stop", "dev")  # fails if it is unclean
            self.assertLess(time.monotonic() - began, 3)
        m("start", "dev")
        self.assertEqual(self.guest("sudo", "cat", "/root/polite"), b"bye\n")

    def test_guest_cannot_use_forwarder(self):
        """The forwarder in Linux runs as root and serves only the Mac. With Boxcrane's kernel no
        program of the VM can reach it anyway. A kernel with CONFIG_VSOCKETS_LOOPBACK tests the check."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        call = """import socket
for cid in (1, 2, 3, 0xffffffff):  # loopback, the Mac, this VM, any
    for port in (1024, 1025, 1026):
        s = socket.socket(socket.AF_VSOCK)
        s.settimeout(3)
        try:
            s.connect((cid, port))
            s.sendall(b"\\1")  # asks for a stream to the SSH server
            print(cid, port, s.recv(99) or "hung up")
        except OSError as e:
            print(cid, port, e.strerror)"""
        for user in ("agent", "nobody", "root"):
            lines = self.guest("sudo", "-u", user, "python3", "-c", call).decode().splitlines()
            self.assertEqual(len(lines), 12, lines)
            for line in lines:
                self.assertRegex(line, "hung up|refused|reset|Broken pipe|No such device|unreachable", lines)
        self.assertEqual(self.guest("echo", "hi"), b"hi\n")

    def test_ready_means_ready(self):
        # A start does many things at the same time. It may only return once all are done.
        m = self.machine
        m("start", "dev", "--cpus", "5", "--memory", "2048")
        self.assertEqual(self.guest("nproc"), b"5\n")
        folder = Path(m("config", "dev").decode().strip()).parent
        host_key = (folder / "known_hosts").read_text()

        # From the next start on, sshd takes a second and the network two.
        self.guest("sudo", "bash", "-es", data=b"""
            mv /usr/sbin/sshd /usr/sbin/sshd.real
            printf '#!/bin/sh\nsleep 1\nexec /usr/sbin/sshd.real "$@"\n' >/usr/sbin/sshd
            printf '#!/bin/sh\n/opt/boxcrane/busybox ip link set lo up\nsleep 2\ntest ! -e /run/boxcrane/sshd.pid || touch /run/joined\n' >/opt/boxcrane/network
            chmod 755 /usr/sbin/sshd /opt/boxcrane/network
        """)
        m("stop", "dev")
        m("start", "dev", "--docker")
        # The start waited for the network, and sshd did not.
        self.guest("test", "-e", "/run/joined")
        # dockerd counts the CPUs only once, when it starts.
        self.assertEqual(self.guest("docker", "info", "--format", "{{.NCPU}}"), b"5\n")

        # Each boot has its own host key, and only root in Linux can read it.
        self.assertNotEqual((folder / "known_hosts").read_text(), host_key)
        self.guest("sh", "-c", "cat /proc/*/cmdline /proc/*/environ /run/boxcrane/* 2>/dev/null | grep -aq 'OPENSSH PRIVAT[E]'", code=1)
        for file in folder.iterdir():
            if file.is_file() and file.name not in ("identity", "root.img"):
                self.assertNotIn(b"PRIVATE", file.read_bytes(), file)
        m("stop", "dev")

        # The same settings are not written again.
        settings = (folder / "settings.json").stat()
        m("start", "dev")
        self.assertEqual((folder / "settings.json").stat().st_ino, settings.st_ino)

        # A start that reports an error leaves no VM behind.
        self.guest("sudo", "sed", "-i", "s#^\\(agent:.*:\\).*#\\1/bin/missing#", "/etc/passwd")
        self.shutdown()
        m("start", "dev", code=125)
        self.assertIn(b"dev  stopped", m("list"))

    def test_forward_command(self):
        """The process of the VM passes the data on. The command only keeps the port open."""
        self.machine("start", "dev", "--memory", "2048")
        self.guest("sh", "-c", "cat > echo.py", data=b"""import socket, socketserver, threading
class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        while data := self.request.recv(65536):
            self.request.sendall(data)
class Six(socketserver.ThreadingTCPServer):
    address_family = socket.AF_INET6
threading.Thread(target=Six(("::1", 7006), Handler).serve_forever).start()
socketserver.ThreadingTCPServer(("127.0.0.1", 7004), Handler).serve_forever()
""")
        self.guest("tmux", "new", "-d", "python3 echo.py")
        self.guest("sh", "-c", "until grep -q ':1B5C ' /proc/net/tcp; do sleep .05; done")
        ports, commands = [], []

        def forward(guest_port=7004):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                ports.append(sock.getsockname()[1])
            p = subprocess.Popen([BOX, "machine", "forward", "dev", f"{ports[-1]}:{guest_port}"], env=self.env,
                                 stderr=subprocess.PIPE)
            self.addCleanup(p.stderr.close)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            commands.append(p)
            for _ in range(100):
                with contextlib.suppress(OSError):
                    s = socket.create_connection(("127.0.0.1", ports[-1]), timeout=5)
                    self.addCleanup(s.close)
                    echo(s)
                    return p, s
                time.sleep(.05)
            self.fail("no answer from Linux")

        def echo(s):
            s.sendall(b"hello")
            self.assertEqual(s.recv(5, socket.MSG_WAITALL), b"hello")

        def uses_ssh(p):
            return subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(p.pid)], capture_output=True,
                                  text=True, check=True).stdout.strip().endswith("ssh")

        p, s = forward(7006)  # SSH reaches only servers on 127.0.0.1.
        self.assertFalse(uses_ssh(p))
        self.machine("forward", "dev", f"{ports[-1]}:7004", code=125)
        p.send_signal(signal.SIGSTOP)
        echo(s)
        self.assertEqual(self.guest("echo", "hi"), b"hi\n")
        p.kill()
        p.wait(timeout=5)
        self.assertEqual(s.recv(1), b"")
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", ports[-1]), timeout=1)

        # A VM has 16 places. More forwards, and VMs of older versions, use SSH.
        streams = [forward()[1] for _ in range(17)]
        self.assertEqual([uses_ssh(p) for p in commands[1:]], [False] * 16 + [True])
        for s in streams:
            echo(s)

        # Whoever started them, they can be found and ended, also over SSH or while paused.
        self.machine("forward", "dev", f"{ports[1]}:7006", code=None)  # By SSH, all places are taken.
        lines = [f"127.0.0.1:{port} -> 7004" for port in ports[1:17]] + [f"127.0.0.1:{ports[17]} -> 7004  over SSH"]
        listed = self.machine("forward", "dev", "--list").decode().splitlines()
        self.assertEqual(sorted(listed), sorted(lines))
        commands[1].send_signal(signal.SIGSTOP)
        for i in (1, 2, 17):
            self.machine("forward", "dev", "--stop", str(ports[i]))
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", ports[i]))
            commands[i].wait(timeout=5)
            self.machine("forward", "dev", "--stop", str(ports[i]), code=125)
        self.assertEqual(len(self.machine("forward", "dev", "--list").splitlines()), 14)
        for p in commands[1:]:
            p.kill()
            p.wait(timeout=5)
        self.assertEqual(self.machine("forward", "dev", "--list"), b"")
        door = Path(self.machine("config", "dev").decode().strip()).with_name("forward.sock")
        door.rename(door.with_name("away"))
        self.assertTrue(uses_ssh(forward()[0]))
        door.with_name("away").rename(door)
        p, s = forward()
        self.assertFalse(uses_ssh(p))
        self.machine("stop", "dev")
        self.assertEqual(p.wait(timeout=5), 125)
        self.assertIn(b"dev has stopped", p.stderr.read())

    def test_forward_to_hung_server(self):
        """A server that takes no calls must not hold up other forwards. Its clients end with its forward."""
        self.machine("start", "dev", "--memory", "2048")
        self.guest("sh", "-c", "cat > hung.py", data=b"""import socket, socketserver, threading
class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(self.request.recv(5))
hung = socket.create_server(("127.0.0.1", 7100), backlog=0)
calls = [socket.socket() for _ in range(4)]
for c in calls:  # The queue is full after one or two. Linux drops the others without a word.
    c.setblocking(False)
    c.connect_ex(("127.0.0.1", 7100))
socketserver.ThreadingTCPServer(("127.0.0.1", 7004), Handler).serve_forever()
""")
        self.guest("tmux", "new", "-d", "python3 hung.py")
        self.guest("sh", "-c", "until grep -q ':1B5C ' /proc/net/tcp; do sleep .05; done")

        def works(port):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"hello")
                self.assertEqual(s.recv(5, socket.MSG_WAITALL), b"hello")

        with self.forward(7004) as good:
            with self.forward(7100) as hung:
                clients = [socket.create_connection(("127.0.0.1", hung), timeout=5) for _ in range(110)]
                time.sleep(.5)
                works(good)
            for s in clients:
                with s, contextlib.suppress(ConnectionResetError):
                    self.assertEqual(s.recv(1), b"")
            works(good)

    def test_forward_guest_panic(self):
        """The process of a crashed VM stays for two seconds, see linger(). Its forwards must not."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("tmux", "new", "-d", "python3 -m http.server 8888 --bind 127.0.0.1")
        self.guest("sh", "-c", "until grep -q ':22B8 ' /proc/net/tcp; do sleep .05; done")
        host = int(subprocess.check_output(["pgrep", "-f", f"^{BOX}-vm --serve start dev"]).split()[0])
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with subprocess.Popen([BOX, "machine", "forward", "dev", f"{port}:8888"], env=self.env, stderr=subprocess.PIPE) as p:
            self.addCleanup(p.kill)
            self.assertIn(b"Forwarding", p.stderr.readline())
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                self.guest("sudo", "sh", "-c", PANIC, code=255)
                self.assertEqual(p.wait(timeout=1), 125)
                self.assertIn(b"dev has stopped", p.stderr.read())
                s.settimeout(1)
                with contextlib.suppress(ConnectionResetError):
                    self.assertEqual(s.recv(1), b"")
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
            os.kill(host, 0)  # That was during the two seconds.

    def test_waits_for_others_to_let_go(self):
        m = self.machine
        folder = self.home / "Library/Application Support/boxcrane/machines/dev"
        folder.mkdir(parents=True, mode=0o700)
        subprocess.run(["/bin/cp", "-c", BOX.with_name("ubuntu.img"), folder / "root.img"], check=True)

        def held(path, how, seconds, *args, **kw):
            """Runs a command while this process keeps a lock for a while."""
            fd = os.open(path, os.O_RDONLY)
            fcntl.flock(fd, how | fcntl.LOCK_NB)
            timer = threading.Timer(seconds, os.close, [fd])
            timer.start()
            started = time.monotonic()
            try:
                m(*args, **kw)
                return time.monotonic() - started
            finally:
                timer.join()

        def forks(names):
            with concurrent.futures.ThreadPoolExecutor(10) as pool:
                list(pool.map(lambda name: m("fork", "dev", name), names))

        # Several copies of a stopped disk may be made at once, but never while
        # someone owns it. Removing it waits for the copies.
        forks([f"stopped-{i}" for i in range(10)])
        self.assertLess(held(folder, fcntl.LOCK_EX, 2, "start", "dev", code=125), 1)
        copy = folder.with_name("stopped-0")
        self.assertGreater(held(copy, fcntl.LOCK_SH, .5, "rm", "stopped-0", "--yes"), .4)
        self.assertFalse((copy / "root.img").exists())

        # Apple's VM process keeps the disk locked for a moment after a stop.
        self.assertGreater(held(folder / "root.img", fcntl.LOCK_EX, .5, "start", "dev",
                                "--cpus", "1", "--memory", "512"), .4)
        self.assertEqual(self.guest("echo", "up"), b"up\n")

        # A machine that is shutting down has no SSH server, but is not stopped yet.
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            stop = pool.submit(m, "stop", "dev")
            for i in range(5):
                forks([f"stopping-{i}-{j}" for j in range(3)])
            stop.result()

    def test_import_rules_and_failures(self):
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "2048")

        def git(repo, *args):
            return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                                   "-c", "protocol.file.allow=always", *args], cwd=repo, env=self.env,
                                  check=True, capture_output=True).stdout

        def new(name, files):
            repo = self.home / name
            for path, data in files.items():
                file = repo / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "init")
            return repo

        def nothing():
            self.assertEqual(self.guest("sh", "-c", "ls -A | grep -E '^(project|[.]import)' || true"), b"")

        # Without archive rules Linux holds the same tree as the Mac.
        plain = new("plain", {"a b/ü.txt": b"text\n", "run.sh": b"#!/bin/sh\n", "zero": bytes(20480),
                              "noise": os.urandom(300_000), "kept.log": b"tracked\n", ".gitignore": b"*.log\n"})
        (plain / "run.sh").chmod(0o755)
        (plain / "link").symlink_to("run.sh")
        git(plain, "add", "-Af")
        git(plain, "commit", "-qm", "modes")
        m("import", "dev", plain)
        self.assertEqual(self.guest("git", "-C", "project", "rev-parse", "HEAD^{tree}", "boxcrane-base^{tree}"),
                         git(plain, "rev-parse", "HEAD^{tree}") * 2)
        self.assertEqual(self.guest("git", "-C", "project", "status", "--porcelain"), b"")
        self.guest("git", "-C", "project", "fsck", "--strict")
        self.assertEqual(m("diff", "dev"), b"")
        self.guest("rm", "-rf", "project")

        # Archive rules decide what leaves the Mac, wherever they are written.
        rules = new("rules", {".gitattributes": b"tree.env export-ignore\nversion export-subst\n",
                              "version": b"$Format:%H$\n", "a.txt": b"a\n",
                              "tree.env": b"SECRET", "info.env": b"SECRET", "global.env": b"SECRET"})
        git(rules, "submodule", "add", "-q", str(plain), "sub")
        git(rules, "commit", "-qm", "submodule")
        (rules / ".git/info/attributes").write_text("info.env export-ignore\n")
        settings = self.home / ".config/git"
        settings.mkdir(parents=True)
        (settings / "attributes").write_text("global.env export-ignore\n")
        m("import", "dev", rules)
        self.assertEqual(self.guest("git", "-C", "project", "ls-files").split(),
                         [b".gitattributes", b".gitmodules", b"a.txt", b"version"])
        self.assertEqual(self.guest("cat", "project/version"), git(rules, "rev-parse", "HEAD"))
        self.guest("sh", "-c", "! grep -r SECRET project")
        self.guest("rm", "-rf", "project")

        # Nothing appears if the archive stops, even exactly between two files.
        m("import", "dev", self.home, code=None)
        nothing()
        torn = new("torn", {"a": os.urandom(8704), "b": b"lost\n"})
        lost = git(torn, "rev-parse", "HEAD:b").decode().strip()
        (torn / ".git/objects" / lost[:2] / lost[2:]).unlink()
        part = subprocess.run(["git", "archive", "HEAD"], cwd=torn, env=self.env, capture_output=True)
        self.assertTrue(part.returncode and len(part.stdout) == 10240, part)
        m("import", "dev", torn, code=None)
        nothing()

        # The same for a full disk and a lost connection.
        big = new("big", {f"{i}.bin": os.urandom(1 << 20) for i in range(64)})
        self.guest("sh", "-c", "fallocate -l $(($(df --output=avail -B1 . | tail -1) - 100000000)) fill")
        m("import", "dev", big, code=None)
        nothing()
        self.guest("rm", "fill")
        with subprocess.Popen([BOX, "machine", "import", "dev", big], env=self.env, start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as p:
            self.guest("sh", "-c", "until ls .import.*/*.bin; do sleep .001; done")
            os.killpg(p.pid, signal.SIGKILL)
        self.guest("sh", "-c", "while ls -d .import.*; do sleep .01; done")
        nothing()
        m("import", "dev", big)
        self.assertEqual(m("diff", "dev"), b"")

        # If Linux crashes, the import says so.
        self.guest("rm", "-rf", "project")
        self.guest("sudo", "tee", "/usr/local/bin/tar", data=f"#!/bin/sh\nexec sudo sh -c '{PANIC}'\n".encode())
        self.guest("sudo", "sh", "-c", "chmod 755 /usr/local/bin/tar; sync")
        p = subprocess.run([BOX, "machine", "import", "dev", big], env=self.env, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, 255, p.stderr)
        self.assertIn(b"Linux crashed: Out of memory", p.stderr)
        for _ in range(50):
            if b"stopped" in m("list"):
                break
            time.sleep(.02)
        m("start", "dev")
        self.guest("sudo", "rm", "/usr/local/bin/tar")
        self.guest("test", "!", "-e", "project")
        m("import", "dev", big)

    def test_large_repo_import_and_diff(self):
        m = self.machine
        m("start", "dev", "--memory", "3072")
        repo = self.home / "huge"
        repo.mkdir()

        def git(*args, data=None):
            return subprocess.run(["git", *args], cwd=repo, env=self.env, check=True,
                                  input=data, capture_output=True).stdout

        line = "def compute_value(idx, scale): return (idx * 31 + scale * 17) ^ 0x5a5a5a\n"
        body = line * 140
        for i in range(5000):
            sub = repo / f"pkg_{i // 100:02d}"
            sub.mkdir(exist_ok=True)
            (sub / f"mod_{i:04d}.py").write_text(f"# module {i}\n" + body)
        (repo / ".gitignore").write_text("*.ignored\n")
        git("init", "-q", "-b", "main")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "init 5k")

        m("import", "dev", repo)
        self.assertEqual(m("diff", "dev"), b"")

        # Test committed edit, staged edit (real .git/index must stay untouched),
        # unstaged edit, untracked file, ignored file, binary file, deletion, rename.
        mutate = """
        set -eu
        cd project
        echo '# committed' >> pkg_00/mod_0002.py
        git add pkg_00/mod_0002.py
        git commit -qm 'agent commit'
        echo '# staged' >> pkg_00/mod_0003.py
        git add pkg_00/mod_0003.py
        echo '# unstaged' >> pkg_00/mod_0000.py
        head -c 512 /dev/zero > new.bin
        echo 'untracked' > untracked.txt
        echo 'secret' > skip.ignored
        rm pkg_00/mod_0001.py
        mv pkg_00/mod_0004.py pkg_00/mod_0004_renamed.py
        """
        self.guest("bash", "-ec", mutate)
        staged_before = self.guest("git", "-C", "project", "diff", "--cached", "--name-status")
        patch = m("diff", "dev")
        staged_after = self.guest("git", "-C", "project", "diff", "--cached", "--name-status")
        self.assertEqual(staged_before, staged_after)
        self.assertNotIn(b"skip.ignored", patch)
        git("apply", "--check", "-", data=patch)
        git("apply", "-", data=patch)
        self.assertIn("# unstaged\n", (repo / "pkg_00/mod_0000.py").read_text())
        self.assertIn("# committed\n", (repo / "pkg_00/mod_0002.py").read_text())
        self.assertIn("# staged\n", (repo / "pkg_00/mod_0003.py").read_text())
        self.assertFalse((repo / "pkg_00/mod_0001.py").exists())
        self.assertTrue((repo / "pkg_00/mod_0004_renamed.py").exists())
        self.assertEqual((repo / "new.bin").read_bytes(), bytes(512))
        self.assertEqual((repo / "untracked.txt").read_text(), "untracked\n")
        self.assertFalse((repo / "skip.ignored").exists())

        # Missing .git/index fallback must still produce the exact same patch.
        self.guest("rm", "-f", "project/.git/index")
        self.assertEqual(m("diff", "dev"), patch)

    def test_crash_recovery_controlmaster(self):
        m = self.machine
        m("start", "dev", "--memory", "2048")
        self.assertEqual(self.guest("echo", "warm"), b"warm\n")
        machine_dir = Path(m("config", "dev").decode().strip()).parent
        pids = [
            int(pid)
            for pid in subprocess.check_output(
                ["/usr/sbin/lsof", "-t", "--", str(machine_dir)], text=True
            ).split()
            if int(pid) != os.getpid()
        ]
        self.assertTrue(pids, "expected running boxcrane-vm holding machine directory lock")
        for pid in pids:
            os.kill(pid, signal.SIGKILL)
        for _ in range(50):
            if b"stopped" in m("list"):
                break
            time.sleep(0.05)
        self.guest("true", code=125)
        m("start", "dev")
        self.assertEqual(self.guest("echo", "recovered"), b"recovered\n")

    def test_guest_panic(self):
        # macOS restarts a guest that panicked and tells nobody. Everyone must notice.
        m = self.machine
        m("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("sh", "-c", "echo saved > work; sync")
        waiting = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sleep", "60"], env=self.env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(waiting.kill)
        # Output on the console, even our own announcement, is not a crash.
        self.guest("sudo", "sh", "-c", "echo 'boxcrane: boot' >/dev/hvc0; head -c 300000 /dev/zero | tr '\\0' R >/dev/hvc0")
        time.sleep(.3)
        self.assertIsNone(waiting.poll())
        t0 = time.monotonic()
        self.guest("sudo", "sh", "-c", PANIC, code=255)
        self.assertEqual(waiting.wait(timeout=5), 255)
        self.assertLess(time.monotonic() - t0, 5)
        for _ in range(50):
            if b"stopped" in m("list"):
                break
            time.sleep(.02)
        self.assertIn(b"dev  stopped", m("list"))
        for action in (["stop", "dev"], ["exec", "dev", "--", "true"]):
            p = subprocess.run([BOX, "machine", *action], env=self.env, capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 125)
            self.assertIn(b"dev is stopped. Linux crashed: Out of memory", p.stderr)
        log = (self.home / "Library/Application Support/boxcrane/machines/dev/boot.log").read_text()
        self.assertIn("Kernel panic - not syncing: Out of memory", log)
        m("start", "dev")
        self.assertEqual(self.guest("cat", "work"), b"saved\n")
        m("stop", "dev")

    def test_failed_start_reports_first(self):
        # The VM of a failed start stays for two seconds, or macOS would never remove
        # its network interface. Nobody has to wait for that.
        folder = self.home / "Library/Application Support/boxcrane/machines/broken"
        folder.mkdir(parents=True, mode=0o700)
        disk = folder / "root.img"
        disk.write_bytes(bytes(1 << 20))

        def in_use():
            fd = os.open(disk, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True
            finally:
                os.close(fd)

        # Linux cannot mount the disk. Then the start itself gives up, on a VM that
        # is a few milliseconds old.
        for prepare in (lambda: None, lambda: ((folder / "known_hosts").unlink(), (folder / "known_hosts").mkdir())):
            prepare()
            t0 = time.monotonic()
            self.machine("start", "broken", "--cpus", "1", "--memory", "512", code=125)
            self.assertLess(time.monotonic() - t0, 1.5)
            self.assertIn(b"broken  stopped", self.machine("list"))
            for _ in range(50):
                if in_use():
                    break
                time.sleep(.02)
            time.sleep(.5)
            self.assertTrue(in_use(), "the VM ended at once")
            time.sleep(2)
            self.assertFalse(in_use(), "the VM never ended")

    @unittest.skipUnless(os.environ.get("TEST_NET"), "can use up the network interfaces of macOS")
    def test_no_interface_left_behind(self):
        # macOS keeps the interface of a VM that ends while it is still being made.
        # After about 250 of them no VM on this Mac gets a network.
        def orphans():
            text = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True)
            return {b.split(":")[0] for b in re.split(r"\n(?=\S)", text) if b.startswith("vmenet") and "status: inactive" in b}

        m = self.machine
        before = orphans()
        folder = self.home / "Library/Application Support/boxcrane/machines/broken"
        folder.mkdir(parents=True, mode=0o700)
        (folder / "root.img").write_bytes(bytes(1 << 20))
        for _ in range(3):
            m("start", "broken", "--cpus", "1", "--memory", "512", code=125)
        m("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("sudo", "sh", "-c", PANIC, code=255)
        for _ in range(100):
            if b"dev  stopped" in m("list"):
                break
            time.sleep(.02)
        # The host stays for two seconds. Another VM that is just ending goes away.
        time.sleep(3)
        after = orphans()
        time.sleep(1)
        self.assertEqual(after & orphans() - before, set())

    def test_memory_returns(self):
        m = self.machine

        def guest(*args, **kw):
            return self.guest(*args, name="returns", **kw)

        m("start", "returns", "--cpus", "2", "--memory", "2048")
        disk = Path(m("config", "returns").decode().strip()).with_name("root.img")
        pids = subprocess.check_output(["/usr/sbin/lsof", "-t", "--", str(disk)], text=True).split()

        def held():
            """MB that macOS would have to compress or swap to get back from the VM."""
            most = 0
            for pid in pids:
                out = subprocess.run(["vmmap", "-summary", pid], capture_output=True, text=True).stdout
                for line in out.splitlines():
                    if line.startswith("TOTAL  "):
                        dirty, swapped = (float(x[:-1]) * {"K": 1 / 1024, "M": 1, "G": 1024}[x[-1]] for x in line.split()[3:5])
                        most = max(most, dirty + swapped)
                        break
            return most

        fill = "b = b'x' * (1200 << 20); assert b.count(b'x') == len(b)"
        guest("python3", "-c", fill)
        self.assertGreater(held(), 1000)
        for _ in range(30):
            time.sleep(0.5)
            if held() < 500:
                break
        else:
            self.fail(f"{held():.0f} MB still held 15 s after the process ended")
        # All of it is there again at once, also while blocks are being reported.
        for _ in range(8):
            guest("python3", "-c", "b = b'x' * (1700 << 20); assert b.count(b'x') == len(b)")
            time.sleep(0.3)
        self.assertEqual(guest("awk", "/^oom_kill/{print $2}", "/proc/vmstat"), b"0\n")

        # An idle workspace gives up old page cache. A minute lasts 0.1 s here.
        script = (BOX.parent / "ubuntu-start").read_text()
        trim = script[script.index("trim_cache() {"):script.index("trim_cache </dev/null")]
        # The disk work is not part of the 3 s: sync alone can take over a second on a busy Mac.
        guest("sudo", "sh", "-c", "head -c 900M /dev/zero > /var/tmp/big; sync; cat /var/tmp/big > /dev/null")
        guest("sudo", "timeout", "3", "bash", "-c", "sleep() { command sleep .1; }\n" + trim + "trim_cache", code=124)
        cache = guest("awk", "/^(Active|Inactive).file/{s+=$2} END{print int(s/1024)}", "/proc/meminfo")
        self.assertLess(int(cache), 400)

    def test_constrained_machine(self):
        m = self.machine
        m("start", "tiny", "--cpus", "1", "--memory", "512")
        for _ in range(10):
            self.assertEqual(self.guest("true", name="tiny"), b"")
        m("stop", "tiny")
        m("rm", "tiny", "--yes")

    def test_many_calls_at_once(self):
        files, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (files, hard))
        resource.setrlimit(resource.RLIMIT_NOFILE, (4096, hard))
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        calls = []
        self.addCleanup(lambda: [p.kill() for p in calls])

        def call(script, *args, files=4096):
            p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sh", "-c", script, "sh", *args], env=self.env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (files, hard)))
            calls.append(p)
            return p

        def finish(running, data):
            with concurrent.futures.ThreadPoolExecutor(len(running)) as pool:
                ended = list(pool.map(lambda p, text: p.communicate(text, timeout=60), running, data))
            return [(p.returncode, *output) for p, output in zip(running, ended)]

        # One ssh process on the Mac serves the calls. It inherits the caller's file
        # limit, 256 in a terminal, and quits at file number 1024. Calls that do not
        # fit must neither fail nor end those that run.
        config = Path(self.machine("config", "dev").decode().strip())

        def end_ssh():
            subprocess.run(["/usr/bin/ssh", "-F", config, "-O", "exit", "dev"], env=self.env, check=True, capture_output=True)

        for files in (4096, 256):
            end_ssh()
            finish([call("true", files=files)], [b""])
            running = [call("echo up; cat", files=files) for _ in range(270)]
            for p in running:
                self.assertEqual(p.stdout.readline(), b"up\n")
            ended = finish(running, [b"done"] * len(running))
            self.assertEqual({(code, out) for code, out, _ in ended}, {(0, b"done")})

        # sshd must not drop logins at random while others are under way.
        port = next(line.split()[1] for line in config.read_text().splitlines() if line.split()[0] == "Port")
        logins = [socket.create_connection(("127.0.0.1", int(port)), timeout=5) for _ in range(60)]
        for sock in logins:
            with sock:
                self.assertTrue(sock.recv(64).startswith(b"SSH-2.0-"))

        # The answers belong to the right calls. Without a shared connection all calls
        # log in at once, and ssh says so. With one it adds nothing.
        data = [f"{i} ".encode() * 1000 for i in range(60)]
        for shared in (True, True, False):
            if not shared:
                end_ssh()
            running = [call('cat; echo "$1" >&2; exit "$1"', str(i), files=256) for i in range(60)]
            for i, (code, out, err) in enumerate(finish(running, data)):
                self.assertEqual((code, out), (i, data[i]), err)
                if shared:
                    self.assertEqual(err, f"{i}\n".encode())

    def test_stop_returns_dead_blocks(self):
        m = self.machine
        m("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("sh", "-c", "head -c 8M /dev/urandom > keep && sha256sum keep > sum")
        disk = Path(m("config", "dev").decode().strip()).with_name("root.img")
        m("stop", "dev")
        add_dead_blocks(disk, 1536 << 20)  # a stop ignores less than 1 GiB
        before = allocated(disk)
        m("start", "dev")
        m("stop", "dev")
        self.assertLess(allocated(disk), before - (1400 << 20))
        m("start", "dev")
        self.guest("sha256sum", "-c", "sum")

    def test_limits_for_large_projects(self):
        self.machine("start", "dev", "--cpus", "2", "--memory", "1024", "--docker")
        # A dev server watches each file, and a database maps many small regions.
        self.guest("python3", "-c", """
import ctypes, os
linux = ctypes.CDLL(None, use_errno=True)
watcher = linux.inotify_init1(0)
os.mkdir("many")
for i in range(50000):
    open(f"many/{i}", "w").close()
    if linux.inotify_add_watch(watcher, b"many/%d" % i, 2) < 0:
        raise OSError(ctypes.get_errno(), f"cannot watch file {i}")
""")
        self.guest("python3", "-c", """
import mmap
private = mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS
regions = [mmap.mmap(-1, mmap.PAGESIZE, private, i % 2 + 1) for i in range(100000)]
""")
        self.guest("sh", "-c", "sudo tar -C /opt/boxcrane -c busybox | docker import - tiny")
        limits = self.guest("docker", "run", "--rm", "tiny", "/busybox", "sh", "-c", "ulimit -Sn; ulimit -Hn")
        self.assertEqual(limits, b"1024\n524288\n")

    def test_isolated_workspace(self):
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "1024", "--docker")
        m("ws", "create", "dev", "a")
        m("ws", "create", "dev", "b")
        self.guest("sh", "-ec", """
            mkdir project workspaces/.import.half
            echo b | tee workspaces/b/f workspaces/.tmp/b/f project/f
            cd workspaces/b && tmux new-session -d "exec sleep 1000" """)

        def inside(script, *args, **kw):
            return m("ws", "exec", "dev", "a", "--isolated", "--", "sh", "-c", script, "sh", *args, **kw)

        # Only the own workspace exists, by every path.
        self.assertEqual(inside("cd; ls -A project workspaces workspaces/.tmp"),
                         b"project:\n\nworkspaces:\n.tmp\na\n\nworkspaces/.tmp:\na\n")
        for path in ("$HOME/workspaces/b", "../b", "$HOME/workspaces/.tmp/b", "$HOME/project"):
            inside(f"cat {path}/f", code=1)
            inside(f"echo lost > {path}/f", code=2)
        self.assertEqual(self.guest("cat", "workspaces/b/f", "workspaces/.tmp/b/f", "project/f"), b"b\n" * 3)
        # A file that would vanish with the command cannot be written at all.
        inside("mkdir ../new", code=1)
        # The others' processes are neither a target nor a way to their files.
        inside("pkill sleep", code=1)
        inside("kill $1", self.guest("pgrep", "-x", "sleep").decode().strip(), code=1)
        self.assertEqual(inside("cat /proc/[0-9]*/cwd/f /proc/[0-9]*/root/$HOME/workspaces/b/f", code=1), b"")
        self.guest("pgrep", "-x", "sleep")

        # The own workspace is complete and at its usual path, also for tools that look at the user.
        self.assertEqual(inside("pwd; id -un; id -u; echo $TMPDIR; echo t > /tmp/t; cat $TMPDIR/t"),
                         b"/home/agent/workspaces/a\nagent\n1000\n/home/agent/workspaces/.tmp/a\nt\n")
        inside("echo new > file && git add file && git commit -qm new && git fsck --strict")
        self.assertEqual(self.guest("stat", "-c", "%U:%G", "workspaces/a/file", "workspaces/.tmp/a/t"), b"agent:agent\n" * 2)
        self.assertIn(b"+new\n", m("ws", "diff", "dev", "a"))
        inside("codex sandbox -- true")
        inside("codex sandbox -- touch denied", code=1)
        inside("sudo -n true", code=1)  # as before
        self.guest("sh", "-c", "sudo tar -C /opt/boxcrane -c busybox | docker import - tiny")
        self.assertEqual(inside('d=$(mktemp -d); cp file "$d"; docker run --rm --network none -v "$PWD:/w" -v "$d:/t" tiny '
                                "/busybox cat /w/file /t/file"), b"new\nnew\n")

        # Input, output and exit codes are those of the command.
        data = bytes(range(256)) * 1024
        self.assertEqual(inside("cat", data=data), data)
        self.assertEqual(inside('printf "<%s>" "$@"', "a' b", "", "$(id)", "a\nb"), b"<a' b><><$(id)><a\nb>")
        for script, code in (("exit 42", 42), ("exit 1", 1), ("kill -TERM $$", 143), ("kill -KILL $$", 137)):
            inside(script, code=code)
        m("ws", "exec", "dev", "a", "--isolated", "--", "no-such-command", code=127)
        inside("sleep 2000 &")
        self.assertEqual(self.guest("sh", "-c", "pgrep -fx 'sleep 2000' || echo none"), b"none\n")

        # Without isolation the command does not run.
        self.guest("sudo", "sysctl", "-qw", "user.max_user_namespaces=0")
        p = subprocess.run([BOX, "machine", "ws", "exec", "dev", "a", "--isolated", "--", "touch", "ran"],
                           env=self.env, capture_output=True, timeout=10)
        self.assertEqual((p.returncode, p.stdout), (125, b""), p.stderr)
        self.assertIn(b"--isolated needs", p.stderr)
        self.guest("test", "!", "-e", "workspaces/a/ran")
        self.guest("sudo", "sysctl", "-qw", "user.max_user_namespaces=1000")

        # Neither removing the workspace nor stopping the VM waits for such a command.
        for name, action in (("a", ("ws", "rm", "dev", "a", "--yes")), ("b", ("stop", "dev"))):
            p = subprocess.Popen([BOX, "machine", "ws", "exec", "dev", name, "--isolated", "--", "sh", "-c",
                                  "trap '' TERM; echo up; while :; do sleep .1; done"], env=self.env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.addCleanup(p.stdout.close)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), b"up\n")
            m(*action)  # stop fails if the disk could not be made read-only

    def test_ssh_rst_resilience(self):
        self.machine("start", "dev", "--memory", "2048")
        cfg = Path(self.machine("config", "dev").decode().strip()).read_text()
        port = None
        for line in cfg.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0] == "Port":
                port = int(parts[1])
        self.assertIsNotNone(port)
        # Abrupt TCP RSTs against the forwarded SSH listener must not SIGPIPE boxcrane-vm.
        for i in range(20):
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            if i % 2 == 1:
                s.sendall(b"SSH-2.0-rstprobe\r\n")
            s.close()
        for _ in range(20):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                self.assertTrue(s.recv(64).startswith(b"SSH-2.0-"))
        self.assertEqual(self.guest("echo", "alive"), b"alive\n")

    def test_docker_stop(self):
        m = self.machine
        m("start", "dev", "--memory", "1536", "--docker")
        # No network needed: the image holds only links into the guest's own /usr.
        self.guest("sh", "-ec", """
            mkdir -p image/usr && cd image && ln -s usr/bin bin && ln -s usr/lib lib
            tar -c . | docker import - guest
            run() { name=$1; shift; docker run -d --network none -v /usr:/usr:ro --name $name "$@"; }
            run plain --restart always guest /usr/local/bin/node -e 'setInterval(() => {}, 1000)'
            run once guest /usr/local/bin/node -e '
                process.once("SIGTERM", () => setTimeout(() => process.exit(3), 1000)); setInterval(() => {}, 1000)'
            run init --init guest sh -c 'trap "sleep 1; exit 4" TERM; while :; do sleep .1; done'
            run saves --restart unless-stopped -v "$HOME:/data" guest sh -c '
                trap "sleep 1; echo saved >> /data/log; exit 0" TERM; while :; do sleep .1; done'
        """)

        def containers():
            out = self.guest("docker", "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}",
                             "plain", "once", "init", "saves")
            return out.decode().splitlines()

        def stop():
            began = time.monotonic()
            m("stop", "dev")  # fails if the disk could not be made read-only
            took = time.monotonic() - began
            time.sleep(.5)  # the Mac may hold the disk a moment longer
            return took

        time.sleep(31)  # a younger container may still be setting itself up
        self.assertLess(stop(), 6)
        m("start", "dev")
        self.assertEqual(containers(), ["true 0", "false 3", "false 4", "true 0"])
        self.assertEqual(self.guest("cat", "log"), b"saved\n")
        # The young container without a handler gets its 10 s, even without dockerd.
        self.guest("sudo", "pkill", "-KILL", "-x", "dockerd")
        self.assertGreater(stop(), 9)
        m("start", "dev")
        self.assertEqual(containers()[::3], ["true 0", "true 0"])
        self.assertEqual(self.guest("cat", "log"), b"saved\nsaved\n")

    def test_docker_build(self):
        # A layer that writes into a folder from an earlier layer needs file
        # capabilities and other extended attributes on the ext4 disk.
        self.machine("start", "dev", "--memory", "2048", "--docker")
        self.guest("sh", "-ec", "sudo tar -C /opt/boxcrane -c busybox | docker import - base; mkdir app; cat > app/Dockerfile",
                   data=b"""FROM base
WORKDIR /app
COPY package.json ./
RUN ["/busybox", "cp", "package.json", "installed"]
COPY . .
RUN ["/busybox", "touch", "installed"]
CMD ["/busybox", "cat", "installed", "server.js"]
""")
        self.guest("sh", "-ec", "cd app; echo one > package.json; echo two > server.js; docker build -t app .")
        self.assertEqual(self.guest("docker", "run", "--rm", "--network", "none", "app"), b"one\ntwo\n")
        self.guest("sh", "-ec", "cp /bin/true tool; sudo setcap cap_net_raw+ep tool; getcap tool | grep cap_net_raw")

    def test_docker_starts_when_used(self):
        m = self.machine
        running = "pgrep -xc dockerd || true"

        def restart():
            m("stop", "dev")  # fails if the disk could not be made read-only
            time.sleep(.5)  # the Mac may hold the disk a moment longer
            m("start", "dev")

        m("start", "dev", "--memory", "1536", "--docker")
        self.assertEqual(self.guest("stat", "-c", "%F %U %G %a", "/run/docker.sock"), b"socket root docker 660\n")
        self.assertEqual(self.guest("sh", "-c", running), b"0\n")
        # Many first clients at once, straight to the socket and as impatient as Go.
        self.assertEqual(self.guest("python3", "-c", """
import socket
clients = [socket.socket(socket.AF_UNIX) for _ in range(200)]
for c in clients:
    c.setblocking(False)
    c.connect("/run/docker.sock")
    c.send(b"GET /_ping HTTP/1.0\\r\\n\\r\\n")
for c in clients:
    c.settimeout(30)
print({c.recv(12) for c in clients})
"""), b"{b'HTTP/1.0 200'}\n")

        # Only containers that restart by themselves bring dockerd up with the VM.
        self.guest("sh", "-ec", """
            mkdir -p image/usr && cd image && ln -s usr/bin bin && ln -s usr/lib lib && tar -c . | docker import - guest
            docker run -d --init --network none -v /usr:/usr:ro --name web guest sleep 1000""")
        restart()
        self.assertEqual(self.guest("sh", "-c", running), b"0\n")
        self.guest("docker", "update", "--restart", "on-failure", "web")
        self.guest("docker", "start", "web")
        restart()
        self.assertEqual(self.guest("pgrep", "-fxc", "sleep 1000"), b"1\n")

        # The next client starts a dockerd that was killed.
        time.sleep(3)
        self.guest("sudo", "pkill", "-KILL", "-x", "dockerd")
        self.assertEqual(self.guest("docker", "ps", "-a", "--format", "{{.Names}}"), b"web\n")
        self.guest("docker", "rm", "-f", "web")

        # A dockerd that cannot start says why, and the workspace works without it.
        self.guest("sudo", "sh", "-c", "mkdir -p /etc/docker; echo '{ bad' >/etc/docker/daemon.json")
        restart()
        for command in (["ps"], ["build", "image"]):
            p = subprocess.run([BOX, "machine", "exec", "dev", "--", "docker", *command], env=self.env,
                               capture_output=True, timeout=5)
            self.assertEqual(p.returncode, 1)
            self.assertRegex(p.stderr, b"Docker did not start: .*daemon.json: invalid character.*boxcrane-docker.log")
        self.guest("sudo", "rm", "/etc/docker/daemon.json")
        time.sleep(3.1)
        self.assertEqual(self.guest("docker", "ps", "-q"), b"")

        # Stopped in the middle of a start.
        m("stop", "dev")
        time.sleep(.5)
        for wait in (0, .05, .1):
            m("start", "dev")
            client = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "docker", "ps"], env=self.env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(wait)
            m("stop", "dev")
            client.wait(timeout=10)
            time.sleep(.5)

    def test_container_removal_is_quick(self):
        # Linux waits for several timer ticks when a container's network goes away.
        # At 100 ticks per second this took 4 to 6 times as long as without a network.
        self.machine("start", "dev", "--memory", "2048", "--docker")
        self.guest("sh", "-ec", "sudo tar -C /opt/boxcrane -c busybox | docker import - base")
        times = json.loads(self.guest("python3", "-c", """
import json, subprocess, time
def run(network):
    start = time.monotonic()
    subprocess.run(["docker", "run", "--rm", "--network", network, "base", "/busybox", "true"], check=True)
    return time.monotonic() - start
print(json.dumps([[run("none"), run("bridge")] for _ in range(6)]))
"""))
        without, bridge = (min(t) for t in zip(*times))
        self.assertLess(bridge, 2.5 * without)

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs Docker Hub")
    def test_compose(self):
        self.machine("start", "dev", "--memory", "4096", "--docker")
        self.guest("sh", "-ec", "cat > compose.yaml && docker compose up --exit-code-from demo && docker compose down",
                   data=b"services:\n  demo:\n    image: alpine:3.22\n    command: [echo, hello]\n")
        self.machine("stop", "dev")
        self.machine("start", "dev")
        self.assertEqual(self.guest("docker", "run", "--pull=never", "--rm", "alpine:3.22", "echo", "ok"), b"ok\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
