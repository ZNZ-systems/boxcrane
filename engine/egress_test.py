"""Sandboxes behind the egress proxy, and `bx claude` / `bx codex`, on real VMs.

Run after agents.sh on Apple silicon. A mock model API on 127.0.0.1 and made-up keys stand in for
the real ones. No access to the user's VM store or credentials.
"""
import concurrent.futures
import fcntl
import ctypes
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import shlex
import signal
import socket
import ssl
import struct
import subprocess
import tempfile
import termios
import threading
import time
import unittest

import smoke
from smoke import APPLE, BOX, CHOICE
from mock_model import Mock

VM = BOX.with_name("boxcrane-vm")
SHOWN = "sk-ant-api03-boxcrane-placeholder-00112233445566778899"
API = "http://127.0.0.1:3129"

# Sends raw requests to the proxy and prints the status of each answer.
ASK = r"""
import socket, sys
for req in sys.argv[1:]:
    port, text = req.split('|', 1)
    s = socket.create_connection(('127.0.0.1', int(port)), 20)
    s.sendall(text.encode().decode('unicode_escape').encode())
    data = b''
    try:
        while b'\r\n' not in data:
            part = s.recv(4096)
            if not part: break
            data += part
    except OSError: pass
    s.close()
    print(data.split(b' ')[1].decode() if data.startswith(b'HTTP/') else 'none')
"""


def connect(target):
    return f"3128|CONNECT {target} HTTP/1.1\\r\\nHost: {target}\\r\\n\\r\\n"


def get(url):
    return f"3128|GET {url} HTTP/1.1\\r\\nHost: x\\r\\n\\r\\n"


class Names:
    """A DNS server whose answers the test chooses."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.table, self.asked = {}, []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                q, peer = self.sock.recvfrom(512)
            except OSError:
                return
            at, labels = 12, []
            while q[at]:
                labels.append(q[at + 1:at + 1 + q[at]].decode())
                at += q[at] + 1
            name, kind = ".".join(labels), q[at + 2]
            end = q[:at + 5]
            if kind == 1:
                self.asked.append(name)
            ips = self.table.get(name, [])
            if callable(ips):
                ips = ips(kind)
            ips = [i for i in ips if (":" in i) == (kind == 28)]
            out = q[:2] + b"\x81\x80" + struct.pack(">HHHH", 1, len(ips), 0, 0) + end[12:]
            for ip in ips:
                raw = socket.inet_pton(socket.AF_INET6 if kind == 28 else socket.AF_INET, ip)
                out += b"\xc0\x0c" + struct.pack(">HHIH", kind, 1, 0, len(raw)) + raw
            self.sock.sendto(out, peer)


def on_disk(disk, needle):
    """Whether the allocated parts of a sparse disk hold `needle`."""
    with open(disk, "rb") as f:
        fd, size, at = f.fileno(), os.fstat(f.fileno()).st_size, 0
        while at < size:
            try:
                start = os.lseek(fd, at, 4)  # SEEK_DATA
            except OSError:
                return False
            end = os.lseek(fd, start, 3)  # SEEK_HOLE
            tail, pos = b"", start
            while pos < end:
                part = os.pread(fd, min(8 << 20, end - pos), pos)
                if not part:
                    break
                if needle in tail + part:
                    return True
                tail, pos = part[-len(needle):], pos + len(part)
            at = end
    return False


class Base(smoke.Case):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="egr", dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.addCleanup(smoke.end_rest)
        self.home = Path(temp.name)
        self.store = self.home / "Library/Application Support/boxcrane"
        self.env = {"HOME": temp.name, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", **CHOICE}
        self.key = "sk-ant-api03-FAKE" + secrets.token_hex(16)
        self.mock = Mock(self.key)
        self.addCleanup(self.mock.close)
        self.addCleanup(self.end_all)

    def end_all(self):
        for d in (self.store / "machines").glob("*"):
            if (d / "sandbox.mode").exists():
                subprocess.run([VM, "--machine", "stop", d.name], env=self.env, capture_output=True, timeout=30)

    def call(self, *args, code=0, data=b"", timeout=240, cwd=None, env=None):
        p = subprocess.run([BOX, *args], input=data, env={**self.env, **(env or {})}, capture_output=True, timeout=timeout, cwd=cwd)
        if code is not None:
            self.assertEqual(p.returncode, code, p.stdout[-2000:] + p.stderr[-3000:])
        return (p.stdout + p.stderr).decode(errors="replace")

    def inside(self, name, line, **kw):
        return self.call("machine", "exec", name, "--", "bash", "-c", line, **kw)

    def as_root(self, name, line):
        return subprocess.run([VM, "--machine", "exec-root", name, "--", "bash", "-c", line], env=self.env, check=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=120).stdout.decode()

    def start(self, name, user="", **config):
        """A sandbox with a proxy, as `bx claude` starts one."""
        d = self.store / "machines" / name
        d.mkdir(parents=True)
        with open(d / "boot.log", "w") as log:
            p = subprocess.Popen([VM, "--egress", "start", name, "--sandbox", "--cpus", "2", "--memory", "1024"], env=self.env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, start_new_session=True)
        self.addCleanup(lambda: (p.poll() is None and os.killpg(p.pid, signal.SIGKILL), p.wait()))
        p.stdin.write(json.dumps({"user": user, "cwd": "/home/agent" if user else "/", "egress": config}).encode() + b"\n")
        p.stdin.close()
        said = p.stdout.read(6) if select.select([p.stdout], [], [], 60)[0] else b""
        p.stdout.close()
        self.assertEqual(said, b"ready\n", (d / "boot.log").read_text())
        return p

    def with_model(self, name, **more):
        return self.start(name, api="anthropic", key=self.key, shown=SHOWN, url=self.mock.url, **more)

    def statuses(self, name, *reqs):
        return self.inside(name, "python3 -c " + shlex.quote(ASK) + " " + " ".join(map(shlex.quote, reqs))).split()

    def processes(self, name):
        rows = subprocess.run(["/bin/ps", "-Eaxww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace").stdout
        return {r.split()[2]: (int(r.split()[0]), r) for r in rows.splitlines() if f"HOME={self.home} " in r + " " and f" start {name} " in r}


class Escape(Base):
    def test_no_network_card(self):
        made = json.loads(self.call("sandbox", "create", "--json", "--name", "a", "--cpus", "2", "--memory", "1G", "--allow-host", "example.com"))
        self.assertEqual((made["offline"], made["allow"]), (False, ["example.com"]))
        self.assertEqual((self.store / "machines/a/sandbox.mode").read_text(), "proxy")
        self.assertEqual(self.inside("a", "ls /sys/class/net; echo $HTTPS_PROXY"), "lo\nhttp://127.0.0.1:3128\n")
        self.inside("a", "curl -s --noproxy '*' -m 3 http://1.1.1.1", code=7)
        self.call("sandbox", "rm", "a")
        self.assertEqual(self.processes("a"), {})
        self.assertEqual(list((self.store / "machines/a").glob("egress-*")), [])

    def test_only_listed_hosts(self):
        names = Names()
        self.env["BOXCRANE_EGRESS_DNS"] = str(names.port)
        names.table["evil.test"] = ["1.1.1.1"]
        self.start("a", allow=["good.test", "*.cdn.test", "git.test:8443"])
        reqs = [connect("evil.test:443"), get("http://evil.test/"), connect("good.test:22"), connect("cdn.test:443"),
                connect("evilcdn.test:443"), connect("good.test.evil.test:443"), connect("git.test:443"), connect("1.1.1.1:443")]
        self.assertEqual(self.statuses("a", *reqs), ["403"] * len(reqs))
        # A refused name is not even looked up.
        self.assertEqual(names.asked, [])
        odd = [connect("127.1:443"), connect("0x7f000001:443"), connect("[::1]:443"), get("http://good.test@evil.test/"),
               "3128|POST http://good.test/ HTTP/1.1\\r\\nContent-Length: 1\\r\\nTransfer-Encoding: chunked\\r\\n\\r\\n"]
        self.assertEqual(self.statuses("a", *odd), ["400"] * len(odd))

    def test_private_and_metadata_addresses(self):
        for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254"):
            self.assertIn("private or local", self.call("sandbox", "create", "--allow-host", ip, code=1))
        names = Names()
        self.env["BOXCRANE_EGRESS_DNS"] = str(names.port)
        inside = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.64.1", "169.254.169.254", "100.100.100.200", "0.0.0.0",
                  "::1", "fd00:ec2::254", "fe80::1", "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe"]
        for i, ip in enumerate(inside):
            names.table[f"n{i}.test"] = [ip]
        names.table["mixed.test"] = ["1.1.1.1", "10.0.0.1"]
        self.start("a", allow=[*[f"n{i}.test" for i in range(len(inside))], "mixed.test"])
        reqs = [connect(f"n{i}.test:443") for i in range(len(inside))] + [get("http://n4.test/latest/meta-data/"), connect("mixed.test:443")]
        self.assertEqual(self.statuses("a", *reqs), ["403"] * len(reqs))
        self.assertIn("private or local", (self.store / "machines/a/boot.log").read_text())

    def test_dns_rebinding(self):
        names = Names()
        self.env["BOXCRANE_EGRESS_DNS"] = str(names.port)
        # A listener on the Mac that the rebound name points at.
        trap = socket.socket()
        self.addCleanup(trap.close)
        trap.bind(("0.0.0.0", 0))
        trap.listen(8)
        trap.setblocking(False)
        port = trap.getsockname()[1]
        seen = []

        def flip(kind):
            if kind != 1:
                return []
            seen.append(1)
            return ["1.1.1.1"] if len(seen) == 1 and os.environ.get("TEST_NET") else ["127.0.0.1"]
        names.table["flip.test"] = flip
        self.start("b", allow=["flip.test", f"flip.test:{port}"])
        if os.environ.get("TEST_NET"):
            self.assertEqual(self.statuses("b", connect("flip.test:443")), ["200"])
            self.assertEqual(len(seen), 1)  # one lookup, and the connection went to that address
        self.assertEqual(self.statuses("b", connect(f"flip.test:{port}"), connect("flip.test:443"), get(f"http://flip.test:{port}/")), ["403"] * 3)
        with self.assertRaises(BlockingIOError):
            trap.accept()

    def test_other_vm_sockets_stay_closed(self):
        self.start("a", allow=["example.com"])
        probe = "import socket,sys\nfor p in (22,80,1024,1027,1029,5000):\n s=socket.socket(40,socket.SOCK_STREAM); s.settimeout(5)\n try: s.connect((2,p)); print('open',p)\n except OSError: pass\n"
        # In a VM of Apple's a frame with its length carries the request.
        head = "(len(r)).to_bytes(4,'little')" if APPLE else "b''"
        probe += "r=b'GET /v1/models HTTP/1.1\\r\\n\\r\\n'\ns=socket.socket(40,socket.SOCK_STREAM); s.settimeout(10); s.connect((2,1028))\n" \
                 f"s.sendall(b'M'+{head}+r); d=b''\nwhile b'HTTP/1.1 403' not in d: d+=s.recv(200) or sys.exit(1)\nprint(403)"
        self.assertEqual(self.inside("a", "python3 -c " + shlex.quote(probe)), "403\n")

    def test_key_stays_on_the_mac(self):
        self.env["ANTHROPIC_API_KEY"] = self.key
        self.with_model("a", user="agent")
        auth = f"-H 'x-api-key: {SHOWN}'"
        self.assertIn('"data":[]', self.inside("a", f"curl -s {auth} {API}/v1/models"))
        self.assertEqual(self.mock.seen[-1]["key"], self.key)
        # An answer that repeats the key does not carry it in.
        self.assertEqual(self.inside("a", f"curl -s {auth} {API}/v1/models/echo"), "your key is " + "*" * len(self.key))
        count = len(self.mock.seen)
        for req in (f"{auth} {API}/v1/organizations/api_keys", f"{auth} -X POST {API}/v1/files", f"{auth} --path-as-is {API}/v1/models/../files", f"{API}/v1/models"):
            self.assertEqual(self.inside("a", f"curl -s -o /dev/null -w '%{{http_code}}' {req}"), "403", req)
        self.assertEqual(len(self.mock.seen), count)
        # The agent is an ordinary user and cannot become root.
        self.assertEqual(self.inside("a", "id -un; id -Gn; sudo -n true 2>/dev/null || echo nosudo; grep NoNewPrivs /proc/self/status | tr -d '\\t'"), "agent\nagent\nnosudo\nNoNewPrivs:1\n")

        procs = self.processes("a")
        self.assertIn("--serve", procs)
        self.assertNotIn("ANTHROPIC_API_KEY", procs["--serve"][1])

        self.inside("a", f"curl -s {auth} {API}/v1/models/echo > ~/kept; env >> ~/kept; sync")
        hunt = f"cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n' > /root/env; grep -rIl {self.key[:10]}[{self.key[10]}]{self.key[11:20]} /root /home /etc /run /tmp /var /proc/cmdline 2>/dev/null; echo searched"
        self.assertEqual(self.as_root("a", hunt), "searched\n")
        self.call("machine", "fork", "a", "b")
        disk = self.store / "machines/b/root.img"
        self.assertTrue(on_disk(disk, b"your key is ****"), "the search of the disk finds what is there")
        self.assertFalse(on_disk(disk, self.key.encode()))
        self.assertFalse(on_disk(self.store / "machines/a/root.img", self.key.encode()))
        for f in (self.store / "machines/a").iterdir():
            if f.is_file() and f.name != "root.img":
                self.assertNotIn(self.key.encode(), f.read_bytes(), f.name)

    def test_streams(self):
        self.with_model("a")
        self.mock.gate.clear()
        p = subprocess.Popen([BOX, "machine", "exec", "a", "--", "curl", "-sN", "-H", f"x-api-key: {SHOWN}", f"{API}/v1/models/slow"],
                             env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0)
        self.assertTrue(select.select([p.stdout], [], [], 15)[0], "the first event waited for the end")
        self.assertEqual(p.stdout.readline(), b"first\n")
        self.mock.gate.set()
        self.assertEqual(p.communicate(timeout=15)[0], b"\nlast\n\n")
        n = 64 << 20
        self.assertEqual(self.inside("a", f"curl -s -H 'x-api-key: {SHOWN}' {API}/v1/models/bytes-{n} | wc -c").strip(), str(n))
        many = f"for i in $(seq 40); do curl -s -o /dev/null -w '%{{http_code}}\\n' -H 'x-api-key: {SHOWN}' {API}/v1/models & done; wait"
        self.assertEqual(self.inside("a", many).split(), ["200"] * 40)

    def test_tls_is_checked(self):
        d = self.home
        subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                        "-addext", "subjectAltName=IP:127.0.0.1", "-addext", "extendedKeyUsage=serverAuth", "-keyout", d / "k.pem", "-out", d / "c.pem"], check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(d / "c.pem", d / "k.pem")
        tls = Mock(self.key, context=ctx)
        self.addCleanup(tls.close)
        req = f"curl -s -o /dev/null -w '%{{http_code}}' -H 'x-api-key: {SHOWN}' {API}/v1/models"
        self.start("a", api="anthropic", key=self.key, shown=SHOWN, url=tls.url)
        self.assertEqual(self.inside("a", req), "502")
        self.assertEqual(tls.seen, [])
        der = ssl.PEM_cert_to_DER_cert((d / "c.pem").read_text()).hex()
        self.start("b", api="anthropic", key=self.key, shown=SHOWN, url=tls.url, anchor=der)
        self.assertEqual(self.inside("b", req), "200")
        self.assertEqual(tls.seen[-1]["key"], self.key)

    @unittest.skipIf(APPLE, "Apple's framework confines its own process")
    def test_vm_process_is_confined(self):
        self.start("a", allow=["example.com"])
        check = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
        pid = self.processes("a")["--serve"][0]
        quiet = 0x40000000

        def denied(op, path=None):
            check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            if path is None:
                return check(pid, op, quiet) == 1
            return check(pid, op, 1 | quiet, ctypes.c_char_p(os.path.realpath(path).encode())) == 1
        self.assertEqual(check(pid, None, 0), 1)
        secret = self.home / "secret"
        secret.write_text("x")
        for path in (secret, "/etc/hosts", self.store / "machines/a/boot.log", BOX):
            self.assertTrue(denied(b"file-read-data", path), path)
        self.assertTrue(denied(b"file-write-data", secret))
        self.assertTrue(denied(b"process-fork"))
        self.assertFalse(denied(b"file-read-data", self.store / "machines/a/root.img"))
        # Forwards still work.
        self.inside("a", "mkdir /w && echo hello >/w/i && (setsid python3 -m http.server 8000 -d /w >/dev/null 2>&1 &); until curl -s localhost:8000/i; do sleep .05; done")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        fwd = subprocess.Popen([BOX, "machine", "forward", "a", f"{port}:8000"], env=self.env, stderr=subprocess.PIPE)
        self.addCleanup(fwd.kill)
        self.assertIn(b"Forwarding", fwd.stderr.readline())
        self.assertEqual(subprocess.run(["curl", "-s", f"http://127.0.0.1:{port}/i"], capture_output=True).stdout, b"hello\n")
        fwd.kill()
        fwd.communicate()

    def test_proxy_and_vm_end_together(self):
        p = self.start("a", allow=["example.com"])
        os.kill(self.processes("a")["--serve"][0], signal.SIGKILL)
        p.wait(10)
        self.assertEqual(list((self.store / "machines/a").glob("egress-*")), [])

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs the internet")
    def test_reaches_listed_host(self):
        self.start("a", allow=["registry.npmjs.org", "example.com"])
        self.assertEqual(self.inside("a", "curl -s -o /dev/null -w '%{http_code} ' https://registry.npmjs.org/left-pad; curl -sL -o /dev/null -w '%{http_code}' http://example.com/"), "200 200")
        self.assertIn("left-pad", self.inside("a", "npm view left-pad name 2>&1"))


class Agents(Base):
    @classmethod
    def setUpClass(cls):
        cls.cache = tempfile.TemporaryDirectory(prefix="egc", dir="/tmp")

    @classmethod
    def tearDownClass(cls):
        cls.cache.cleanup()

    def setUp(self):
        super().setUp()
        self.env.update({"ANTHROPIC_API_KEY": self.key, "OPENAI_API_KEY": self.key, "BOXCRANE_ANTHROPIC_URL": self.mock.url, "BOXCRANE_OPENAI_URL": self.mock.url,
                         "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        # One installation of Claude Code for all tests.
        self.store.mkdir(parents=True)
        (self.store / "images").symlink_to(self.cache.name)
        self.repo = self.home / "repo"
        (self.repo / "sub").mkdir(parents=True)
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("one\n")
        (self.repo / "sub/b.txt").write_text("two\n")
        self.commit()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], env=self.env, check=True, capture_output=True, text=True).stdout

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "c")

    def agent(self, name, *args, **kw):
        return self.call("machine", name, *args, cwd=kw.pop("cwd", self.repo), **kw)

    def left(self):
        return [d.name for d in (self.store / "machines").glob("*") if (d / "root.img").exists()]

    def round_trip(self, name):
        self.mock.command = "id -un > who.txt; echo changed >> a.txt; env > env.txt; (sudo -n true && echo root || echo user) > sudo.txt"
        patch = self.home / "out.patch"
        out = self.agent(name, "--prompt", "change a.txt", "--patch", str(patch))
        self.assertIn("Mock is done.", out)
        self.assertIn(str(patch), out)
        self.assertTrue(self.mock.seen and all(s["key"] == self.key for s in self.mock.seen))
        text = patch.read_text()
        self.assertNotIn(self.key, text + out)
        self.assertIn("boxcrane-placeholder", text)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.git("apply", str(patch))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\nchanged\n")
        self.assertEqual((self.repo / "who.txt").read_text(), "agent\n")
        self.assertEqual((self.repo / "sudo.txt").read_text(), "user\n")
        self.assertEqual(self.left(), [])

    def test_codex(self):
        self.round_trip("codex")

    @unittest.skipUnless(os.environ.get("TEST_NET"), "downloads Claude Code")
    def test_claude(self):
        self.round_trip("claude")

    def test_refusals(self):
        self.assertIn("OPENAI_API_KEY", self.agent("codex", env={"OPENAI_API_KEY": ""}, code=125))
        self.assertIn("not in a Git repository", self.agent("codex", cwd=self.home, code=125))
        self.assertIn("exists already", self.agent("codex", "--patch", "a.txt", code=125))
        self.assertIn("no host to allow", self.agent("codex", "--allow-host", "*", code=125))
        self.assertEqual(self.left(), [])

    def test_nothing_changed_and_subfolder(self):
        self.mock.command = "true"
        self.assertIn("changed nothing", self.agent("codex", "--prompt", "x"))
        self.assertEqual(list((self.store / "patches").iterdir()), [])
        self.mock.command = "pwd > here.txt; git add here.txt; git commit -qm work"
        (self.repo / "a.txt").write_text("dirty\n")
        out = self.agent("codex", "exec", "x", cwd=self.repo / "sub")
        self.assertIn("Uncommitted changes stay", out)
        (patch,) = (self.store / "patches").iterdir()
        self.assertIn("b/sub/here.txt", patch.read_text())
        self.assertIn("+/home/agent/project/sub", patch.read_text())
        self.assertNotIn("dirty", patch.read_text())

    def test_many_files(self):
        for i in range(1600):
            (self.repo / "sub" / f"f{i}").write_text(f"{i}\n")
        os.symlink("a.txt", self.repo / "link")
        (self.repo / "run.sh").write_text("#!/bin/sh\n")
        (self.repo / "run.sh").chmod(0o755)
        self.commit()
        self.mock.command = "git rev-parse HEAD^{tree} > tree.txt; rm sub/f7"
        patch = self.home / "p"
        self.agent("codex", "--prompt", "x", "--patch", str(patch))
        self.assertIn("+" + self.git("rev-parse", "HEAD^{tree}").strip(), patch.read_text())
        self.assertEqual(patch.read_text().count("diff --git"), 2)

    def test_committed_ignored_files_are_kept(self):
        (self.repo / ".gitignore").write_text("*.log\n")
        self.mock.command = "echo fixture > kept.log; git add -f kept.log; git commit -qm fixture; echo noise > noise.log"
        for files in (0, 1600):
            for i in range(files):
                (self.repo / "sub" / f"f{i}").write_text(f"{i}\n")
            self.commit()
            patch = self.home / f"p{files}"
            self.agent("codex", "--keep", "--prompt", "x", "--patch", str(patch))
            (name,) = self.left()
            state = "cd project && md5sum .git/index"
            before = self.inside(name, state)
            for text in (patch.read_text(), self.call("machine", "diff", name)):
                self.assertIn("+fixture", text)
                self.assertNotIn("noise", text)
            self.assertEqual(self.inside(name, state), before)
            self.call("sandbox", "rm", name)

    def test_patch_never_replaces_a_late_file(self):
        patch = self.home / "late.patch"
        self.mock.command = "echo mine > mine.txt"
        handle = self.mock.server.RequestHandlerClass
        reply = handle.reply

        def late(h, *a):
            patch.write_text("someone else's")
            reply(h, *a)
        handle.reply = late
        out = self.agent("codex", "--prompt", "x", "--patch", str(patch), code=125)
        self.assertIn("kept in the workspace", out)
        self.assertEqual(patch.read_text(), "someone else's")
        self.assertEqual(len(self.left()), 1)
        self.assertEqual(list(self.home.glob("*.part")), [])

    def test_kept_sandbox_and_snapshot(self):
        out = self.agent("codex", "--keep", "--prompt", "x")
        (name,) = self.left()
        self.assertIn(name, out)
        self.assertIn("+made-by-mock", self.call("machine", "diff", name))
        self.call("sandbox", "snapshot", name, "snap")
        disk = self.store / "machines/snap/root.img"
        self.assertTrue(on_disk(disk, b"made-by-mock"))
        self.assertFalse(on_disk(disk, self.key.encode()))
        # A sandbox from the snapshot has no way to the model.
        self.call("sandbox", "create", "--name", "again", "--image", "snap", "--cpus", "2", "--memory", "1G")
        self.call("sandbox", "exec", "again", "--", "curl", "-s", "-m", "3", f"{API}/v1/models", code=7)
        self.call("sandbox", "rm", "--all")

    def test_interrupt_keeps_the_work(self):
        self.mock.command = "echo early > early.txt; sleep 300"
        p = subprocess.Popen([BOX, "machine", "codex", "--prompt", "x", "--patch", str(self.home / "p")], cwd=self.repo, env=self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        seen, end = b"", time.monotonic() + 30
        while b"sleep 300" not in seen and time.monotonic() < end:
            if select.select([p.stdout], [], [], 1)[0]:
                seen += os.read(p.stdout.fileno(), 4096)
        time.sleep(0.5)
        p.send_signal(signal.SIGINT)
        rest = p.communicate(timeout=30)[0]
        self.assertEqual(p.returncode, 130, seen + rest)
        self.assertIn("+early", (self.home / "p").read_text())
        self.assertEqual(self.left(), [])

    def test_work_without_a_patch_stays_on_disk(self):
        self.mock.command = "echo kept > kept.txt; mv .git/objects /home/agent/gone"
        self.assertIn("kept in the workspace", self.agent("codex", "--prompt", "x", code=125))
        (name,) = self.left()
        disk = self.store / "machines" / name
        self.assertFalse((disk / "sandbox.json").exists())
        with open(disk / "root.img", "rb") as f:
            f.seek(1024 + 0x60)
            self.assertFalse(f.read(1)[0] & 4, "the journal needs recovery")

    def test_killed_command_leaves_no_vm(self):
        self.mock.command = "sleep 300"
        p = subprocess.Popen([BOX, "machine", "codex", "--prompt", "x"], cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 30
        while not self.mock.seen and time.monotonic() < end:
            time.sleep(0.05)
        (name,) = self.left()
        p.kill()
        p.wait()
        while self.processes(name) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(self.processes(name), {})
        self.mock.command = "true"
        self.agent("codex", "--prompt", "x")
        self.assertEqual(self.left(), [])

    def test_terminal(self):
        pid, fd = pty.fork()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
            os.chdir(self.repo)
            os.execve(BOX, [str(BOX), "machine", "codex"], self.env)
        seen, end = b"", time.monotonic() + 30
        while time.monotonic() < end and not re.search(rb"OpenAI Codex", seen):
            if select.select([fd], [], [], 1)[0]:
                try:
                    part = os.read(fd, 65536)
                except OSError:
                    break
                if not part:
                    break
                seen += part
                if b"\x1b[6n" in part:
                    os.write(fd, b"\x1b[1;1R")
        os.kill(pid, signal.SIGTERM)
        while select.select([fd], [], [], 10)[0]:
            try:
                part = os.read(fd, 65536)
            except OSError:
                break
            if not part:
                break
            seen += part
        os.close(fd)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        self.assertRegex(seen.decode(errors="replace"), "OpenAI Codex")
        self.assertEqual(code, 130, seen[-500:])

    def test_eight_at_once(self):
        self.mock.command = "hostname > who.txt; sleep 1"
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: self.agent("codex", "--cpus", "2", "--memory", "2048", "--prompt", "x", "--patch", str(self.home / f"{i}.patch")), range(8)))
        names = {re.search(r"\+(codex-\w+)", (self.home / f"{i}.patch").read_text()).group(1) for i in range(8)}
        self.assertEqual(len(names), 8)
        self.assertEqual(self.left(), [])


if __name__ == "__main__":
    smoke.main()
