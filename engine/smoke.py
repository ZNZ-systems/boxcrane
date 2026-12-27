"""Real Apple silicon integration tests. All VM state is under a temporary HOME."""
import concurrent.futures
import hashlib
import os
from pathlib import Path
import pty
import select
import socket
import struct
import subprocess
import tempfile
import termios
import threading
import time
import unittest

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"


class Linux(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        # No Apple container, Docker, or other helper can be found via PATH.
        self.env = {"HOME": home.name, "PATH": "/nonexistent"}

    def vm(self, *args, code=0, data=None):
        p = subprocess.run([BOX, "vm", *args], input=data, capture_output=True,
                           timeout=20, env=self.env)
        self.assertEqual(p.returncode, code, p.stderr)
        return p

    def start(self, *args, **kwargs):
        proc = subprocess.Popen([BOX, "vm", *args], env=self.env, **kwargs)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()

        self.addCleanup(stop)
        return proc

    def test_process(self):
        p = self.vm("--cpus", "2", "--memory", "512", "--", "sh", "-c",
                    'echo "$(nproc) $(uname -m)"; ls /sys/class/net; echo err >&2; exit 7',
                    code=7)
        self.assertEqual(p.stdout, b"2 aarch64\nlo\n")
        self.assertEqual(p.stderr, b"err\n")
        self.vm("--", "no-such-executable", code=127)
        self.vm("--", "sh", "-c", "kill -TERM $$", code=143)
        data = bytes(range(256)) * 8192
        self.assertEqual(self.vm("-i", "--", "cat", data=data).stdout, data)
        self.assertEqual(self.vm(data=b"echo hello\nexit 4\n", code=4).stdout, b"hello\n")

    def test_disks(self):
        self.vm("--name", "lab", "--", "sh", "-c", "echo saved >/root/n; exit 3", code=3)
        self.assertEqual(self.vm("list").stdout, b"lab\n")
        self.vm("--", "test", "!", "-e", "/root/n")
        p = self.start("--name", "lab", "--", "sh", "-c",
                       "echo edited >/root/n; echo ready; sleep 60", stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 5)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        self.assertIn(b"already running", self.vm("--name", "lab", "--", "true", code=125).stderr)
        self.vm("rm", "lab", "--yes", code=125)
        p.kill()
        p.wait(timeout=5)
        self.assertEqual(self.vm("--name", "lab", "--", "cat", "/root/n").stdout, b"saved\n")
        self.vm("clone", "lab", "copy")
        self.vm("clone", "lab", "copy", code=125)
        self.vm("--name", "copy", "--", "sh", "-c", "grep saved /root/n && echo changed >/root/n")
        self.assertEqual(self.vm("--name", "lab", "--", "cat", "/root/n").stdout, b"saved\n")
        self.vm("rm", "copy", "--yes")
        self.vm("rm", "lab", code=125)
        self.vm("rm", "lab", "--yes")
        self.assertEqual(self.vm("list").stdout, b"")
        self.vm("--name", "../bad", "--", "true", code=125)
        self.vm("--memory", "0", "--", "true", code=125)

    def test_read_only(self):
        project = self.home / "two words"
        project.mkdir()
        (project / "message").write_text("Mac")
        self.vm("--share", self.home, "--", "true", code=2)
        (project / "home").symlink_to(self.home)
        self.vm("--share", project / "home", "--", "true", code=2)
        p = self.vm("--share", project, "--", "sh", "-c", "pwd; cat message; echo linux >message", code=1)
        self.assertEqual(p.stdout, b"/workspace\nMac")
        self.assertEqual((project / "message").read_text(), "Mac")

    def test_terminal(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        p = self.start(stdin=slave, stdout=slave, stderr=slave)

        def expect(word):
            data = b""
            until = time.monotonic() + 5
            while word not in data:
                self.assertTrue(select.select([master], [], [], max(0, until - time.monotonic()))[0], data)
                data += os.read(master, 8192)

        expect(b"# ")
        os.write(master, b"tty; sleep 30\n")
        expect(b"/dev/pts/")
        time.sleep(0.1)
        os.write(master, b"\x03")
        expect(b"# ")
        time.sleep(0.1)
        os.write(master, b"exit 8\n")
        expect(b"exit 8\r\n")
        self.assertEqual(p.wait(timeout=5), 8)
        self.assertEqual(before, termios.tcgetattr(slave))

    def test_terminate_terminal(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        p = self.start(stdin=slave, stdout=slave, stderr=slave)
        self.assertTrue(select.select([master], [], [], 5)[0])
        os.read(master, 8192)
        p.terminate()
        self.assertTrue(select.select([master], [], [], 5)[0])
        os.read(master, 8192)
        self.assertEqual(p.wait(timeout=5), 125)
        self.assertEqual(before, termios.tcgetattr(slave))

    def test_publish(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            spec = f"{port}:8000"
            reserved.listen()
            self.vm("--publish", spec, "--", "true", code=125)
        p = self.start("--publish", spec, "--", "sh", "-c",
                       "nc -lk -p 8000 -e /bin/cat & "
                       "until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; echo ready; wait",
                       stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 5)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")

        def echo(i):
            payload = bytes([i]) * 49152
            with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
                client.sendall(payload)
                client.shutdown(socket.SHUT_WR)
                with client.makefile("rb") as stream:
                    self.assertEqual(stream.read(), payload)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(echo, range(24)))
        p.terminate()
        p.wait(timeout=5)
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port), timeout=1)

    def test_publish_resilience(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       "nc -lk -p 8000 -e /bin/cat & "
                       "until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; echo ready; wait",
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.assertTrue(select.select([p.stdout], [], [], 5)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")

        # 20 abrupt TCP RSTs must not kill the VM or wedge the worker pool.
        for i in range(20):
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            if i % 2 == 1:
                s.sendall(b"x" * 16384)
            s.close()
        self.assertIsNone(p.poll())
        for i in range(20):
            msg = f"clean-{i}\n".encode()
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(msg)
                s.shutdown(socket.SHUT_WR)
                with s.makefile("rb") as stream:
                    self.assertEqual(stream.read(), msg)

        # 1 MiB duplex echo with half-close must preserve exact bytes.
        payload = os.urandom(1024 * 1024)
        expected = hashlib.sha256(payload).hexdigest()
        with socket.create_connection(("127.0.0.1", port), timeout=15) as s:
            got = bytearray()
            def reader():
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    got.extend(chunk)
            t = threading.Thread(target=reader)
            t.start()
            s.sendall(payload)
            s.shutdown(socket.SHUT_WR)
            t.join(timeout=15)
            self.assertFalse(t.is_alive())
            self.assertEqual(hashlib.sha256(got).hexdigest(), expected)

        # 16 simultaneous connections (8 idle keepalive + 8 active) must not deadlock.
        idles = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(8)]
        try:
            def active_echo(i):
                data = bytes([i + 1]) * 131072
                with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
                    got = bytearray()
                    def rd():
                        while True:
                            chunk = s.recv(65536)
                            if not chunk:
                                break
                            got.extend(chunk)
                    t = threading.Thread(target=rd)
                    t.start()
                    s.sendall(data)
                    s.shutdown(socket.SHUT_WR)
                    t.join(timeout=10)
                    self.assertFalse(t.is_alive())
                    self.assertEqual(bytes(got), data)

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(active_echo, range(8)))
        finally:
            for s in idles:
                s.close()

        # Slow reader under backpressure must not block a concurrent fast client.
        slow_payload = os.urandom(512 * 1024)
        slow_err = []
        slow_got = bytearray()

        def slow_client():
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
                    def send_all():
                        s.sendall(slow_payload)
                        s.shutdown(socket.SHUT_WR)
                    wt = threading.Thread(target=send_all)
                    wt.start()
                    for _ in range(16):
                        buf = bytearray()
                        while len(buf) < 4096:
                            chunk = s.recv(4096 - len(buf))
                            if not chunk:
                                break
                            buf.extend(chunk)
                        slow_got.extend(buf)
                        time.sleep(0.02)
                    while True:
                        chunk = s.recv(65536)
                        if not chunk:
                            break
                        slow_got.extend(chunk)
                    wt.join(timeout=10)
            except Exception as exc:
                slow_err.append(exc)

        st = threading.Thread(target=slow_client)
        st.start()
        time.sleep(0.05)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as fast:
            fast.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for i in range(20):
                msg = bytes([i]) * 64
                fast.sendall(msg)
                buf = bytearray()
                while len(buf) < 64:
                    chunk = fast.recv(64 - len(buf))
                    self.assertTrue(chunk)
                    buf.extend(chunk)
                self.assertEqual(bytes(buf), msg)
        st.join(timeout=20)
        self.assertFalse(st.is_alive())
        self.assertEqual(slow_err, [])
        self.assertEqual(bytes(slow_got), slow_payload)

    @unittest.skipUnless(os.environ.get("TEST_NET"), "set TEST_NET=1 to contact Alpine")
    def test_packages(self):
        self.vm("--name", "dev", "--net", "--", "apk", "add", "--no-cache", "jq")
        self.assertTrue(self.vm("--name", "dev", "--", "jq", "--version").stdout.startswith(b"jq-"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
