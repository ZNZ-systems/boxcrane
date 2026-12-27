"""Run after agents.sh on Apple silicon. No access to the user's VM store."""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import unittest
import urllib.request

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"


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

    def test_forward(self):
        self.machine("start", "dev", "--memory", "2048")
        self.machine("forward", "dev", "8000:65536", code=125)
        self.guest("tmux", "new", "-d", "echo hello > index.html && python3 -m http.server 8888 --bind 127.0.0.1")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with subprocess.Popen([BOX, "machine", "forward", "dev", f"{port}:8888"], env=self.env) as p:
            try:
                for _ in range(50):
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as res:
                            self.assertEqual(res.read(), b"hello\n")
                            return
                    except OSError:
                        time.sleep(.1)
                self.fail("no answer from Linux")
            finally:
                p.terminate()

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
