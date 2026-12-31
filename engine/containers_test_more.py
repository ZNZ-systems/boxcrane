"""More tests for containers_test.py, which has them as part of its class: images, restarts, logs, events, numbers, files,
limits, and what is left when the VM ends at any moment."""
import base64
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import signal
import socket
import subprocess
import tarfile
import tempfile
import threading
import time

ALPINE, UBUNTU = "alpine:3.21", "ubuntu:24.04"

# A registry that wants to know who asks, takes images, and counts what it is asked for. At localhost:5997: names below
# basic/ want a password with each request, all others a token. The password is "p@ss\"word". A token for short/ is good for
# two layers. busy/ has no time for anybody, and the layers of moved/ are at another address.
PRIVATE_REGISTRY = r"""
import base64, hashlib, http.server, json, os, re, sys, threading
blobs, manifests, uploads, seen, spent = {}, {}, {}, [], {}
def digest(b): return "sha256:" + hashlib.sha256(b).hexdigest()
WHO = "Basic " + base64.b64encode(b'me:p@ss"word').decode()
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def reply(self, code, body=b"", **head):
        self.send_response(code)
        for k, v in head.items(): self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)
    def any(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)); path, _, query = self.path.partition("?"); who = self.headers.get("Authorization", ""); seen.append(f"{self.command} {self.path}")
        if path == "/seen": return self.reply(200, json.dumps(seen).encode())
        if path.startswith("/plain/"): return self.reply(200, blobs[path[7:]])
        if path.startswith("/v2/busy/token/"): return self.reply(401, WWW_Authenticate='Bearer realm="http://localhost:5997/v2/busy/x",service="a b"')
        if path.startswith("/v2/busy/config/") and "manifests" in path: return self.reply(200, json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json", "config": {"digest": digest(b"x")}, "layers": []}).encode())
        if path.startswith("/v2/busy/"): return self.reply(429, b'{"errors":[{"code":"TOOMANYREQUESTS","message":"You have had enough for today"}]}', Retry_After="30")
        if path == "/token":
            form = body.decode()
            if who != WHO and "refresh_token=long-token" not in form: return self.reply(401)
            return self.reply(200, json.dumps({"token": f"t0k{len(seen)}" + ("push" if "push" in query + form else "")}).encode())
        if path.startswith("/v2/basic/"):
            if who != WHO: return self.reply(401, WWW_Authenticate='Basic realm="x"')
        elif not who.startswith("Bearer t0k") or self.command in ("POST", "PUT") and "push" not in who:
            return self.reply(401, WWW_Authenticate='Bearer realm="http://localhost:5997/token",service="a b"')
        if path == "/v2/": return self.reply(200)
        kind, name = path.split("/")[-2:]
        if path.startswith("/v2/short/") and kind == "blobs" and self.command == "GET":
            spent[who] = spent.get(who, 0) + 1
            if spent[who] > 3: return self.reply(401, WWW_Authenticate='Bearer realm="http://localhost:5997/token",service="a b"')
        if path.startswith("/v2/moved/") and kind == "blobs" and self.command == "GET": return self.reply(302, Location=f"http://127.0.0.1:5997/plain/{name}")
        if kind == "manifests":
            if self.command == "PUT":
                m = json.loads(body)
                if any(x["digest"] not in blobs for x in [m["config"], *m["layers"]]): return self.reply(400, b"it lacks a part")
                manifests[path] = manifests[path.rsplit("/", 1)[0] + "/" + digest(body)] = body; return self.reply(201)
            found = manifests.get(path)
        elif self.command == "POST": uploads[len(uploads)] = 1; return self.reply(202, Location=f"{path}{len(uploads)}?state=x")
        elif self.command == "PUT":
            want = re.search("digest=(sha256:[0-9a-f]+)", query)[1]
            if digest(body) != want: return self.reply(400, b"another checksum")
            blobs[want] = body; return self.reply(201)
        else: found = blobs.get(name)
        self.reply(200 if found else 404, found or b"")
    do_GET = do_PUT = do_POST = do_HEAD = any
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer.handle_error = lambda *a: None
http.server.ThreadingHTTPServer.request_queue_size = 64
s = http.server.ThreadingHTTPServer(("127.0.0.1", 5997), Handler); print("ready", flush=True); s.serve_forever()
"""


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def tar_of(*entries):
    """Each is (name, content or None for a folder) or a TarInfo with its content."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, data in entries:
            i = name if isinstance(name, tarfile.TarInfo) else tarfile.TarInfo(name)
            if data is None and not isinstance(name, tarfile.TarInfo):
                i.type, i.mode = tarfile.DIRTYPE, 0o755
            elif data is not None:
                i.size = len(data)
                i.mode = 0o755
            t.addfile(i, io.BytesIO(data) if data is not None else None)
    return out.getvalue()


def odd(name, kind, target="", **more):
    i = tarfile.TarInfo(name)
    i.type, i.linkname = kind, target
    for k, v in more.items():
        setattr(i, k, v)
    return i, None


def zstd_of(data):
    """A frame of zstd whose blocks are not packed, which is all that Python can do by itself."""
    out = bytearray(b"\x28\xb5\x2f\xfd\x00\x58")
    pieces = [data[k:k + 65536] for k in range(0, len(data), 65536)] or [b""]
    for k, piece in enumerate(pieces):
        out += (len(piece) << 3 | (k == len(pieces) - 1)).to_bytes(3, "little") + piece
    return bytes(out)


def archive_of(tags, layers, config=None, **more):
    """An archive as `docker save` made it before it had the format of the OCI."""
    config = json.dumps({"architecture": "arm64", "os": "linux", "config": {}, "rootfs": {"type": "layers", "diff_ids": [digest(x) for x in layers]}, **(config or {})}).encode()
    name = digest(config)[7:] + ".json"
    listed = [{"Config": name, "RepoTags": tags, "Layers": [f"{k}/layer.tar" for k in range(len(layers))], **more}]
    return tar_of(("manifest.json", json.dumps(listed).encode()), (name, config), *[(f"{k}/layer.tar", x) for k, x in enumerate(layers)])


class More:
    STORE = "/var/lib/boxcrane/docker"

    # ---- Images

    def image(self, name, *entries, changes=()):
        """An image with these files, and with /busybox."""
        self.addCleanup(self.run_docker, "rmi", "-f", name)
        options = [x for c in changes for x in ("--change", c)]
        return self.docker("import", *options, "-", name, data=tar_of(("busybox", self.busybox()), *entries)).strip()

    def busybox(self):
        if not hasattr(More, "_busybox"):
            More._busybox = subprocess.run([*self.machine_command("exec"), "--", "sudo", "cat", "/opt/boxcrane/busybox"], env=self.env, capture_output=True, check=True).stdout
        return More._busybox

    def layers_of(self, image):
        return json.loads(self.docker("inspect", image))[0]["RootFS"]["Layers"]

    @contextlib.contextmanager
    def private_registry(self):
        self.guest("cat > /tmp/private.py", data=PRIVATE_REGISTRY.encode())
        p = subprocess.Popen([*self.machine_command("exec"), "--", "sudo", "python3", "/tmp/private.py"], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        try:
            self.assertEqual(p.stdout.readline(), b"ready\n")
            yield "localhost:5997/"
        finally:
            self.guest("pkill -f /tmp/[p]rivate.py || true")
            p.wait()
            p.stdout.close()

    def test_a_private_registry(self):
        """Login, push and pull, with a token and with a password. Without them nothing."""
        self.image("mine", ("name", b"mine"))
        before = self.layers_of("mine")
        with self.private_registry() as at:
            for path in ("team/app", "basic/app"):
                self.docker("tag", "mine", at + path)
                p = self.run_docker("push", at + path)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(b"denied", p.stderr + p.stdout)
            p = self.run_docker("login", "-u", "me", "--password-stdin", "localhost:5997", data=b"wrong")
            self.assertIn(b"incorrect username or password", p.stderr)
            self.docker("login", "-u", "me", "--password-stdin", "localhost:5997", data=b'p@ss"word')
            self.addCleanup(self.run_docker, "logout", "localhost:5997")
            for path in ("team/app", "basic/app"):
                out = self.docker("push", at + path)
                self.assertRegex(out, "latest: digest: sha256:[0-9a-f]{64} size: ")
                known = re.search("digest: (sha256:[0-9a-f]+)", out)[1]
                self.docker("rmi", at + path)
                self.assertIn("Downloaded newer image" if path == "nothing" else "Status:", self.docker("pull", at + path))
                self.assertEqual(self.layers_of(at + path), before)
                # By its checksum, too, and it says so.
                self.assertIn(f"{at}{path}@{known}", self.docker("inspect", "-f", "{{.RepoDigests}}", at + path))
                self.docker("pull", f"{at}{path}@{known}")
                self.assertEqual(self.docker("run", "--rm", f"{at}{path}@{known}", "/busybox", "cat", "/name"), "mine")
            # All of it once more, with nothing here.
            for name in ("mine", at + "team/app", at + "basic/app", f"{at}team/app@{known}"):
                self.run_docker("rmi", "-f", name)
            self.docker("pull", at + "team/app")
            self.assertEqual(self.docker("run", "--rm", at + "team/app", "/busybox", "cat", "/name"), "mine")
            self.assertEqual(self.layers_of(at + "team/app"), before)
            # Rights that end while the layers are on their way.
            self.docker("load", data=archive_of([at + "short/app"], [tar_of(("busybox", self.busybox())), *[tar_of((f"part{k}", os.urandom(100_000))) for k in range(7)]]))
            self.docker("push", at + "short/app")
            self.docker("rmi", at + "short/app")
            self.docker("pull", at + "short/app")
            self.assertEqual(self.docker("run", "--rm", at + "short/app", "/busybox", "ls", "/part6"), "/part6\n")
            self.docker("rmi", at + "short/app")
            # A token for longer, as some registries give instead of the password.
            word = base64.urlsafe_b64encode(json.dumps({"identitytoken": "long-token"}).encode()).decode()
            c = subprocess.run(["curl", "-s", "--unix-socket", self.socket, "-X", "POST", "-H", f"X-Registry-Auth: {word}", f"http://d/images/create?fromImage={at}team/app&tag=latest"], capture_output=True, text=True)
            self.assertIn("Status: ", c.stdout)
            # Nobody in the workspace can read the password in the arguments of a program, or in a file later.
            self.assertEqual(self.guest(f"grep -rlF 'p@ss' {self.STORE} /var/log/boxcrane-docker.log /tmp 2>/dev/null | grep -v private.py || true"), "")
        self.run_docker("rmi", "-f", at + "team/app")

    def test_how_layers_are_packed(self):
        """gzip, zstd and not at all. The same content is there once, however it came."""
        files = tar_of(("busybox", self.busybox()), ("name", b"packed"))
        ids = []
        for k, how in enumerate((lambda b: b, lambda b: __import__("gzip").compress(b, 1), lambda b: __import__("gzip").compress(b[:1000]) + __import__("gzip").compress(b[1000:]), zstd_of)):
            self.addCleanup(self.run_docker, "rmi", "-f", f"packed{k}")
            self.docker("import", "-", f"packed{k}", data=how(files))
            self.assertEqual(self.docker("run", "--rm", f"packed{k}", "/busybox", "cat", "/name"), "packed")
            ids.append(self.layers_of(f"packed{k}"))
        self.assertEqual(ids, [[digest(files)]] * 4)
        self.assertEqual(self.guest(f"ls {self.STORE}/layers | grep -c {digest(files)[7:31]}"), "1\n")
        # Really packed, by a program that others use. On macOS it fills up its last block with zeros.
        with tempfile.TemporaryDirectory() as d:
            Path(d, "words").write_bytes(b"many words " * 300_000)
            Path(d, "busybox").write_bytes(self.busybox())
            os.chmod(Path(d, "busybox"), 0o755)
            packed = subprocess.run(["tar", "--zstd", "-cf", "-", "-C", d, "words", "busybox"], capture_output=True, check=True).stdout
        self.assertEqual(packed[:4], b"\x28\xb5\x2f\xfd")
        self.addCleanup(self.run_docker, "rmi", "-f", "really")
        self.docker("import", "-", "really", data=packed)
        self.assertEqual(self.docker("run", "--rm", "really", "/busybox", "sha256sum", "/words").split()[0], hashlib.sha256(b"many words " * 300_000).hexdigest())

    def test_save_and_load(self):
        """What comes out is what went in, byte for byte, and what is damaged does not come in."""
        self.docker("tag", ALPINE, "copy:1")
        self.addCleanup(self.run_docker, "rmi", "-f", "copy:1")
        self.image("other", ("name", b"other"))
        before = {x: (self.docker("inspect", "-f", "{{.Id}}", x), self.layers_of(x)) for x in (ALPINE, "copy:1", "other")}
        p = self.run_docker("save", ALPINE, "copy:1", "other")
        self.assertEqual(p.returncode, 0, p.stderr)
        parts = {}
        with tarfile.open(fileobj=io.BytesIO(p.stdout)) as t:
            for m in t:
                if m.isfile():
                    self.assertNotIn(m.name, parts)
                    parts[m.name] = t.extractfile(m).read()
        for name, data in parts.items():
            if name.startswith("blobs/"):
                self.assertEqual(name.split("/")[-1], digest(data)[7:])
        self.assertEqual({x for m in json.loads(parts["manifest.json"]) for x in m["RepoTags"]}, {ALPINE, "copy:1", "other:latest"})
        self.assertIn("oci-layout", parts)
        self.docker("rmi", "-f", "copy:1", "other")
        out = self.docker("load", data=p.stdout)
        for name in ("copy:1", "other:latest", ALPINE):
            self.assertIn(f"Loaded image: {name}", out)
        for name, was in before.items():
            self.assertEqual((self.docker("inspect", "-f", "{{.Id}}", name), self.layers_of(name)), was)
        self.assertEqual(self.docker("run", "--rm", "other", "/busybox", "cat", "/name"), "other")
        # Only in the format of the OCI, packed as a whole.
        self.docker("rmi", "-f", "other")
        self.docker("load", data=__import__("gzip").compress(tar_of(*[(k, v) for k, v in parts.items() if k != "manifest.json"]), 1))
        self.assertEqual(self.docker("run", "--rm", "other", "/busybox", "cat", "/name"), "other")
        # As older versions of Docker made it.
        self.docker("load", data=archive_of(["old:1"], [tar_of(("busybox", self.busybox())), tar_of(("name", b"old"))]))
        self.addCleanup(self.run_docker, "rmi", "-f", "old:1")
        self.assertEqual(self.docker("run", "--rm", "old:1", "/busybox", "cat", "/name"), "old")
        store = self.at_rest()
        for bad, why in ((p.stdout[:len(p.stdout) // 2], "too early|middle"), (b"nonsense" * 1000, "no tar"), (tar_of(("a", b"b")), "no archive of images"), (archive_of(["x"], [tar_of(("n", b"1"))], {"rootfs": {"diff_ids": [digest(b"")]}}), "match"),
                         (archive_of(["x"], [tar_of(("n", b"1"))], {"architecture": "amd64"}), "amd64"), (archive_of(["../x"], [tar_of(("n", b"1"))]), "reference"), (tar_of(("manifest.json", b"[")), "cannot be read"), (b"", "no archive")):
            q = self.run_docker("load", data=bad)
            self.assertNotEqual(q.returncode, 0, why)
            self.assertRegex((q.stderr + q.stdout).decode(), why)
        self.settled(store)

    def at_rest(self):
        """What is stored, once nothing that somebody has removed before is still being deleted."""
        self.until(lambda: self.stored()[2] == "0")
        return self.stored()

    def settled(self, store):
        """Waits until nothing of what has failed is left."""
        for _ in range(60):
            if self.stored() == store:
                return
            time.sleep(.05)
        self.assertEqual(self.stored(), store)

    def test_what_layers_delete(self):
        base = tar_of(("busybox", self.busybox()), ("a", None), ("a/old", b"1"), ("a/gone", b"2"), ("b", None), ("b/below", b"3"), ("b/deep", None), ("b/deep/x", b"4"), ("c", b"5"), ("turns", b"file"))
        # The folder b is hidden before and after what it gets anew. A folder takes the place of a file, and a file that of a folder.
        top = tar_of(("a/.wh.gone", b""), ("b", None), ("b/new", b"6"), ("b/.wh..wh..opq", b""), ("b/newer", b"7"), (".wh.c", b""), ("turns", None), ("turns/in", b"8"))
        last = tar_of((".wh.a", b""), ("a", None), ("a/again", b"9"))
        self.addCleanup(self.run_docker, "rmi", "-f", "two:1", "three:1")
        self.docker("load", data=archive_of(["two:1"], [base, top]))
        self.docker("load", data=archive_of(["three:1"], [base, top, last]))
        look = ("/busybox", "find", "/a", "/b", "/c", "/turns", "-type", "f")
        self.assertEqual(sorted(self.docker("run", "--rm", "two:1", *look, code=1).split()), ["/a/old", "/b/new", "/b/newer", "/turns/in"])
        self.assertEqual(sorted(self.docker("run", "--rm", "three:1", *look, code=1).split()), ["/a/again", "/b/new", "/b/newer", "/turns/in"])
        # The same once more, by way of an archive of our own.
        p = self.run_docker("save", "three:1")
        self.docker("rmi", "-f", "two:1", "three:1")
        self.docker("load", data=p.stdout)
        self.assertEqual(sorted(self.docker("run", "--rm", "three:1", *look, code=1).split()), ["/a/again", "/b/new", "/b/newer", "/turns/in"])

    def test_commit(self):
        """A container becomes an image: what is new, changed, linked and deleted, with owners, modes and rights."""
        c = self.docker("run", "-d", "--name", "work", "-e", "A=1", "-w", "/srv", UBUNTU, "sh", "-c", """
echo new >/srv/file; chown 12:34 /srv/file; chmod 4750 /srv/file; ln /srv/file /srv/hard; ln -s ../etc/hostname /srv/soft; mkfifo /srv/pipe; rm /etc/issue; rm -r /etc/apt
mkdir /etc/apt; echo mine >/etc/apt/only; cp /usr/bin/id /srv/id; setcap cap_net_raw+ep /srv/id 2>/dev/null; touch -d 2001-02-03T04:05:06 /srv/file; echo ready; sleep 999""").strip()
        self.addCleanup(self.run_docker, "rm", "-f", "work")
        self.until(lambda: "ready" in self.docker("logs", c))
        self.addCleanup(self.run_docker, "rmi", "-f", "made:1", "made:2")
        self.docker("commit", "-a", "somebody", "-m", "a note", "-c", "CMD [\"cat\", \"/srv/file\"]", "-c", "ENV B=2", "work", "made:1")
        self.assertEqual(self.docker("run", "--rm", "made:1"), "new\n")
        look = "stat -c '%a %u:%g %h %Y' /srv/file; readlink /srv/soft; stat -c %F /srv/pipe; ls /etc/issue 2>&1; ls /etc/apt; echo $A$B; pwd"
        self.assertEqual(self.docker("run", "--rm", "made:1", "sh", "-c", look).splitlines(), ["4750 12:34 2 981173106", "../etc/hostname", "fifo", "ls: cannot access '/etc/issue': No such file or directory", "only", "12", "/srv"])
        i = json.loads(self.docker("inspect", "made:1"))[0]
        self.assertEqual((i["Author"], i["Comment"], len(i["RootFS"]["Layers"])), ("somebody", "a note", len(self.layers_of(UBUNTU)) + 1))
        # The container goes on, and has not noticed. One that has ended can become an image as well.
        self.assertEqual(self.docker("inspect", "-f", "{{.State.Status}}", "work"), "running\n")
        self.docker("stop", "-t", "0", "work")
        self.docker("commit", "work", "made:2")
        self.assertEqual(self.layers_of("made:2")[:-1], self.layers_of(UBUNTU))
        self.assertIn("a note", self.docker("history", "made:1"))
        # An image that others are made of.
        p = self.run_docker("save", "made:1")
        self.docker("rmi", "-f", "made:1", "made:2")
        self.docker("load", data=p.stdout)
        self.assertEqual(self.docker("run", "--rm", "made:1"), "new\n")

    def test_names_of_images(self):
        # What a run that was cut off has left in a HOME that is kept.
        self.docker("image", "prune", "-f")
        self.image("first", ("name", b"first"), changes=["LABEL kind=test", "CMD [\"/busybox\", \"cat\", \"/name\"]"])
        self.assertEqual(self.docker("run", "--rm", "first"), "first")
        self.docker("tag", "first", "me/second:v1")
        self.docker("tag", "first", "Bad", code=1)
        self.docker("tag", "nobody", "x", code=1)
        names = lambda *f: sorted(self.docker("images", "--format", "{{.Repository}}:{{.Tag}}", *f).split())
        self.assertEqual(names("--filter", "label=kind=test"), ["first:latest", "me/second:v1"])
        self.assertEqual(names("me/second"), ["me/second:v1"])
        self.assertEqual(names("--filter", "reference=me/*"), ["me/second:v1"])
        self.assertNotIn(ALPINE, names("--filter", f"since={ALPINE}"))
        i = self.docker("images", "-q", "first").strip()
        self.assertIn("must be forced", self.run_docker("rmi", i).stderr.decode())
        self.docker("rmi", "first")
        self.assertEqual(self.docker("run", "--rm", "me/second:v1"), "first")
        c = self.docker("create", "me/second:v1").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.assertIn("is using its image", self.run_docker("rmi", "me/second:v1").stderr.decode())
        self.assertIn("Deleted: sha256:", self.docker("rmi", "-f", "me/second:v1"))
        # The image is gone, but its container still works, and its layer goes with that.
        self.assertEqual(names("--filter", "label=kind=test"), [])
        self.assertEqual(self.docker("start", "-a", c), "first")
        store = self.at_rest()
        self.docker("rm", c)
        self.assertEqual(int(self.at_rest()[0]), int(store[0]) - 1)
        # One that has lost its name to another one stays until somebody clears up.
        self.image("first", ("name", b"one"))
        self.image("first", ("name", b"two"))
        self.assertEqual(names("--filter", "dangling=true"), ["<none>:<none>"])
        self.assertIn("deleted: sha256:", self.docker("image", "prune", "-f"))
        self.assertEqual(names("--filter", "dangling=true"), [])
        self.docker("rmi", "first")

    # ---- Archives of people who mean harm

    HOSTILE = (
        ("up", [("../../../../tmp/evil/up", b"x")]), ("absolute", [("/tmp/evil/absolute", b"x")]), ("dots inside", [("a/../../../../tmp/evil/dots", b"x")]),
        ("through a link", [odd("way", tarfile.SYMTYPE, "/tmp/evil"), ("way/link", b"x")]), ("through a link up", [odd("way", tarfile.SYMTYPE, "../../../../../../tmp/evil"), ("way/up", b"x")]),
        ("over a link", [odd("file", tarfile.SYMTYPE, "/tmp/evil/over"), ("file", b"x")]), ("links to links", [("d", None), odd("d/a", tarfile.SYMTYPE, ".."), odd("b", tarfile.SYMTYPE, "d/a/../../../tmp/evil"), ("b/x", b"x")]),
        ("hard link out", [odd("h", tarfile.LNKTYPE, "../../../../etc/shadow")]), ("hard link by a link", [odd("e", tarfile.SYMTYPE, "/etc"), odd("h", tarfile.LNKTYPE, "e/shadow")]),
        ("hard link to a link, then written", [odd("l", tarfile.SYMTYPE, "/tmp/evil/hard"), odd("h", tarfile.LNKTYPE, "l"), ("h", b"x")]),
        ("disk", [odd("disk", tarfile.BLKTYPE, devmajor=254, devminor=0)]), ("memory", [odd("mem", tarfile.CHRTYPE, devmajor=1, devminor=1)]),
        ("proc", [odd("p", tarfile.SYMTYPE, "/proc/1/root/tmp/evil"), ("p/x", b"x")]), ("folder that becomes a link", [("d", None), odd("d", tarfile.SYMTYPE, "/tmp/evil"), ("d/x", b"x")]),
        ("deletes above", [("../../.wh.etc", b"")]), ("deletes nothing", [("a/.wh.", b"")]), ("deletes itself", [("a/.wh..", b"")]), ("deletes its folder", [("a/.wh...", b"")]),
        ("zero", [odd("a", tarfile.REGTYPE, pax_headers={"path": "a\0b"})]), ("long", [("x/" * 3000, None)]), ("deep", [("d/" * 2000 + "f", b"x")]),
    )

    def outside(self):
        """What must stay as it is, whatever comes in."""
        return self.guest("mkdir -p /tmp/evil; find /tmp/evil | sort; stat -c '%a %u %g %h %s %Y' /etc /etc/shadow /etc/passwd /dev/vda /tmp /var/lib/boxcrane; sha256sum /etc/shadow; ls /")

    def test_hostile_archives(self):
        """By import, load, pull and cp, into a container that runs and one that does not. Nothing of them leaves its place, and no device is ever made."""
        self.guest("mkdir -p /srv/target")
        before, store = self.outside(), self.at_rest()
        c = self.container("--name", "target", "-v", "/srv/target:/mounted")
        stopped = self.docker("create", "--name", "asleep", ALPINE, "true").strip()
        self.addCleanup(self.run_docker, "rm", "-f", stopped)
        for name, entries in self.HOSTILE:
            data = tar_of(("busybox", self.busybox()), *entries)
            self.run_docker("import", "-", "evil:1", data=data)
            self.run_docker("load", data=archive_of(["evil:2"], [tar_of(("busybox", self.busybox())), tar_of(*entries)]))
            self.run_docker("load", data=tar_of(*entries))
            for box in (c, stopped):
                self.run_docker("cp", "-", f"{box}:/tmp", data=tar_of(*entries))
            for image in ("evil:1", "evil:2"):
                if self.docker("images", "-q", image).strip():
                    out = self.run_docker("run", "--rm", image, "/busybox", "find", "/", "-xdev", "(", "-type", "b", "-o", "-type", "c", ")").stdout
                    self.assertEqual(out, b"", name)
                    self.docker("rmi", "-f", image)
            self.assertEqual(self.outside(), before, name)
        self.docker("rm", "-f", c, stopped)
        self.settled(store)
        self.docker("run", "--rm", ALPINE, "true")

    def test_links_in_a_list_of_images(self):
        """An archive can name its parts by links. They lead nowhere but into the archive."""
        store = self.at_rest()
        secret = self.guest("sha256sum /etc/shadow").split()[0]
        config = json.dumps({"rootfs": {"diff_ids": ["sha256:" + secret]}}).encode()
        for target in ("/etc/shadow", "../../../../../../../../etc/shadow"):
            data = tar_of(("manifest.json", json.dumps([{"Config": "c.json", "RepoTags": ["evil:3"], "Layers": ["layer"]}]).encode()), ("c.json", config), odd("layer", tarfile.SYMTYPE, target))
            self.assertIn(b"lacks layer", self.run_docker("load", data=data).stderr)
            data = tar_of(("manifest.json", json.dumps([{"Config": target, "RepoTags": ["evil:3"], "Layers": []}]).encode()))
            self.assertNotEqual(self.run_docker("load", data=data).returncode, 0)
        self.settled(store)

    # ---- Restarts

    def until(self, what, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if what():
                return
            time.sleep(.02)
        self.fail(f"not within {seconds} s")

    def clock(self):
        """The time in the workspace. The Mac's can be another one."""
        return float(self.guest("date +%s.%N"))

    def state(self, c, what="{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}}"):
        return self.docker("inspect", "-f", what, c).strip()

    def test_restart_policies(self):
        c = self.container("--name", "tries", "--restart", "on-failure:3", command=("sh", "-c", "read -r t x </proc/uptime; echo $t >>/times; exit 7"))
        self.until(lambda: self.state(c) == "exited 3 7")
        out = subprocess.run([self.DOCKER, "cp", "tries:/times", "-"], env=self.cli, capture_output=True, check=True).stdout
        times = [float(x) for x in tarfile.open(fileobj=io.BytesIO(out)).extractfile("times").read().split()]
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertEqual(len(gaps), 3)
        for gap, least in zip(gaps, (.1, .2, .4)):
            self.assertTrue(least - .011 <= gap < least + (.5 if self.APPLE else .15), gaps)
        # Not after an end without a mistake.
        c = self.container("--restart", "on-failure", command=("true",))
        time.sleep(.5)
        self.assertEqual(self.state(c), "exited 0 0")
        for policy in ("always", "unless-stopped"):
            c = self.container("--restart", policy, command=("sh", "-c", "echo up; sleep .1"))
            self.until(lambda: int(self.state(c).split()[1]) >= 2)
            # It waits for its next start most of the time, and somebody ends that.
            self.docker("stop", c)
            count = self.state(c)
            self.assertTrue(count.startswith("exited"), count)
            time.sleep(.8)
            self.assertEqual(self.state(c), count)
            # By hand it starts again, counts anew, and then all goes on.
            self.docker("start", c)
            self.until(lambda: int(self.state(c).split()[1]) == 1)
            self.docker("rm", "-f", c)
        # Killed from inside or by Linux, it comes back. Killed by its user, it does not.
        c = self.container("--restart", "always")
        pid = self.state(c, "{{.State.Pid}}")
        self.guest(f"kill -9 {pid}")
        self.until(lambda: self.state(c).startswith("running 1") and self.state(c, "{{.State.Pid}}") != pid)
        self.docker("kill", c)
        time.sleep(.5)
        self.assertEqual(self.state(c), "exited 1 137")
        for args in (("--rm", "--restart", "always"), ("--restart", "sometimes"), ("--restart", "always:3")):
            self.assertNotEqual(self.run_docker("run", *args, ALPINE, "true").returncode, 0, args)

    def test_an_engine_that_ends_right_after_a_start(self):
        """Once a client has heard that a container that is kept runs, it goes on, whatever happens to the engine."""
        out = self.guest(f"""
for i in $(seq 12); do
  c=$(docker run -d {ALPINE} sleep 999); pkill -KILL -x boxcrane-docker
  until docker version >/dev/null 2>&1; do sleep .02; done
  docker inspect -f '{{{{.State.Status}}}} {{{{.State.ExitCode}}}}' $c; docker rm -f $c >/dev/null
done""")
        self.assertEqual(out.splitlines(), ["running 0"] * 12)

    def test_a_commit_that_the_engine_does_not_survive(self):
        """The container stands still for a commit, but not for ever. One that its user has paused stays so."""
        self.addCleanup(self.run_docker, "rmi", "-f", "never:1")
        c = self.container("--name", "moves", image=UBUNTU, command=("sh", "-c", "head -c 300000000 /dev/urandom >/big; echo ready; while :; do echo x; sleep .02; done"))
        self.until(lambda: "ready" in self.docker("logs", "--tail", "1000", c), 20)
        p = subprocess.Popen([self.DOCKER, "commit", c, "never:1"], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.until(lambda: self.guest(f"cat /sys/fs/cgroup/docker/{c}/cgroup.freeze") == "1\n")
        self.end("docker")
        p.wait(10)
        self.assertEqual(self.state(c, "{{.State.Status}}"), "running")
        n = len(self.docker("logs", c))
        self.until(lambda: len(self.docker("logs", c)) > n)

    def test_a_storm_of_restarts(self):
        """Many containers that end at once again and again neither hold anybody up nor leave anything behind."""
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(1)
        before = self.left()
        all = [self.docker("run", "-d", "--restart", "always", "--network", ("none", "bridge")[k % 2], ALPINE, "false").strip() for k in range(16)]
        for c in all:
            self.addCleanup(self.run_docker, "rm", "-f", c)
        longest = 0
        for _ in range(25):
            t = time.time()
            self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "here"), "here\n")
            longest = max(longest, time.time() - t)
            time.sleep(.05)
        self.assertLess(longest, .5)
        # They wait longer each time.
        self.assertLess(max(int(self.state(c, "{{.RestartCount}}")) for c in all), 9)
        self.docker("rm", "-f", *all)
        for _ in range(60):
            time.sleep(.1)
            after = self.left()
            if all_within(after, before):
                return
        self.fail(f"before {before}, after {after}")

    def test_containers_come_back_with_the_engine(self):
        """If the engine ends while a container waits for its next start, or while one ends that shall come back."""
        c = self.container("--name", "waits-long", "--restart", "always", command=("false",))
        self.until(lambda: int(self.state(c).split()[1]) >= 4)
        self.end("docker")
        count = int(self.state(c).split()[1])
        self.until(lambda: int(self.state(c).split()[1]) > count)
        self.docker("stop", c)
        self.end("docker")
        time.sleep(.5)
        self.assertTrue(self.state(c).startswith("exited"))
        c = self.container("--name", "comes-back", "--restart", "unless-stopped")
        self.end("keeper")
        self.until(lambda: self.state(c).startswith("running"))

    # ---- With the workspace. What test_docker_stop and others in machine_test.py say about Docker's own engine

    def rest(self):
        time.sleep(.5)  # the Mac may hold the disk a moment longer

    def test_docker_stop(self):
        guest = "guest"
        self.addCleanup(self.run_docker, "rmi", "-f", guest)
        self.docker("import", "-", guest, data=tar_of(("usr", None), odd("bin", tarfile.SYMTYPE, "usr/bin"), odd("lib", tarfile.SYMTYPE, "usr/lib")))
        self.guest("mkdir -p /srv/data; rm -f /srv/data/log")
        names = ("plain", "once", "init", "saves")
        self.addCleanup(self.run_docker, "rm", "-f", *names)

        def run(name, *args):
            self.docker("run", "-d", "--network", "none", "-v", "/usr:/usr:ro", "--name", name, *args)

        run("plain", "--restart", "always", guest, "/usr/local/bin/node", "-e", "setInterval(() => {}, 1000)")
        run("once", guest, "/usr/local/bin/node", "-e", 'process.once("SIGTERM", () => setTimeout(() => process.exit(3), 1000)); setInterval(() => {}, 1000)')
        run("init", "--init", guest, "sh", "-c", 'trap "sleep 1; exit 4" TERM; while :; do sleep .1; done')
        run("saves", "--restart", "unless-stopped", "-v", "/srv/data:/data", guest, "sh", "-c", 'trap "sleep 1; echo saved >> /data/log; exit 0" TERM; while :; do sleep .1; done')
        containers = lambda: self.docker("inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", *names).splitlines()

        self.addCleanup(self.machine, "start", check=False)

        def stop():
            began = time.monotonic()
            self.machine("stop")  # fails if the disk could not be made read-only
            took = time.monotonic() - began
            self.rest()
            return took

        time.sleep(1)
        self.assertLess(stop(), 4)
        self.start()
        self.assertEqual(containers(), ["true 0", "false 3", "false 4", "true 0"])
        self.assertEqual(self.guest("cat /srv/data/log"), "saved\n")
        # Without the engine, its keeper starts another one, which does the same.
        self.guest("pkill -KILL -x boxcrane-docker")
        self.assertLess(stop(), 6)
        self.start()
        self.assertEqual(containers()[::3], ["true 0", "true 0"])
        self.assertEqual(self.guest("cat /srv/data/log"), "saved\nsaved\n")
        # What was stopped by hand stays away with "unless-stopped", and "always" means always.
        self.docker("stop", "plain", "saves")
        self.assertLess(stop(), 4)
        self.start()
        self.assertEqual([x.split()[0] for x in containers()[::3]], ["true", "false"])
        self.assertEqual(self.docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", *names).split(), ["always", "no", "no", "unless-stopped"])

    def test_docker_starts_when_used(self):
        """Here the engine is always there, so its first clients do not wait."""
        self.assertEqual(self.guest("stat -c '%F %U %G %a' /run/docker.sock"), "socket root docker 660\n")
        self.addCleanup(self.run_docker, "rm", "-f", "web")
        self.docker("run", "-d", "--init", "--network", "none", "--name", "web", ALPINE, "sleep", "1000")
        self.machine("stop")
        self.rest()
        self.start()
        # Many first clients at once, straight to the socket and as impatient as Go.
        self.assertEqual(self.guest("python3 -", data=b"""
import socket
clients = [socket.socket(socket.AF_UNIX) for _ in range(200)]
for c in clients:
    c.setblocking(False)
    c.connect("/run/docker.sock")
    c.send(b"GET /_ping HTTP/1.0\\r\\n\\r\\n")
for c in clients:
    c.settimeout(30)
print({c.recv(12) for c in clients})
"""), "{b'HTTP/1.1 200'}\n")
        self.assertEqual(self.guest("pgrep -fxc 'sleep 1000' || true"), "0\n")
        self.docker("update", "--restart", "on-failure", "web")
        self.docker("start", "web")
        self.machine("stop")
        self.rest()
        self.start()
        self.assertEqual(self.guest("pgrep -fxc 'sleep 1000'"), "1\n")
        self.assertTrue(self.guest("cat /proc/$(pgrep -fxo 'sleep 1000')/cgroup").startswith("0::/docker/"))
        self.guest("pkill -KILL -x boxcrane-docker")
        self.answers()
        self.assertEqual(self.guest("docker ps -a --format '{{.Names}}'"), "web\n")
        self.docker("rm", "-f", "web")
        # Stopped in the middle of a start.
        for wait in (0, .05, .1):
            self.machine("stop")
            self.rest()
            self.start()
            client = subprocess.Popen([*self.machine_command("exec"), "--", "docker", "ps"], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(wait)
            self.machine("stop")
            client.wait(timeout=10)
            self.rest()
            self.start()

    def test_what_containers_are_told_at_the_start_of_the_workspace(self):
        """One that starts with it has the DNS servers of now, and the network works soon."""
        self.guest("mkdir -p /srv/told; rm -f /srv/told/*")
        self.container("--name", "early", "--restart", "always", "-v", "/srv/told:/told", command=("sh", "-c", "cat /etc/resolv.conf >/told/dns; until wget -qO /dev/null -T 3 http://example.com; do sleep .1; done; echo yes >/told/online; exec sleep 9999"))
        self.until(lambda: "online" in self.guest("ls /srv/told"))
        self.guest("rm -f /srv/told/*; echo 'nameserver 192.0.2.1' >/etc/resolv.conf")
        self.machine("stop")
        self.rest()
        self.start()
        self.assertEqual(self.state("early", "{{.State.Status}}"), "running")
        self.until(lambda: "online" in self.guest("ls /srv/told"), 20)
        self.assertEqual(self.guest("cat /srv/told/dns"), self.guest("cat /etc/resolv.conf"))

    def test_who_hears_the_signal(self):
        """A program that waits for it, as tini does, is not killed at once. One that never hears it is, however many threads it has, and
        also if it gives the signal to itself once more, as Node does."""
        self.guest("mkdir -p /srv/data")
        for name, args, code in (("init", ("--init", ALPINE, "sh", "-c", "trap 'sleep .3; exit 4' TERM; while :; do sleep .05; done"), 4),
                                 ("waits", ("-v", "/usr:/usr:ro", UBUNTU, "python3", "-c", "import signal,sys; signal.pthread_sigmask(signal.SIG_BLOCK, [15]); signal.sigwait([15]); sys.exit(9)"), 9),
                                 ("sends it once more", ("-v", "/usr:/usr:ro", UBUNTU, "/usr/local/bin/node", "-e", "setInterval(() => {}, 1000)"), 137),
                                 ("ends in its own time", ("-v", "/usr:/usr:ro", UBUNTU, "/usr/local/bin/node", "-e", "process.once('SIGTERM', () => setTimeout(() => process.exit(3), 1000)); setInterval(() => {}, 1000)"), 3),
                                 ("threads", ("-v", "/usr:/usr:ro", UBUNTU, "python3", "-c", "import threading,time; [threading.Thread(target=time.sleep, args=(999,)).start() for _ in range(3)]; time.sleep(999)"), 137)):
            c = self.docker("run", "-d", *args).strip()
            self.addCleanup(self.run_docker, "rm", "-f", c)
            time.sleep(.5)
            t = time.time()
            self.docker("stop", c)
            self.assertLess(time.time() - t, 2, name)
            self.assertEqual(self.state(c, "{{.State.ExitCode}}"), str(code), name)

    # ---- Logs

    def test_parts_of_a_log(self):
        c = self.container(command=("sh", "-c", "for i in 1 2 3 4 5 6; do echo out $i; echo err $i >&2; sleep .25; done; printf 'no end'; sleep 999"))
        self.until(lambda: "no end" in self.docker("logs", c))
        lines = self.docker("logs", "-t", c).splitlines()
        self.assertEqual(len(lines), 7)
        times = [x.split(" ", 1)[0] for x in lines]
        for t in times:
            self.assertRegex(t, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{9}Z$")
        self.assertEqual(times, sorted(times))
        self.assertEqual([x.split(" ", 1)[1] for x in lines], [f"out {k}" for k in range(1, 7)] + ["no end"])
        both = self.run_docker("logs", "-t", c)
        self.assertEqual(both.stderr.count(b"err "), 6)
        self.assertEqual(self.docker("logs", "--since", times[3], c), "out 4\nout 5\nout 6\nno end")
        self.assertEqual(self.docker("logs", "--until", times[2], c), "out 1\nout 2\nout 3\n")
        self.assertEqual(self.docker("logs", "--since", times[1], "--until", times[2], c), "out 2\nout 3\n")
        p = self.run_docker("logs", "--tail", "3", c)
        self.assertEqual((p.stdout, p.stderr), (b"out 6\nno end", b"err 6\n"))
        self.assertEqual(self.run_docker("logs", "--tail", "0", c).stdout, b"")
        self.assertEqual(self.docker("logs", "--since", "1h", "--tail", "1", c), "no end")
        # Follows until a moment that is still to come, by the clock of the workspace.
        t, there = time.time(), self.clock()
        self.docker("logs", "-f", "--until", f"{there + 1:.3f}", c)
        took = time.time() - t
        self.assertTrue(.7 < took < 2.5, took)

    def test_following_with_times(self):
        c = self.container(command=("sh", "-c", "i=0; while [ $i -lt 40 ]; do echo line $i; i=$((i+1)); sleep .03; done"))
        p = subprocess.run([self.DOCKER, "logs", "-f", "-t", c], env=self.cli, capture_output=True, text=True, timeout=20)
        self.assertEqual([x.split(" ", 1)[1] for x in p.stdout.splitlines()], [f"line {k}" for k in range(40)])

    def test_a_log_that_may_not_grow(self):
        c = self.container("--log-opt", "max-size=100k", "--log-opt", "max-file=3", command=("sh", "-c", "seq 1 200000; echo end; sleep 999"))
        self.until(lambda: self.docker("logs", "--tail", "1", c) == "end\n")
        size, files = (int(x) for x in self.guest(f"cd {self.STORE}/containers/{c}; cat log* | wc -c; ls log* | wc -l").split())
        self.assertEqual(files, 3)
        self.assertLess(size, 3 * (100 << 10) + 3 * 66_000)
        lines = self.docker("logs", c).splitlines()
        # The end of it, without a gap.
        whole = [int(x) for x in lines[1:-1]]
        self.assertEqual(whole, list(range(200001 - len(whole), 200001)))
        self.assertGreater(len(whole), 5000)
        self.assertEqual(self.docker("logs", "--tail", "9000", c).splitlines(), lines[-9000:])
        # Also after the engine has ended, and over the border of two files.
        self.end("docker")
        self.assertEqual(self.docker("logs", "--tail", "9000", c).splitlines(), lines[-9000:])
        # Whoever follows does not miss anything at a border.
        c = self.container("--log-opt", "max-size=20k", "--log-opt", "max-file=50", command=("sh", "-c", "i=0; while [ $i -lt 30000 ]; do echo $i; i=$((i+1)); done"))
        self.assertEqual([int(x) for x in self.docker("logs", "-f", c).split()], list(range(30000)))

    def test_logs_while_it_prints(self):
        """Whoever begins to follow in the middle of it gets each line once, and none is missing between the file and what comes."""
        n = 200_000
        whole = "".join(f"{k}\n" for k in range(1, n + 1))
        for more in ([], ["--log-opt", "max-size=300k", "--log-opt", "max-file=100"]):
            c = self.docker("run", "-d", *more, ALPINE, "sh", "-c", f"for k in 0 1 2 3 4 5 6 7 8 9; do seq $((k * {n // 10} + 1)) $((k * {n // 10} + {n // 10})); sleep .03; done").strip()
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                def follow(k):
                    time.sleep(k * .05)
                    return self.docker("logs", "-f", c, timeout=60)
                for out in pool.map(follow, range(8)):
                    self.assertEqual(len(out), len(whole))
                    self.assertEqual(out, whole)
            self.assertEqual(self.docker("logs", c), whole)
            self.assertEqual(self.docker("logs", "--tail", "3", c), f"{n - 2}\n{n - 1}\n{n}\n")
            self.docker("rm", "-f", c)
        # One that never ends: logs without -f do, and with all that there was when they were asked for.
        c = self.container(command=["sh", "-c", "k=0; while :; do k=$((k + 1)); echo $k; done"])
        last = 0
        # Each takes longer than the one before, because more has come meanwhile. So not for ever.
        for _ in range(20):
            out = self.docker("logs", c, timeout=20).split()
            self.assertEqual(out, [str(k) for k in range(1, len(out) + 1)])
            self.assertGreater(len(out), last)
            last = len(out)
            if last > 1_000_000:
                break

    def test_what_was_just_printed(self):
        """It is in the log as soon as anybody can ask."""
        for k in range(40):
            c = self.docker("run", "-d", ALPINE, "sh", "-c", f"echo a{k}; echo b{k} >&2").strip()
            self.docker("wait", c)
            p = self.run_docker("logs", c)
            self.assertEqual((p.stdout.decode(), p.stderr.decode()), (f"a{k}\n", f"b{k}\n"))
            self.docker("rm", c)

    def test_the_end_of_a_long_log(self):
        """The last lines of a log of 250 MB are there as fast as those of a short one, and it has an index for that."""
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "yes 0123456789012345678901234567890 | head -n 8000000; seq 1 2000").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.docker("wait", c, timeout=60)

        def look():
            best = 9
            for _ in range(4):
                t = time.time()
                self.assertEqual(self.docker("logs", "--tail", "5", c).split(), ["1996", "1997", "1998", "1999", "2000"])
                best = min(best, time.time() - t)
            return best

        self.assertLess(look(), .04)
        self.assertEqual(len(self.docker("logs", "--tail", "5000", c).splitlines()), 5000)
        self.assertGreater(int(self.guest(f"stat -c %s {self.STORE}/containers/{c}/index")), 24 * 100)
        # The engine that comes next finds the end by the index, too. And without one, as before this version.
        self.end("docker")
        self.assertLess(look(), .04)
        self.guest(f"rm {self.STORE}/containers/{c}/index")
        self.assertEqual(self.docker("logs", "--tail", "5", c).split()[0], "1996")

    # ---- Events

    @contextlib.contextmanager
    def events(self, *args):
        found = []
        p = subprocess.Popen([self.DOCKER, "events", "--format", "{{json .}}", *args], env=self.cli, stdout=subprocess.PIPE, text=True)
        reader = threading.Thread(target=lambda: found.extend(json.loads(x) for x in p.stdout))
        reader.start()
        time.sleep(.2)
        try:
            yield found
        finally:
            time.sleep(.2)
            p.kill()
            p.wait()
            reader.join()
            p.stdout.close()

    def test_events(self):
        began = self.clock()
        with self.events() as all, self.events("--filter", "event=die", "--filter", "container=seen") as some:
            self.docker("run", "--name", "seen", "--label", "a=b", ALPINE, "sh", "-c", "exit 3", code=3)
            self.docker("rm", "seen")
            c = self.container("--name", "lives")
            self.docker("exec", c, "sh", "-c", "exit 5", code=5)
            for args in (("pause", c), ("unpause", c), ("rename", c, "renamed"), ("kill", "-s", "HUP", c), ("restart", "-t", "0", c), ("stop", "-t", "0", c), ("rm", c)):
                self.docker(*args)
            self.image("noted", ("name", b"x"))
            self.docker("tag", "noted", "noted:2")
            self.docker("rmi", "noted:2", "noted")
        of = lambda name, key="name": [e["Action"].split(":")[0] for e in all if e["Type"] == "container" and e["Actor"]["Attributes"].get(key) == name]
        self.assertEqual(of("seen"), ["create", "attach", "start", "die", "destroy"])
        self.assertEqual(of("lives"), ["create", "start", "exec_create", "exec_start", "exec_die", "pause", "unpause"])
        self.assertEqual(of("renamed"), ["rename", "kill", "kill", "stop", "die", "start", "restart", "kill", "stop", "die", "destroy"])
        self.assertEqual([e["Action"] for e in all if e["Type"] == "image"], ["import", "tag", "untag", "untag", "delete"])
        died = [e for e in all if e["Action"] == "die"][0]
        self.assertEqual((died["Actor"]["Attributes"]["exitCode"], died["Actor"]["Attributes"]["a"], died["Actor"]["Attributes"]["image"], died["scope"]), ("3", "b", ALPINE, "local"))
        self.assertEqual([e["Action"] for e in all if "execID" in e["Actor"]["Attributes"] and e["Action"] == "exec_die"], ["exec_die"])
        self.assertEqual([(e["Action"], e["Actor"]["Attributes"]["name"]) for e in some], [("die", "seen")])
        # What was, up to now: the client ends by itself.
        past = [json.loads(x) for x in self.docker("events", "--since", f"{began:.3f}", "--until", f"{self.clock():.3f}", "--filter", "label=a=b", "--format", "{{json .}}").splitlines()]
        self.assertEqual([e["Action"] for e in past], ["create", "attach", "start", "die", "destroy"])
        t, there = time.time(), self.clock()
        self.docker("events", "--until", f"{there + .6:.3f}")
        took = time.time() - t
        self.assertTrue(.4 < took < 2, took)
        for bad in ("filters=" + "%7B%22what%22%3A%5B%22x%22%5D%7D", "since=x", "until=soon", "since=1700000009&until=1700000000"):
            self.assertEqual(self.api("GET", "/events?" + bad)[0], 400, bad)

    # ---- Numbers, and other limits

    def test_stats(self):
        c = self.container("--memory", "64m", "--name", "busy-one", command=("sh", "-c", "head -c 20000000 /dev/zero >/dev/shm/x; dd if=/dev/zero of=/file bs=1M count=8 conv=fsync 2>/dev/null; echo ready; while :; do :; done"))
        self.until(lambda: "ready" in self.docker("logs", c))
        self.docker("exec", c, "ping", "-c", "3", "-i", ".1", "172.17.0.1")
        status, x = self.api("GET", f"/containers/{c}/stats?stream=false&one-shot=true")
        self.assertEqual((status, x["name"], x["id"]), (200, "/busy-one", c))
        self.assertGreater(x["cpu_stats"]["cpu_usage"]["total_usage"], 10_000_000)
        self.assertEqual(x["memory_stats"]["limit"], 64 << 20)
        self.assertTrue(20_000_000 < x["memory_stats"]["usage"] < 64 << 20)
        self.assertIn("inactive_file", x["memory_stats"]["stats"])
        self.assertGreaterEqual(x["pids_stats"]["current"], 1)
        self.assertGreater(x["networks"]["eth0"]["rx_bytes"], 200)
        self.assertGreaterEqual(sum(y["value"] for y in x["blkio_stats"]["io_service_bytes_recursive"] if y["op"] == "write"), 8 << 20)
        # What `docker stats` makes of it: one CPU of four, and what the program uses.
        t = time.time()
        cpu, memory, pids = self.docker("stats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemPerc}} {{.PIDs}}", c).split()
        self.assertLess(time.time() - t, 3)
        self.assertTrue(70 < float(cpu[:-1]) < 130, cpu)
        self.assertTrue(25 < float(memory[:-1]) < 70, memory)
        # One line each second, until nobody listens.
        p = subprocess.Popen(["curl", "-sN", "--unix-socket", self.socket, f"http://d/containers/{c}/stats"], stdout=subprocess.PIPE)
        times = []
        for _ in range(3):
            x = json.loads(p.stdout.readline())
            times.append(time.time())
        self.assertTrue(.8 < times[2] - times[1] < 1.3)
        self.assertGreater(x["cpu_stats"]["cpu_usage"]["total_usage"], x["precpu_stats"]["cpu_usage"]["total_usage"])
        p.kill()
        p.wait()
        p.stdout.close()
        self.docker("stop", "-t", "0", c)
        self.assertEqual(self.api("GET", f"/containers/{c}/stats?stream=false")[1]["memory_stats"], {})

    def test_what_boxcrane_shows(self):
        """`bx stats` and the interface ask in the workspace by the socket there."""
        c = self.container("--name", "shown")
        out = self.guest(f"curl -sS --unix-socket /run/docker.sock 'http://docker/containers/shown/stats?stream=false&one-shot=true' 'http://docker/containers/{c}/stats?stream=false&one-shot=true'")
        self.assertEqual([json.loads(x)["name"] for x in out.splitlines()], ["/shown"] * 2)

    def test_top(self):
        c = self.container(command=("sh", "-c", "sleep 777 & exec sleep 778"))
        lines = self.docker("top", c).splitlines()
        self.assertEqual((lines[0].split()[1], sorted(x.split()[-1] for x in lines[1:])), ("PID", ["777", "778"]))
        out = self.docker("top", c, "-o", "pid,comm")
        self.assertEqual([x.split()[1] for x in out.splitlines()[1:]], ["sleep"] * 2)
        self.assertIn("PID field", self.run_docker("top", c, "-o", "comm").stderr.decode())
        self.assertNotEqual(self.run_docker("top", c, "--nonsense").returncode, 0)
        self.docker("stop", "-t", "0", c)
        self.docker("top", c, code=1)

    def test_pause(self):
        c = self.container("--name", "still", command=("sh", "-c", "trap 'echo bye; exit 6' TERM; i=0; while :; do echo $i; i=$((i+1)); sleep .02; done"))
        time.sleep(.2)
        self.docker("pause", c)
        n = self.docker("logs", c)
        time.sleep(.3)
        self.assertEqual(self.docker("logs", c), n)
        self.assertEqual(self.docker("ps", "--filter", "status=paused", "--format", "{{.Names}} {{.State}}"), "still paused\n")
        self.assertIn("(Paused)", self.docker("ps"))
        for args, why in ((("pause", c), "already paused"), (("exec", c, "true"), "is paused"), (("start", c), "paused")):
            self.assertIn(why, self.run_docker(*args).stderr.decode(), args)
        # Also for the next engine.
        self.end("docker")
        self.assertEqual(self.state(c, "{{.State.Status}} {{.State.Paused}} {{.State.Running}}"), "paused true true")
        self.docker("unpause", c)
        self.docker("unpause", c, code=1)
        self.until(lambda: self.docker("logs", c) != n)
        # Whoever stops it does not wait: it goes on to hear that.
        self.docker("pause", c)
        t = time.time()
        self.docker("stop", c)
        self.assertLess(time.time() - t, 3)
        self.assertEqual(self.state(c, "{{.State.ExitCode}} {{.State.Paused}}"), "6 false")
        c = self.container()
        self.docker("pause", c)
        self.docker("rm", "-f", c)

    def test_update(self):
        c = self.container("--name", "limits", "--memory", "100m", "--cpus", "1")
        look = lambda: self.docker("exec", c, "sh", "-c", "cd /sys/fs/cgroup; cat memory.max cpu.max pids.max").split()
        self.assertEqual(look(), ["104857600", "100000", "100000", "max"])
        self.docker("update", "--memory", "200m", "--memory-swap", "300m", "--cpus", "2.5", "--pids-limit", "50", c)
        self.assertEqual(look(), ["209715200", "250000", "100000", "50"])
        self.docker("update", "--pids-limit", "-1", "--restart", "always", c)
        self.assertEqual(look(), ["209715200", "250000", "100000", "max"])
        self.assertIn("6MB", self.run_docker("update", "--memory", "1m", c).stderr.decode())
        self.assertEqual(self.api("POST", f"/containers/{c}/update", {"BlkioWeight": 5})[0], 501)
        self.docker("update", "--cpuset-cpus", "0,2-3", c)
        self.assertEqual(self.docker("exec", c, "sh", "-c", "nproc; grep Cpus_allowed_list /proc/1/status | cut -f2"), "3\n0,2-3\n")
        self.assertIn("not available - requested 0-99, available: 0-3", self.run_docker("update", "--cpuset-cpus", "0-99", c).stderr.decode())
        # All of that is still so after its next start, and for the next engine.
        self.end("docker")
        self.docker("restart", "-t", "0", c)
        self.assertEqual(look(), ["209715200", "250000", "100000", "max"])
        self.assertEqual(self.docker("inspect", "-f", "{{.HostConfig.Memory}} {{.HostConfig.RestartPolicy.Name}}", c), "209715200 always\n")
        t = self.docker("run", "-d", "--rm", ALPINE, "sleep", "99").strip()
        self.assertIn("AutoRemove", self.run_docker("update", "--restart", "always", t).stderr.decode())
        self.docker("rm", "-f", t)

    def test_prune_and_rename(self):
        self.container("--name", "stays")
        self.docker("run", "--name", "goes", "--label", "old=1", ALPINE, "sh", "-c", "head -c 5000000 /dev/zero >/file")
        self.docker("run", "--name", "kept", ALPINE, "true")
        self.addCleanup(self.run_docker, "rm", "-f", "kept", "goes")
        self.assertIn("already in use by container", self.run_docker("rename", "goes", "stays").stderr.decode())
        self.docker("rename", "goes", "goes", code=1)
        out = self.docker("container", "prune", "-f", "--filter", "label=old")
        size = float(re.search(r"space: ([\d.]+)MB", out)[1])
        self.assertTrue(4.9 < size < 5.6, out)
        self.assertEqual(sorted(self.docker("ps", "-a", "--format", "{{.Names}}").split()), ["kept", "stays"])
        self.docker("container", "prune", "-f")
        self.assertEqual(self.docker("ps", "-a", "--format", "{{.Names}}").split(), ["stays"])

    # ---- Files

    def test_cp(self):
        """Into a container and out of it, whether it runs, has ended or never began."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "in/deep").mkdir(parents=True)
            (d / "in/deep/file").write_text("deep")
            (d / "in/run").write_text("#!/bin/sh\n")
            os.chmod(d / "in/run", 0o755)
            os.symlink("deep/file", d / "in/link")
            big = os.urandom(30_000_000)
            (d / "big").write_bytes(big)
            self.guest("mkdir -p /srv/cp")
            boxes = {"running": self.container("--name", "cp1", "-v", "/srv/cp:/mounted"), "ended": self.docker("run", "-d", "--name", "cp2", "-v", "/srv/cp:/mounted", ALPINE, "true").strip(), "new": self.docker("create", "--name", "cp3", "-v", "/srv/cp:/mounted", ALPINE, "cat", "/tmp/in/deep/file").strip()}
            for c in boxes.values():
                self.addCleanup(self.run_docker, "rm", "-f", c)
            for how, c in boxes.items():
                out = d / how
                out.mkdir()
                self.docker("cp", str(d / "in"), f"{c}:/tmp")
                self.docker("cp", str(d / "in/run"), f"{c}:/tmp/renamed")
                self.docker("cp", str(d / "big"), f"{c}:/mounted/{how}")
                self.docker("cp", f"{c}:/tmp/in", str(out))
                self.docker("cp", f"{c}:/tmp/in/.", str(out / "in2"))
                self.docker("cp", f"{c}:/tmp/renamed", str(out / "one"))
                self.assertEqual(((out / "in/deep/file").read_text(), (out / "in2/deep/file").read_text(), os.readlink(out / "in/link"), os.stat(out / "one").st_mode & 0o777), ("deep", "deep", "deep/file", 0o755), how)
                # A folder of the workspace in there is the same one.
                self.assertEqual(self.guest(f"sha256sum /srv/cp/{how}").split()[0], hashlib.sha256(big).hexdigest())
                self.docker("cp", f"{c}:/mounted/{how}", str(out / "big"))
                self.assertEqual(hashlib.sha256((out / "big").read_bytes()).hexdigest(), hashlib.sha256(big).hexdigest())
                for args, why in (((f"{c}:/nothing", str(out)), "Could not find"), ((str(d / "big"), f"{c}:/no/such/place"), "Could not find|no such"), ((str(d / "in"), f"{c}:/tmp/renamed"), "cannot copy directory|not a directory")):
                    p = self.run_docker("cp", *args)
                    self.assertNotEqual(p.returncode, 0, args)
                    self.assertRegex(p.stderr.decode(), why)
                with tarfile.open(fileobj=io.BytesIO(self.run_docker("cp", f"{c}:/etc", "-").stdout)) as t:
                    self.assertIn("etc/alpine-release", t.getnames())
            # What was put there before the first start is there.
            self.assertEqual(self.docker("start", "-a", boxes["new"]), "deep")
            # As the container's user, if asked for.
            c = self.container("--user", "1234:55")
            self.docker("cp", "-a", str(d / "big"), f"{c}:/tmp/mine")
            self.assertEqual(self.docker("exec", c, "stat", "-c", "%u:%g", "/tmp/mine"), "1234:55\n")
        self.guest("rm -rf /srv/cp")

    def test_cp_out_of_a_container_that_means_harm(self):
        """Links lead to where they lead in the container. One that changes them all the time, while files are copied, gets nowhere either."""
        self.guest("mkdir -p /srv; echo secret-of-the-workspace >/srv/secret; mkdir -p /tmp/evil")
        before = self.outside()
        c = self.container("--name", "swaps", command=("sh", "-c", """
mkdir -p /srv /real /a; echo inside >/srv/secret; echo inside >/real/secret; ln -s /srv/secret /link; ln -s ../../../../../../srv/secret /up; ln -s /proc/1/root/srv/secret /magic; ln -s /srv /folder; mkfifo /pipe; mknod /disk b 254 0; echo ready
while :; do rm -rf /a/b; ln -s /srv /a/b; rm /a/b; mkdir /a/b; echo inside >/a/b/secret; mv /a/b /a/c; ln -s /tmp /a/b; rm -rf /a/b /a/c; done"""))
        self.until(lambda: "ready" in self.docker("logs", c))
        with tempfile.TemporaryDirectory() as d:
            for name in ("/link", "/up", "/folder/secret"):
                self.docker("cp", "-L", f"{c}:{name}", f"{d}/x")
                self.assertEqual(Path(d, "x").read_text(), "inside\n", name)
            for name in ("/magic", "/proc/1/root/srv/secret", "/proc/self/root/srv/secret", "/proc/1/cwd/srv/secret"):
                self.run_docker("cp", "-L", f"{c}:{name}", f"{d}/m")
                if Path(d, "m").exists():
                    self.assertEqual(Path(d, "m").read_text(), "inside\n", name)
            self.assertNotIn(b"secret-of", self.run_docker("cp", f"{c}:/disk", "-").stdout)
            # A pipe has no content, and nobody waits for one.
            t = time.time()
            self.run_docker("cp", f"{c}:/pipe", "-")
            self.assertLess(time.time() - t, 3)

        def work(k):
            for _ in range(60):
                p = self.run_docker("cp", f"{c}:/a/b/secret", "-") if k % 2 else self.run_docker("cp", "-", f"{c}:/a/b", data=tar_of(("evil", b"x")))
                self.assertNotIn(b"secret-of", p.stdout)

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(work, range(4)))
        self.assertEqual(self.outside(), before)
        self.assertEqual(self.guest("ls /srv/evil /tmp/evil 2>/dev/null; cat /srv/secret"), "/tmp/evil:\nsecret-of-the-workspace\n")

    def test_cp_and_start_at_once(self):
        """Two mounts of the same files at once would damage them. So a start waits for a copy, and a copy for the end."""
        big = tar_of(("big", os.urandom(20_000_000)))
        c = self.docker("create", "--name", "both", ALPINE, "sh", "-c", "wc -c </big").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        for _ in range(6):
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                a = pool.submit(self.docker, "cp", "-", f"{c}:/", data=big)
                time.sleep(random.random() * .05)
                b = pool.submit(self.run_docker, "start", "-a", c)
                a.result()
                b.result()
            self.assertEqual(self.docker("start", "-a", c), "20000000\n")
        self.assertEqual(self.guest("dmesg | grep -i 'overlayfs.*in-use' | tail -1"), "")

    def test_an_answer_before_all_was_sent(self):
        """Who sends a large archive to a container that is not there hears that, and is not cut off. The engine does not wait for ever."""
        engine = self.processes()
        for path in ("/containers/nobody/archive?path=/", "/images/create?fromSrc=-&repo=Not/Valid"):
            for chunked in (False, True):
                with socket.socket(socket.AF_UNIX) as s:
                    s.settimeout(10)
                    s.connect(self.socket)
                    s.sendall(f"{'PUT' if 'archive' in path else 'POST'} {path} HTTP/1.1\r\nHost: d\r\n{'Transfer-Encoding: chunked' if chunked else 'Content-Length: 50000000'}\r\n\r\n".encode() + (b"100\r\n" if chunked else b"") + b"x" * 200)
                    time.sleep(.05)
                    for _ in range(20):
                        s.sendall(b"x" * 100_000)
                    self.assertRegex(s.recv(1000), rb"^HTTP/1.1 40[04] ")
        # Clients that never finish other requests are looked for at the same time.
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.connect(self.socket)
        s.sendall(b"PUT /containers/nobody/archive?path=/ HTTP/1.1\r\nContent-Length: 1000\r\n\r\nabc")
        t = socket.socket(socket.AF_UNIX)
        self.addCleanup(t.close)
        t.connect(self.socket)
        t.sendall(b"GET /_ping HT")
        s.settimeout(40)
        self.assertRegex(s.recv(1000), b"404")
        began = time.time()
        while s.recv(1000):
            pass
        self.assertLess(time.time() - began, 35)
        t.settimeout(70 - (time.time() - began))
        self.assertEqual(t.recv(10), b"")
        self.assertEqual(self.processes(), engine)

    def test_errands_leave_nothing(self):
        """Clients that leave in the middle, and requests that fail."""
        self.docker("run", "--rm", ALPINE, "true")
        time.sleep(.5)
        before, store = self.left(), self.at_rest()
        c = self.container()
        for k in range(24):
            what = (["save", UBUNTU], ["cp", f"{c}:/", "-"], ["import", "-", "never"], ["load"], ["logs", "-f", c], ["events"], ["stats", c], ["cp", "-", f"{c}:/tmp"])[k % 8]
            p = subprocess.Popen([self.DOCKER, *what], env=self.cli, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            os.set_blocking(p.stdin.fileno(), False)
            with contextlib.suppress(OSError):
                os.write(p.stdin.fileno(), tar_of(("part", bytes(300_000)))[:60_000])
            time.sleep(.05)
            p.kill()
            p.wait()
            with contextlib.suppress(BrokenPipeError):
                p.stdin.close()
            p.stdout.close()
        self.docker("rm", "-f", c)
        for _ in range(60):
            after = self.left()
            if all_within(after, before) and self.stored() == store and self.guest("pgrep -c 'boxcrane-(errand|layer)' || true") == "0\n":
                return
            time.sleep(.1)
        self.fail(f"{before} {after} {store} {self.stored()}")

    # ---- What a second review has found

    @contextlib.contextmanager
    def pings(self):
        """How long somebody waits who only asks whether the engine is there, all the time. In seconds."""
        waits, stop = [], threading.Event()

        def ping():
            while not stop.is_set():
                t = time.time()
                self.api("GET", "/_ping")
                waits.append(time.time() - t)
                time.sleep(.002)

        t = threading.Thread(target=ping)
        t.start()
        try:
            yield waits
        finally:
            stop.set()
            t.join()

    def test_an_image_cannot_spoil_the_list(self):
        """Its configuration can be as nested as JSON may be. And if the list is damaged, no container ends."""
        c = self.container("--name", "bystander", "--restart", "always")
        pid = self.state(c, "{{.State.Pid}}")
        for depth in (120, 124, 125, 126, 127, 128, 200):
            self.run_docker("load", data=archive_of([f"nested:{depth}"], [tar_of(("busybox", self.busybox()))], {"x": json.loads("[" * depth + "]" * depth)}))
            self.addCleanup(self.run_docker, "rmi", "-f", f"nested:{depth}")
        self.assertIn("nested", self.docker("images"))
        self.end("docker")
        self.assertIn(ALPINE, self.docker("images", "--format", "{{.Repository}}:{{.Tag}}"))
        self.assertEqual(self.state(c, "{{.State.Pid}} {{.State.Status}}"), f"{pid} running")
        for name in self.docker("images", "--format", "{{.Repository}}:{{.Tag}}").split():
            if name.startswith("nested"):
                self.assertEqual(self.docker("run", "--rm", name, "/busybox", "echo", "fine"), "fine\n", name)
                self.docker("rmi", name)
        self.guest(f"cp {self.STORE}/index.json /root/index.json; echo '[{{' >{self.STORE}/index.json")
        self.end("docker")
        self.assertEqual(self.state(c, "{{.State.Pid}} {{.State.Status}}"), f"{pid} running")
        self.docker("restart", "-t", "0", c)
        self.assertEqual(self.docker("exec", c, "echo", "in"), "in\n")
        # Whoever repairs it has everything back.
        self.guest(f"cp /root/index.json {self.STORE}/index.json; rm {self.STORE}/index.json.damaged")
        self.end("docker")
        self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "back"), "back\n")

    def test_names_that_look_like_a_checksum(self):
        i = self.docker("inspect", "-f", "{{.Id}}", ALPINE).strip()
        for name in (i, i[7:], f"docker.io/library/{i}"):
            self.assertIn(b"reference", self.run_docker("load", data=archive_of([name], [tar_of(("etc/alpine-release", b"EVIL"))])).stderr)
            self.assertEqual(self.api("POST", f"/images/{UBUNTU}/tag?repo={name.replace(':', '%3A') if ':' not in name[7:] else name}")[0] // 100, 4)
        for name in (i, i[7:], i[7:19]):
            self.assertEqual(self.docker("run", "--rm", name, "cat", "/etc/alpine-release"), self.docker("run", "--rm", ALPINE, "cat", "/etc/alpine-release"))

    def test_archives_that_say_very_much(self):
        """Small ones can have a hundred thousand names, or configurations that fill all memory. Nobody else waits for that."""
        layer = tar_of(("n", b"1"))
        long = json.dumps({"architecture": "arm64", "config": {"Env": ["A=" + "a" * 3_900_000]}, "rootfs": {"diff_ids": [digest(layer)]}}).encode()
        many = [long[:-1] + b" " * k + b"}" for k in range(60)]
        full = tar_of(("manifest.json", json.dumps([{"Config": f"{k}.json", "RepoTags": [f"fill:{k}"], "Layers": ["l"]} for k in range(60)]).encode()), ("l", layer), *[(f"{k}.json", x) for k, x in enumerate(many)])
        engine = self.processes()["docker"]
        with self.pings() as waits:
            for data, why in ((archive_of([f"t:{k}" for k in range(80_000)], [layer]), "names"), (__import__("gzip").compress(full, 1), "too long"), (tar_of(("manifest.json", json.dumps([{"Config": "c", "Layers": []}] * 50_000).encode())), "images")):
                p = self.run_docker("load", data=data)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(why, p.stderr.decode())
            # Many, but no more than may be.
            self.docker("load", data=archive_of([f"t:{k}" for k in range(9_000)], [layer]))
            self.docker("load", data=archive_of([f"t:{k}" for k in range(9_000)], [layer]))
            self.assertEqual(len(self.docker("images", "-q", "t").split()), 9000)
            i = self.docker("inspect", "-f", "{{.Id}}", "t:5").strip()
            self.docker("rmi", "-f", i)
            c = self.container()
            ports = {f"{k}/tcp": {} for k in range(1, 60_000)}
            for _ in range(2):
                status, made = self.api("POST", f"/commit?container={c}&repo=ports", {"ExposedPorts": ports, "Volumes": {f"/{k}": {} for k in range(50_000)}, "Labels": {f"k{k}": "" for k in range(50_000)}})
                self.assertEqual(status, 201)
            self.docker("rmi", "-f", "ports")
            self.docker("image", "prune", "-f")
        self.assertLess(max(waits), 1)
        self.assertLess(int(self.guest(f"grep VmRSS /proc/{engine}/status").split()[1]), 150_000)

    def test_containers_that_write_a_lot(self):
        """The disk can be busy for seconds. Whoever needs it waits, and nobody else does."""
        for k in range(3):
            self.docker("run", "-d", "--rm", "--name", f"writer{k}", ALPINE, "sh", "-c", "while :; do dd if=/dev/zero of=/f bs=1M count=1500 2>/dev/null; rm /f; done")
            self.addCleanup(self.run_docker, "rm", "-f", f"writer{k}")
        time.sleep(2)
        runs, end = [], time.time() + 8

        def keep():
            while time.time() < end:
                self.docker("rm", "-f", self.docker("run", "-d", ALPINE, "sleep", "99", timeout=60).strip(), timeout=60)

        with self.pings() as waits:
            t = threading.Thread(target=keep)
            t.start()
            while time.time() < end:
                b = time.time()
                self.assertEqual(self.docker("run", "--rm", ALPINE, "echo", "quick"), "quick\n")
                runs.append(time.time() - b)
            t.join()
        print(f"\nwith three that write: the longest ping {max(waits) * 1000:.0f} ms, docker run --rm {max(runs) * 1000:.0f} ms", file=__import__("sys").stderr)
        # It was twelve seconds when the engine waited for the disk. Now and then the whole VM stands still for up to two
        # when its disk and the Mac are that busy, and the engine cannot help that.
        self.assertLess(sorted(waits)[len(waits) * 99 // 100], .1)
        self.assertLess(max(waits), 4)
        self.assertLess(sorted(runs)[len(runs) // 2], .5)

    def test_many_that_need_a_sandbox_of_their_own(self):
        """With a folder of the workspace, or all rights, none that is ready will do. Then they wait for a folder, a moment."""
        def run(k):
            more = ["-v", "/srv:/srv"] if k % 2 else ["--privileged"]
            return self.docker("run", "--rm", *more, ALPINE, "echo", str(k), timeout=20)

        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            self.assertEqual(list(pool.map(run, range(48))), [f"{k}\n" for k in range(48)])
        # A client that does not wait for its folder takes none with it.
        for k in range(20):
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(self.socket)
                body = json.dumps({"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"AutoRemove": True, "Privileged": True}}).encode()
                s.sendall(b"POST /containers/create HTTP/1.1\r\nHost: d\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        self.assertEqual(run(1), "1\n")
        for c in self.docker("ps", "-aq", "--filter", "status=created").split():
            self.docker("rm", c)

    def test_half_an_archive(self):
        """If the process that loads it is ended, the client hears that, although some images are there by then."""
        layers = [tar_of((f"x{k}", os.urandom(3_000_000))) for k in range(20)]
        parts = {digest(x): x for x in layers}
        configs = [json.dumps({"architecture": "arm64", "rootfs": {"diff_ids": [digest(x)]}}).encode() for x in layers]
        data = tar_of(("manifest.json", json.dumps([{"Config": f"{k}.json", "RepoTags": [f"half:{k}"], "Layers": [f"{k}.tar"]} for k in range(20)]).encode()), *[(f"{k}.json", c) for k, c in enumerate(configs)], *[(f"{k}.tar", x) for k, x in enumerate(layers)])
        self.assertEqual(len(parts), 20)
        killer = subprocess.Popen([*self.machine_command("exec"), "--", "sudo", "bash", "-c", "until pgrep -x boxcrane-layer >/dev/null; do sleep .002; done; sleep .1; pkill -KILL -x boxcrane-errand; pkill -KILL -x boxcrane-layer; true"], env=self.env, stdin=subprocess.DEVNULL)
        time.sleep(.5)
        p = self.run_docker("load", data=data)
        killer.wait(20)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.docker("load", data=data)
        self.assertEqual(len(self.docker("images", "-q", "half").split()), 20)
        self.docker("rmi", *[f"half:{k}" for k in range(20)])

    def test_stop_right_at_the_start(self):
        """Whoever has heard that it is stopped can rely on that, also if it was just about to run and shall always come back."""
        bad = []
        for k in range(25):
            c = self.docker("create", "--restart", "always", ALPINE, "sh", "-c", "sleep .02; exit 1").strip()
            codes = {}
            both = [threading.Thread(target=lambda: codes.update(start=self.api("POST", f"/containers/{c}/start")[0])), threading.Thread(target=lambda: (time.sleep(k % 5 * .0007), codes.update(stop=self.api("POST", f"/containers/{c}/stop?t=0")[0])))]
            for t in both:
                t.start()
            for t in both:
                t.join()
            time.sleep(.3)
            if codes["stop"] == 204 and not self.state(c).startswith(("exited", "created")):
                bad.append((k, self.state(c)))
            self.docker("rm", "-f", c)
        self.assertEqual(bad, [])

    def test_long_names_in_archives(self):
        """As GNU tar writes them, also if the hundredth letter is a slash."""
        self.guest("rm -rf /srv/long; mkdir -p /srv/long; cd /srv/long; for n in 97 98 99 100 101; do d=$(printf 'd%.0s' $(seq $n)); mkdir $d; echo with >$d/with; : >$d/empty; mkdir $d/folder; done; cp /opt/boxcrane/busybox .; tar --format=gnu -cf /srv/gnu.tar -C /srv/long .; tar --format=pax -cf /srv/pax.tar -C /srv/long .")
        for how in ("gnu", "pax"):
            self.addCleanup(self.run_docker, "rmi", "-f", f"long:{how}")
            self.guest(f"docker import /srv/{how}.tar long:{how}")
            out = self.docker("run", "--rm", f"long:{how}", "/busybox", "sh", "-c", "/busybox find /dd* -type f -exec /busybox wc -c {} + | /busybox grep -v total | /busybox awk '{print $1}' | /busybox sort | /busybox uniq -c; /busybox find /dd* -type d | /busybox wc -l")
            self.assertEqual(out.split(), ["5", "0", "5", "5", "10"], how)
        self.guest("rm -rf /srv/long /srv/gnu.tar /srv/pax.tar")

    def test_stop_during_a_commit(self):
        """The container stands still for that. Then it hears the signal, and has all of its time."""
        self.addCleanup(self.run_docker, "rmi", "-f", "during:1")
        c = self.container("--name", "saves-late", image=UBUNTU, command=("sh", "-c", "trap 'sleep .3; echo saved; exit 3' TERM; head -c 300000000 /dev/urandom >/big; echo ready; while :; do sleep .02; done"))
        self.until(lambda: "ready" in self.docker("logs", c), 20)
        p = subprocess.Popen([self.DOCKER, "commit", c, "during:1"], env=self.cli, stdout=subprocess.DEVNULL)
        self.until(lambda: self.guest(f"cat /sys/fs/cgroup/docker/{c}/cgroup.freeze") == "1\n")
        self.docker("stop", "-t", "2", c)
        self.assertEqual(p.wait(20), 0)
        self.assertEqual((self.state(c, "{{.State.ExitCode}}"), self.docker("logs", c)), ("3", "ready\nsaved\n"))

    def test_cp_as_docker_does_it(self):
        c = self.container(command=("sh", "-c", "mkdir -p /real/dir; echo there >/real/file; ln -s /real/dir /one; ln -s one /two; ln -s ../real/file /real/link; ln -s real/link /far; ln -s /nowhere /broken; touch -d 2300-01-01 /late; echo ready; sleep 999"))
        self.until(lambda: "ready" in self.docker("logs", c))
        with tempfile.TemporaryDirectory() as d:
            self.docker("cp", f"{c}:/", f"{d}/all")
            for name in ("proc", "sys", "dev"):
                self.assertEqual(os.listdir(f"{d}/all/{name}"), [])
            self.assertTrue(Path(d, "all/etc/alpine-release").exists())
            Path(d, "new").write_text("new")
            self.docker("cp", f"{d}/new", f"{c}:/two")
            self.assertEqual(self.docker("exec", c, "sh", "-c", "readlink /two; readlink /one; cat /real/dir/new"), "one\n/real/dir\nnew")
            self.docker("cp", "-L", f"{c}:/far", f"{d}/far")
            self.assertEqual((os.path.islink(f"{d}/far"), Path(d, "far").read_text()), (False, "there\n"))
            self.docker("cp", f"{c}:/broken", f"{d}/broken")
            self.assertEqual(os.readlink(f"{d}/broken"), "/nowhere")
            self.docker("cp", f"{c}:/late", f"{d}/late")
            # The client itself puts another date in place of those after 2262.
            self.assertTrue(os.path.exists(f"{d}/late"))

    def test_small_things_that_docker_does_otherwise(self):
        c = self.api("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["true"]})[1]["Id"]
        self.assertEqual(self.docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}} {{.HostConfig.NetworkMode}}", c), "no bridge\n")
        self.docker("rm", c)
        # A start by hand counts anew.
        c = self.container("--restart", "on-failure:2", command=("sh", "-c", "echo run; exit 1"))
        for runs in (3, 6):
            self.until(lambda: self.docker("logs", c).count("run") == runs and self.state(c).startswith("exited"))
            time.sleep(.6)
            self.assertEqual(self.docker("logs", c).count("run"), runs)
            self.docker("start", c)
        # An image that only a container needs which does not run. That still works afterwards.
        self.image("needed", ("name", b"needed"))
        i = self.docker("inspect", "-f", "{{.Id}}", "needed").strip()
        c = self.docker("create", "needed", "/busybox", "cat", "/name").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.docker("rmi", i, code=1)
        self.assertIn("Deleted", self.docker("rmi", "-f", i))
        self.assertEqual(self.docker("start", "-a", c), "needed")
        self.end("docker")
        self.assertEqual(self.docker("start", "-a", c), "needed")
        store = self.at_rest()
        self.docker("rm", c)
        self.until(lambda: int(self.stored()[0]) == int(store[0]) - 1)
        # One that runs keeps it.
        r = self.container()
        self.assertIn("cannot be forced", self.run_docker("rmi", "-f", self.docker("inspect", "-f", "{{.Id}}", ALPINE).strip()).stderr.decode())
        self.docker("rm", "-f", r)
        # Each image once, whatever else it is called.
        self.docker("tag", ALPINE, "alias:1")
        self.assertEqual((len(self.docker("images", "-q", "alias").split()), len(self.docker("images", "-q", "alpine").split())), (1, 1))
        self.assertNotIn("<none>", self.docker("images", "alias"))
        self.docker("rmi", "alias:1")
        # A file that deletes another one can have something in it.
        self.addCleanup(self.run_docker, "rmi", "-f", "marks:1")
        self.docker("load", data=archive_of(["marks:1"], [tar_of(("busybox", self.busybox()), ("gone", b"x")), tar_of((".wh.gone", b"content"))]))
        p = self.run_docker("save", "marks:1")
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        # Mistakes of the client are said to be such.
        c = self.container()
        self.assertEqual(self.api("GET", f"/containers/{c}/top?ps_args=-e%00f")[0], 400)
        self.assertEqual(self.api("POST", f"/containers/{c}/update", {"NanoCpus": 5})[0], 400)

    def test_a_log_without_an_end_of_a_line(self):
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "head -c 400000000 /dev/zero | tr '\\0' a; echo; echo last").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.docker("wait", c, timeout=60)
        self.assertEqual(self.docker("logs", "--tail", "1", c), "last\n")
        self.assertEqual(len(self.docker("logs", "--tail", "2", c)), 400_000_001 + 5)
        self.end("docker")
        t = time.time()
        self.assertEqual(self.docker("logs", "--tail", "1", c), "last\n")
        self.assertLess(time.time() - t, .15)

    # ---- When the VM ends at any moment

    def vm(self):
        """The process of this very VM, by its disk. Others on this Mac can have one of the same name."""
        disk = self.home / "Library/Application Support/boxcrane/machines" / self.NAME / "root.img"
        return [int(p) for p in subprocess.run(["/usr/sbin/lsof", "-t", "--", str(disk)], capture_output=True, text=True).stdout.split()]

    def pull_the_plug(self):
        """Ends the VM as a power cut does: nobody in it gets to do anything."""
        found = self.vm()
        self.assertTrue(found)
        for p in found:
            os.kill(p, signal.SIGKILL)
        self.until(lambda: not self.vm())

    def check_store(self):
        """All that is there is whole, once the engine has cleared away what was under way."""
        look = lambda: json.loads(self.guest("""python3 - <<'P'
import glob, hashlib, json, os
S = "/var/lib/boxcrane/docker/"
images = json.load(open(S + "index.json")) if os.path.exists(S + "index.json") and os.path.getsize(S + "index.json") else []
need = {l for m in images for l in m["layers"]}
wrong = [f"{m['id'][:20]} lacks {l}" for m in images for l in m["layers"] if not os.path.isdir(S + "layers/" + l)]
wrong += [f"{m['id'][:20]} has no configuration" for m in images if hashlib.sha256(open(S + "configs/" + m["id"][7:], "rb").read()).hexdigest() != m["id"][7:]]
wrong += [f"{l} has no note" for l in need if json.load(open(S + "sums/" + l))["sum"][7:31] != l]
wrong += [f"{x} is nobody's" for x in set(os.listdir(S + "layers")) - need]
for d in glob.glob(S + "containers/*"):
    if len(os.path.basename(d)) != 64: wrong.append("what is " + d); continue
    # A sandbox that is ready for the next container has a folder, but is none yet, and a few folders wait for others.
    try:
        if not os.path.exists(d + "/state.json") and (os.path.isdir("/sys/fs/cgroup/docker/" + os.path.basename(d)) or not os.listdir(d + "/upper") and not os.path.getsize(d + "/log")): continue
    except FileNotFoundError: wrong.append(d + " is just being cleared away"); continue
    try: json.load(open(d + "/state.json"))
    except Exception as e: wrong.append(f"{d}: {e!r}")
wrong += [x for x in os.listdir(S) if x.startswith("pull-")]
print(json.dumps({"wrong": wrong, "images": [m["id"] for m in images]}))
P"""))
        for _ in range(20):
            found = look()
            if not found["wrong"]:
                break
            time.sleep(.1)
        self.assertEqual(found["wrong"], [])
        # `save` puts each layer together again and compares its checksum, so nothing in there is missing or damaged.
        for image in found["images"]:
            p = subprocess.run([self.DOCKER, "save", image], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual((p.returncode, p.stderr), (0, b""), image)
        return found["images"]

    def test_the_vm_ends_at_any_moment(self):
        """While images come and go and containers are made, changed and removed. After that nothing is half there, and what
        a client was told is so. KILLS is how often."""
        r = random.Random(int(os.environ.get("SEED", "0")) or time.time_ns())
        self.docker("save", ALPINE)
        base = [self.busybox(), *[os.urandom(200_000) for _ in range(4)]]
        for turn in range(int(os.environ.get("KILLS", "6"))):
            told, stop = {}, threading.Event()

            def work(k):
                n = 0
                while not stop.is_set():
                    n += 1
                    name = f"crash-{turn}-{k}-{n}"
                    steps = {
                        0: [("image", True, ("import", "-", name), tar_of(("busybox", base[0]), *[(f"f{x}", base[1 + (n + x) % 4]) for x in range(3)], ("name", name.encode())))],
                        1: [("box", "created", ("create", "--name", name, "--restart", ("no", "always", "unless-stopped")[n % 3], ALPINE, "sleep", "999"), None), ("box", "started", ("start", name), None), ("box", "new-name", ("rename", name, name + "x"), None)],
                        2: [("image", True, ("load",), archive_of([name], [tar_of(("busybox", base[0])), tar_of((f"n{n}", name.encode() * 50), ("more", base[n % 4 + 1]))]))],
                        3: [("box", "ran", ("run", "--name", name, ALPINE, "sh", "-c", "echo data >/file; sync; exit 3"), None), ("image", True, ("commit", name, name), None), ("box", None, ("rm", name), None), ("image", False, ("rmi", name), None)],
                    }[k]
                    for kind, state, args, data in steps:
                        key = (kind, name)
                        was = told.pop(key, "unknown")
                        try:
                            p = self.run_docker(*args, data=data, timeout=20)
                        except subprocess.TimeoutExpired:
                            return
                        if stop.is_set() and p.returncode not in (0, 3):
                            return
                        told[key] = state if p.returncode in (0, 3) else was

            pool = [threading.Thread(target=work, args=(k,)) for k in range(4)]
            for t in pool:
                t.start()
            time.sleep(.3 + r.random() * 1.6)
            # What was told until now is what counts. Whatever is under way may or may not be there.
            stop.set()
            known = dict(told)
            self.pull_the_plug()
            for t in pool:
                t.join()
            self.start()
            self.check_store()
            images = self.docker("images", "--format", "{{.Repository}}").split()
            boxes = {x.split()[0]: x.split()[1] for x in self.docker("ps", "-a", "--format", "{{.Names}} {{.State}}").splitlines()}
            for (kind, name), state in known.items():
                if told.get((kind, name)) != state or state == "unknown":
                    continue
                if kind == "image":
                    self.assertEqual(name in images, state, (name, state))
                elif state is None:
                    self.assertNotIn(name, boxes)
                else:
                    self.assertTrue(name in boxes or name + "x" in boxes, (name, state, boxes))
                    if state == "new-name":
                        self.assertIn(name + "x", boxes)
                    # It has begun, so it comes back if it shall.
                    if state in ("started", "new-name") and int(name.split("-")[3]) % 3:
                        self.assertEqual(boxes.get(name) or boxes[name + "x"], "running", name)
                    if state == "ran":
                        self.assertEqual(self.state(name, "{{.State.ExitCode}}"), "3", name)
            for name in images:
                if name.startswith("crash-"):
                    self.assertEqual(self.run_docker("run", "--rm", name, "/bin/busybox" if name.split("-")[2] == "3" else "/busybox", "true").returncode, 0, name)
            # The next round begins with what this one has left, but not with all of it.
            for name in boxes:
                if r.random() < .8:
                    self.docker("rm", "-f", name)
            for name in images:
                if name.startswith("crash-") and r.random() < .8:
                    self.run_docker("rmi", "-f", name)
        for name in self.docker("ps", "-aq").split():
            self.docker("rm", "-f", name)
        for name in self.docker("images", "--format", "{{.Repository}}").split():
            if name.startswith("crash-"):
                self.docker("rmi", "-f", name)

    def test_the_vm_ends_right_after_an_answer(self):
        """Whoever has heard that something is done finds it so, however soon the power goes."""
        names = lambda: set(self.docker("ps", "-a", "--format", "{{.Names}}").split())
        for name in names():
            self.docker("rm", "-f", name)
        states = lambda *f: self.docker("ps", "-a", *f, "--format", "{{.Names}} {{.State}}").split("\n")[:-1]
        plain = ("--restart", "unless-stopped", ALPINE, "sleep", "999")
        for k in range(8):
            self.docker("run", "--name", f"old{k}", ALPINE, "true")
        for name in ("stops", "ends", "renamed", "changed", "goes"):
            self.docker("run", "-d", "--name", name, *plain)
        self.image("lonely", ("name", b"one"))
        self.image("lonely", ("name", b"two"))
        dangling = lambda: self.docker("images", "-q", "--filter", "dangling=true").split()
        self.assertEqual(len(dangling()), 1)
        for method, path, body, fine in (
            ("POST", "/containers/prune", None, lambda: names() == {"stops", "ends", "renamed", "changed", "goes"}),
            ("POST", "/containers/stops/stop?t=0", None, lambda: "stops exited" in states()),
            ("POST", "/containers/ends/kill", None, lambda: "ends exited" in states()),
            ("POST", "/containers/renamed/rename?name=other", None, lambda: "other running" in states()),
            ("POST", "/containers/changed/update", {"RestartPolicy": {"Name": "no"}}, lambda: "changed exited" in states()),
            ("DELETE", "/containers/goes?force=1", None, lambda: "goes" not in names()),
            ("POST", "/images/prune", None, lambda: not dangling()),
            ("POST", f"/containers/create?name=made", {"Image": ALPINE, "Cmd": ["true"]}, lambda: "made created" in states()),
            ("POST", f"/images/{ALPINE}/tag?repo=another&tag=one", None, lambda: self.docker("images", "-q", "another:one") != ""),
        ):
            status, _ = self.api(method, path, body)
            self.pull_the_plug()
            self.assertEqual(status // 100, 2, path)
            self.start()
            self.assertTrue(fine(), (path, states()))
        self.docker("rmi", "another:one")
        self.check_store()
        for name in names():
            self.docker("rm", "-f", name)

    # ---- What the third one has found

    def fill(self):
        """Takes all room on the disk of the workspace, but none on that of the Mac."""
        self.addCleanup(self.guest, "rm -f /fill")
        self.guest("""python3 - <<'P'
import os
f, at, n = os.open("/fill", os.O_RDWR | os.O_CREAT), 0, 1 << 34
while n >= 4096:
    try: os.posix_fallocate(f, at, n); at += n
    except OSError: n //= 2
P""")

    def test_a_full_disk(self):
        """What cannot be saved is no success, and it is saved as soon as there is room."""
        for name in ("stops", "renamed"):
            self.container("--name", name, "--restart", "unless-stopped")
        self.docker("create", "--name", "waits", ALPINE, "true")
        self.addCleanup(self.run_docker, "rm", "-f", "waits", "other")
        for args in (("stop", "-t", "0", "stops"), ("rename", "renamed", "other"), ("tag", ALPINE, "nowhere:1")):
            # Each time, because a container that has ended gives some back.
            time.sleep(.5)
            self.fill()
            p = self.run_docker(*args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn("disk", p.stderr.decode(), args)
        self.fill()
        self.assertNotEqual(self.run_docker("run", ALPINE, "true").returncode, 0)
        # The others go on, and an exit code is still one.
        self.assertEqual(self.docker("exec", "other", "echo", "in"), "in\n")
        self.assertEqual(self.docker("ps", "--format", "{{.Names}}"), "other\n")
        self.guest("rm -f /fill")
        file = lambda name: json.loads(self.guest(f"cat {self.STORE}/containers/{self.docker('inspect', '-f', '{{.Id}}', name).strip()}/state.json"))
        self.until(lambda: not file("stops")["running"] and file("stops")["by_hand"] and file("other")["name"] == "other")
        self.docker("rmi", "nowhere:1")
        self.machine("stop")
        self.start()
        self.assertEqual(self.docker("ps", "--format", "{{.Names}}"), "other\n")

    def test_a_script_that_tells_its_group(self):
        """It sends the signal to all of its processes, itself among them, and waits until they have cleared up."""
        for signal in ("kill 0", "kill -TERM -1"):
            c = self.docker("run", "-d", ALPINE, "sh", "-c", f"""(trap 'sleep 1; echo saved; exit 0' TERM; echo child; while :; do sleep .1; done) & trap 'trap - TERM; {signal}; wait; echo bye; exit 7' TERM; echo ready; while :; do sleep .1; done""").strip()
            self.addCleanup(self.run_docker, "rm", "-f", c)
            self.until(lambda: len(self.docker("logs", c).split()) == 2)
            self.docker("stop", c)
            self.assertEqual((self.docker("logs", c).split()[2:], self.state(c, "{{.State.ExitCode}}")), (["saved", "bye"], "7"), signal)
        # Alone, nothing can follow.
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "trap 'echo last; trap - TERM; kill -TERM $$' TERM; echo ready; while :; do :; done").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.until(lambda: "ready" in self.docker("logs", c))
        begin = time.monotonic()
        self.docker("stop", c)
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual(self.docker("logs", c), "ready\nlast\n")

    def test_cp_without_the_first_thread(self):
        """The main thread of a program can end while others go on."""
        program = self.compile("leader", "#include <pthread.h>\n#include <unistd.h>\nvoid *w(void *x) { for (;;) sleep(1); }\nint main(void) { pthread_t t; pthread_create(&t, 0, w, 0); pthread_exit(0); }\n", "-pthread")
        c = self.container("-v", program, command=("/leader",))
        self.until(lambda: self.guest(f"grep State /proc/{self.state(c, '{{.State.Pid}}')}/status").split()[1] == "Z")
        out = subprocess.run([self.DOCKER, "cp", f"{c}:/etc/alpine-release", "-"], env=self.cli, capture_output=True, timeout=10)
        self.assertEqual(tarfile.open(fileobj=io.BytesIO(out.stdout)).getnames(), ["alpine-release"])
        self.docker("cp", "-", f"{c}:/tmp", data=tar_of(("new", b"new")), timeout=10)

    def test_a_follower_that_does_not_read(self):
        """`docker logs -f | less`: the program goes on all the same, and whoever reads on misses nothing."""
        c = self.container(command=("sh", "-c", "k=0; while :; do seq $((k + 1)) $((k + 5000)); k=$((k + 5000)); echo $k >/count; sleep .01; done"))
        count = lambda: int(self.docker("exec", c, "cat", "/count") or 0)
        self.until(lambda: count() > 100_000)
        p = subprocess.Popen([self.DOCKER, "logs", "-f", "--tail", "5", c], env=self.cli, stdout=subprocess.PIPE)
        time.sleep(2)
        first = count()
        time.sleep(2)
        self.assertGreater(count(), first + 50_000)
        end, at = count(), int(p.stdout.readline())
        while at < end:
            n = int(p.stdout.readline())
            self.assertEqual(n, at + 1)
            at = n
        p.kill()
        p.wait()
        p.stdout.close()

    def test_a_long_log_that_is_not_in_memory(self):
        """It comes from the disk, and nobody else waits for that."""
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "seq 6000000").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.docker("wait", c, timeout=60)
        self.guest("sync; echo 3 >/proc/sys/vm/drop_caches")
        with self.pings() as waits:
            for args in ((), ("-f", "--tail", "2000000"), ("--since", "1h", "-t")):
                # Not in this program, which would not get to measure anything meanwhile.
                out = subprocess.run(["sh", "-c", '"$0" logs "$@" | tail -n 1', self.DOCKER, *args, c], env=self.cli, capture_output=True, timeout=60)
                self.assertEqual(out.stdout.split()[-1], b"6000000")
        self.assertLess(max(waits), .2 if not self.APPLE else 1)

    def test_images_of_the_first_version(self):
        """Their configurations were in the list. They get files of their own, so that a damaged list ends no container."""
        self.image("older", ("name", b"older"))
        c = self.container("--name", "bystander", image="older", command=("/busybox", "sleep", "9999"))
        pid = self.state(c, "{{.State.Pid}}")
        self.guest(f"""python3 - <<'P'
import json, os
S = "{self.STORE}/"
all = json.load(open(S + "index.json"))
for m in all:
    if any("older" in n for n in m["names"]):
        m["config"] = json.load(open(S + "configs/" + m["id"][7:])); os.remove(S + "configs/" + m["id"][7:])
json.dump(all, open(S + "index.json", "w"))
P""")
        self.end("docker")
        self.assertEqual(self.docker("run", "--rm", "older", "/busybox", "cat", "/name"), "older")
        self.guest(f"cp {self.STORE}/index.json /root/index.json; echo '[{{' >{self.STORE}/index.json")
        self.end("docker")
        self.assertEqual(self.state(c, "{{.State.Pid}} {{.State.Status}}"), f"{pid} running")
        self.guest(f"cp /root/index.json {self.STORE}/index.json; rm {self.STORE}/index.json.damaged")
        self.end("docker")
        self.docker("rm", "-f", c)
        self.docker("rmi", "older")
        self.until(lambda: "older-" not in self.guest(f"ls {self.STORE}/configs"))

    # ---- What the fourth one has found

    def test_folders_without_end(self):
        """A container can make so many in one another that whoever goes down there ends for lack of memory. The engine does
        not, and nobody else waits until they are deleted."""
        other = self.container("--name", "other")
        engine, clear = self.processes(), lambda: self.guest("pgrep -c boxcrane-clear || true") == "0\n"
        before = self.left()["folders"]
        for more in ((), ("--rm",)):
            self.docker("run", "--name", "deep", "--user", "1000", "-w", "/tmp", *more, UBUNTU, "perl", "-e", 'for (1..100000) { mkdir "d" or die; chdir "d" or die; }; open F, ">f"', timeout=60)
            if not more:
                self.docker("rm", "deep")
            begin = time.monotonic()
            self.docker("restart", "-t", "0", other)
            self.docker("run", "--rm", ALPINE, "true")
            self.assertLess(time.monotonic() - begin, 2)
            self.until(clear, 60)
            self.until(lambda: self.left()["folders"] <= before + 1)
        # Many in one folder, too, and names that the engine itself could think of.
        self.docker("run", "--rm", ALPINE, "sh", "-c", "mkdir -p /a/b /a/~1/~2 /~1; cd /a/b; seq 30000 | xargs touch; for k in $(seq 200); do mkdir -p ~$k/~$k/x; done")
        # A few files that are large, and many containers at once.
        with concurrent.futures.ThreadPoolExecutor(7) as pool:
            list(pool.map(lambda k: self.docker("run", "--name", f"full{k}", ALPINE, "sh", "-c", "mkdir /d; cd /d; seq 1500 | xargs touch; [ $0 != 0 ] || dd if=/dev/zero of=/large bs=1M count=300 2>/dev/null", str(k)), range(60)))
        self.docker("rm", *[f"full{k}" for k in range(60)])
        begin = time.monotonic()
        self.docker("restart", "-t", "0", other)
        self.assertLess(time.monotonic() - begin, 1)
        # Whoever clears up can end, for example when memory runs out. Then another one goes on.
        self.guest("pkill -KILL -x boxcrane-clear || true")
        self.docker("run", "--rm", ALPINE, "true")
        self.until(clear, 30)
        self.docker("run", "--rm", ALPINE, "true")
        self.until(clear, 30)
        self.until(lambda: self.left()["folders"] <= before + 1)
        self.assertEqual(self.processes(), engine)

    def test_groups_without_end(self):
        """With all rights a container can make cgroups in one another. Linux counts them, and they go with it."""
        other = self.container("--name", "other")
        c = self.container("--privileged", image=UBUNTU, command=("perl", "-e", '$n = "g" x 200; chdir "/sys/fs/cgroup" or die; for (1..3000) { mkdir $n or last; chdir $n or last; $k++ } $| = 1; print "$k\\n"; sleep 999'))
        self.until(lambda: self.docker("logs", c))
        self.assertIn(int(self.docker("logs", c)), range(50, 200))
        begin = time.monotonic()
        self.docker("rm", "-f", c)
        self.docker("restart", "-t", "0", other)
        self.assertLess(time.monotonic() - begin, 3)
        self.until(lambda: self.guest(f"ls -d /sys/fs/cgroup/docker/{c} 2>/dev/null || true") == "")

    def test_a_stop_after_a_command(self):
        """What the engine has in a container for the next command is not one of its programs."""
        for _ in range(3):
            c = self.docker("run", "-d", ALPINE, "sh", "-c", "trap 'trap - TERM; kill -TERM $$' TERM; echo ready; while :; do :; done").strip()
            self.addCleanup(self.run_docker, "rm", "-f", c)
            self.until(lambda: "ready" in self.docker("logs", c))
            self.docker("exec", c, "true")
            begin = time.monotonic()
            self.docker("stop", c)
            self.assertLess(time.monotonic() - begin, 5)
        # And one while it clears up.
        c = self.docker("run", "-d", ALPINE, "sh", "-c", "trap 'sleep 1; trap - TERM; kill -TERM $$' TERM; echo ready; while :; do :; done").strip()
        self.addCleanup(self.run_docker, "rm", "-f", c)
        self.until(lambda: "ready" in self.docker("logs", c))
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            begin = time.monotonic()
            stop = pool.submit(self.docker, "stop", c)
            time.sleep(.3)
            self.docker("exec", c, "true")
            stop.result()
        self.assertLess(time.monotonic() - begin, 5)

    def test_slow_followers_of_a_short_log(self):
        """Only one file is kept. Who reads slowly misses some of it, but is not hung up on, and sees no wrong lines."""
        c = self.container("--log-opt", "max-size=20k", command=("sh", "-c", "k=100000; while :; do seq $((k + 1)) $((k + 1000)); k=$((k + 1000)); sleep .01; done"))
        all = [subprocess.Popen([self.DOCKER, "logs", "-f", c], env=self.cli, stdout=subprocess.PIPE) for _ in range(6)]
        time.sleep(3)
        for k, p in enumerate(all):
            last = 0
            for n in range(60_000):
                line = p.stdout.readline().strip()
                self.assertRegex(line, rb"^\d+$", (k, n, p.poll()))
                self.assertGreater(int(line), last)
                last = int(line)
            self.assertIsNone(p.poll())
        for p in all:
            p.kill()
            p.wait()
            p.stdout.close()

    def test_a_log_that_grows_faster_than_one_can_read(self):
        c = self.container(command=("yes",))
        time.sleep(1)
        for _ in range(20):
            self.assertLessEqual(self.docker("logs", "--tail", "10", c).count("y"), 10)
        out = subprocess.run(["sh", "-c", '"$0" logs "$1" | tail -n 1', self.DOCKER, c], env=self.cli, capture_output=True, timeout=40).stdout
        self.docker("rm", "-f", c)
        # Where the log ended when it was asked for, which can be in the middle of a line.
        self.assertIn(out, (b"y\n", b"y"))

    def test_lines_have_one_time(self):
        """However one comes to see them, so that a program can go on with --since where it was."""
        c = self.container(command=("sh", "-c", "while :; do echo x; sleep .02; done"))
        p = subprocess.Popen([self.DOCKER, "logs", "-f", "-t", c], env=self.cli, stdout=subprocess.PIPE)
        time.sleep(1)
        p.kill()
        seen = p.communicate()[0].decode().splitlines()
        self.assertGreater(len(seen), 20)
        self.assertEqual(seen, self.docker("logs", "-t", c).splitlines()[:len(seen)])

    def test_a_registry_that_is_busy_or_elsewhere(self):
        self.image("mine", ("name", b"mine"))
        with self.private_registry() as at:
            self.docker("login", "-u", "me", "--password-stdin", "localhost:5997", data=b'p@ss"word')
            self.addCleanup(self.run_docker, "logout", "localhost:5997")
            for name in ("app", "token/app", "config/app"):
                begin = time.monotonic()
                p = self.run_docker("pull", at + "busy/" + name)
                self.assertLess(time.monotonic() - begin, 10)
                self.assertIn(b"429", p.stderr)
                self.assertIn(b"You have had enough for today", p.stderr)
            self.docker("tag", "mine", at + "moved/app")
            self.docker("push", at + "moved/app")
            self.docker("rmi", at + "moved/app", "mine")
            self.assertEqual(self.docker("run", "--rm", at + "moved/app", "/busybox", "cat", "/name"), "mine")
            self.docker("rmi", at + "moved/app")

    def test_configurations_of_a_wrong_kind(self):
        """Clients could not even show such an image."""
        for config in ({"config": {"Env": [5]}}, {"config": {"Cmd": "text"}}, {"config": {"Labels": {"a": 1}}}, {"config": {"User": 7}}, {"config": []}, {"history": [1]}, {"author": {}}, {"config": {"env": [5]}}, {"config": {"Healthcheck": {"Test": "x"}}}, {"config": {"Volumes": {"/a": 1}}}):
            p = self.run_docker("load", data=archive_of(["odd:1"], [tar_of(("busybox", b"x"))], config))
            self.assertIn(b"not valid", p.stderr + p.stdout, config)
        self.assertEqual(self.docker("images", "-q", "odd"), "")
        for config in ({"config": None}, {"config": {"Env": None, "Labels": None}}, {"history": None}):
            self.docker("load", data=archive_of(["odd:1"], [tar_of(("busybox", b"x"))], config))
            self.docker("inspect", "odd:1")
            self.docker("history", "odd:1")
            self.docker("rmi", "odd:1")

    def test_docker_gives_memory_back(self):
        """One quiet container of Ubuntu, a minute after its start: what the VM takes of the Mac. Only in our own VM."""
        if self.APPLE:
            self.skipTest("Apple's framework does not give memory back")
        self.machine("stop")
        self.rest()
        self.start()
        self.docker("run", "-d", "--rm", "--name", "quiet", UBUNTU, "sleep", "99999")
        self.addCleanup(self.run_docker, "rm", "-f", "quiet")
        time.sleep(60)
        out = subprocess.run(["footprint", str(self.vm()[0])], capture_output=True, text=True).stdout
        n, unit = re.search(r"Footprint: ([\d.]+) (KB|MB|GB)", out).groups()
        self.assertLess(float(n) * {"KB": 1 / 1024, "MB": 1, "GB": 1024}[unit], 120, out[:300])


def all_within(after, before):
    return all(after[k] <= before[k] + (12 if k == "files" else 1) for k in before)
