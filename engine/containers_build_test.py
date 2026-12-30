"""docker build with Boxcrane's own engine, from the Mac and from the workspace, with buildx and the old builder.

    DOCKER=/path/to/docker python3 engine/containers_build_test.py [-k NAME]

As containers_test.py, whose workspace this uses. BUILDX is the folder with docker-buildx, if it is not where the
`docker` command looks for it."""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor

import containers_test as base
from containers_relay import Relay
from containers_test_more import archive_of, tar_of

ALPINE = f"FROM {base.ALPINE}\n"
# Everything at once: stages that need each other, a cache, a secret, arguments, a text in the Dockerfile.
MANY = """# syntax=docker/dockerfile:1
ARG BASE=alpine:3.21
FROM ${BASE} AS builder
ARG WHO=nobody
WORKDIR /src
COPY . .
RUN --mount=type=cache,target=/cache echo x >> /cache/n && wc -l < /cache/n > /src/n
RUN --mount=type=secret,id=token,required=true wc -c < /run/secrets/token > /src/size
RUN echo "$WHO" > /src/who
FROM scratch AS only
COPY --from=builder /src/who /who
FROM alpine:3.21 AS final
COPY --from=builder --chown=1000:1000 /src/who /src/size /out/
RUN <<EOF
set -e
echo text > /out/text
EOF
CMD ["cat", "/out/who", "/out/size", "/out/text"]
"""


class Builds(base.Containers):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        plugins = Path(cls.cli["HOME"]) / ".docker/cli-plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        folders = [os.environ.get("BUILDX", ""), Path.home() / ".docker/cli-plugins", "/usr/local/lib/docker/cli-plugins", "/opt/homebrew/lib/docker/cli-plugins"]
        for name in ("docker-buildx", "docker-compose"):
            found = next((Path(f) / name for f in folders if f and (Path(f) / name).exists()), None)
            if found and not (plugins / name).exists():
                (plugins / name).symlink_to(found.resolve())
        if not (plugins / "docker-buildx").exists():
            raise unittest.SkipTest("docker buildx is not installed on this Mac")

    def folder(self, files):
        d = Path(tempfile.mkdtemp(prefix="build-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        for name, data in files.items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        return d

    def build(self, files, *args, old=False, code=0, data=None, timeout=60):
        """From the Mac. Answers all that it has printed. The image is called `built`."""
        d = files if isinstance(files, Path) else self.folder(files)
        env = {**self.cli, "DOCKER_BUILDKIT": "0" if old else "1"}
        p = subprocess.run([base.DOCKER, "build", *([] if old else ["--progress", "plain"]), "-t", "built", *args, *([] if data is not None else [str(d)])], env=env, input=data, capture_output=True, timeout=timeout)
        said = (p.stdout + p.stderr).decode(errors="replace")
        self.assertEqual(p.returncode, code, said[-2500:])
        return said

    def look(self, command, image="built"):
        return self.docker("run", "--rm", "--network", "none", image, "sh", "-c", command)

    def in_workspace(self, files, *args, old=False):
        """The same with the client of the workspace."""
        d = f"/root/build-{time.time_ns()}"
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as t:
            for name, text in files.items():
                i = tarfile.TarInfo(name); i.size = len(text.encode()); i.mode = 0o644; t.addfile(i, io.BytesIO(text.encode()))
        self.guest(f"mkdir {d}; tar -C {d} -xf -", data=out.getvalue())
        self.addCleanup(self.guest, f"rm -r {d}")
        words = " ".join(a.replace("DIR", d) for a in args)
        return self.guest(f"cd {d}; DOCKER_BUILDKIT={0 if old else 1} docker build -t built {words} . 2>&1")

    def left(self):
        """Sandboxes, folders and mounts of builds that are still there."""
        return self.guest("ls /sys/fs/cgroup/boxcrane-build 2>/dev/null | grep ^build; ls /var/lib/boxcrane/docker/containers | grep ^build; grep boxcrane/build /proc/mounts; true")

    def wait_for(self, what, seconds=10):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, "that took too long")
            time.sleep(.05)

    def kill_vm(self):
        """Only the one that has the disk of this workspace open: others may have a VM of the same name."""
        pids = subprocess.run(["/usr/sbin/lsof", "-t", "--", str(Path(self.socket).parent / "root.img")], capture_output=True, text=True).stdout.split()
        self.assertTrue(pids)
        for pid in pids:
            os.kill(int(pid), signal.SIGKILL)
        time.sleep(1)

    # ---- What comes out

    def test_layers_and_capabilities(self):
        """As test_docker_build in machine_test.py: later layers write into folders of earlier ones, and attributes stay."""
        busybox = self.guest("cd /opt/boxcrane && tar -c busybox | base64 -w0")
        import base64
        files = {"base.tar": base64.b64decode(busybox), "package.json": "one\n", "server.js": "two\n", "Dockerfile": """FROM scratch
ADD base.tar /
WORKDIR /app
COPY package.json ./
RUN ["/busybox", "cp", "package.json", "installed"]
COPY . .
RUN ["/busybox", "touch", "installed"]
CMD ["/busybox", "cat", "installed", "server.js"]
"""}
        for old in (False, True):
            with self.subTest(old=old):
                self.build(files, "--no-cache", old=old)
                self.assertEqual(self.docker("run", "--rm", "--network", "none", "built"), "one\ntwo\n")
        # The three empty folders come with the first command, as with Docker.
        said = self.docker("run", "--rm", "--network", "none", "--entrypoint", "/busybox", "built", "find", "/", "-maxdepth", "1", "-mindepth", "1")
        self.assertEqual(sorted(said.split()), ["/app", "/busybox", "/dev", "/etc", "/proc", "/sys"])
        layers = self.guest("cd /var/lib/boxcrane/docker/layers; for l in $(python3 -c \"import json; print(' '.join([m for m in json.load(open('../index.json')) if 'docker.io/library/built:latest' in m['names']][0]['layers']))\"); do find $l -mindepth 1 -printf '%P '; echo; done")
        self.assertEqual([sorted(l.split()) for l in layers.splitlines()], [["busybox"], ["app"], ["app", "app/package.json"], ["app", "app/installed", "dev", "proc", "sys"], ["app", "app/Dockerfile", "app/base.tar", "app/package.json", "app/server.js"], ["app", "app/installed"]])
        # A capability of a file goes through COPY and into other layers.
        self.build({"Dockerfile": f"FROM {base.UBUNTU} AS a\nRUN cp /bin/true /tool && perl -e 'my ($f, $c, $n, $v, $w) = (\"/tool\", \"security.capability\", \"user.note\", pack(\"V5\", 0x02000001, 0x2000, 0, 0, 0), \"hi\"); syscall(5, $f, $c, $v, 20, 0) == 0 or die $!; syscall(5, $f, $n, $w, 2, 0) == 0 or die $!'\nFROM {base.UBUNTU}\nCOPY --from=a /tool /copied\nRUN mv /copied /moved\n"})
        self.assertEqual(self.docker("run", "--rm", "--network", "none", "built", "perl", "-e", 'my ($b, $f, $c, $u) = ("\\0" x 99, "/moved", "security.capability", "user.note"); my $n = syscall(8, $f, $c, $b, 99); print unpack("H*", substr($b, 0, $n)); $n = syscall(8, $f, $u, $b, 99); print " ", substr($b, 0, $n)'), "0100000200200000000000000000000000000000 hi")

    def test_everything_at_once(self):
        """Stages, a cache, a secret, arguments and a target, with both builders' clients of the Mac and the workspace."""
        who = f"me{time.time_ns()}"
        files = {"Dockerfile": MANY, "a": "a", "token": "sesame-7351", ".dockerignore": "token\n"}
        d = self.folder(files)
        said = self.build(d, "--build-arg", f"WHO={who}", "--secret", f"id=token,src={d}/token")
        self.assertEqual(self.docker("run", "--rm", "--network", "none", "built"), f"{who}\n11\ntext\n")
        self.assertEqual(self.look("ls -ln /out | awk 'NR > 1 {print $3, $4, $9}'"), "1000 1000 size\n0 0 text\n1000 1000 who\n")
        self.assertNotIn("sesame", said)
        self.assertEqual(self.guest("grep -rl sesame-7351 /var/lib/boxcrane /run/boxcrane /var/log /tmp; true"), "")
        said = self.build(d, "--build-arg", f"WHO={who}", "--secret", f"id=token,src={d}/token")
        self.assertEqual(said.count("CACHED"), 9, said)
        # Only what the target needs is built, and a stage of which only a file is there cannot run anything.
        said = self.build(d, "--target", "only", "--build-arg", f"WHO={who}", "--secret", f"id=token,src={d}/token")
        self.assertNotIn("[final", said)
        self.assertEqual(json.loads(self.docker("image", "inspect", "built"))[0]["RootFS"]["Layers"].__len__(), 1)
        self.assertIn("secret token: not found", self.build(d, "--no-cache", code=1))
        self.in_workspace(files, "--build-arg", f"WHO=guest{who}", "--secret", "id=token,src=DIR/token")
        self.assertEqual(self.docker("run", "--rm", "--network", "none", "built"), f"guest{who}\n11\ntext\n")

    def test_the_old_builder(self):
        files = {"Dockerfile": ALPINE + "ARG X=1\nWORKDIR /w\nCOPY . .\nRUN echo $X > x; ls | sort > ls\nLABEL a=b\nCMD [\"cat\", \"x\", \"ls\"]\n", "f": "f", "hidden.log": "h", ".dockerignore": "*.log\n"}
        for build in (self.build, self.in_workspace):
            with self.subTest(client=build.__name__):
                said = build(files, "--build-arg", f"X=x{time.time_ns()}", old=True)
                self.assertRegex(said, r"Step 1/7 : FROM alpine:3.21")
                self.assertRegex(said, r"Successfully built [0-9a-f]{12}\nSuccessfully tagged built:latest")
                self.assertRegex(self.docker("run", "--rm", "--network", "none", "built"), r"^x\d+\nDockerfile\nf\nls\nx\n$")
        # Both builders have one cache.
        d = self.folder(files)
        self.build(d, "--build-arg", "X=same")
        self.assertIn("Using cache", self.build(d, "--build-arg", "X=same", old=True))
        self.assertIn("returned a non-zero code: 3", self.build({"Dockerfile": ALPINE + "RUN exit 3\n"}, old=True, code=3))
        self.assertRegex(self.build(d, "-q", old=True), r"^sha256:[0-9a-f]{64}\n")

    def test_only_what_has_changed_is_built(self):
        d = self.folder({"Dockerfile": ALPINE + "COPY a /a\nRUN echo first\nCOPY dir /dir\nRUN ls -R /dir > /ls\n", "a": str(time.time_ns()), "dir/x": "1", "dir/y": "2"})
        cached = lambda said: re.findall(r"#\d+ \[(\d)/5\][^\n]*\n#\d+ CACHED", said)
        self.assertEqual(cached(self.build(d)), ["1"])
        self.assertEqual(cached(self.build(d)), ["1", "2", "3", "4", "5"])
        (d / "dir/y").write_text("3")
        self.assertEqual(cached(self.build(d)), ["1", "2", "3"])
        # A new time alone changes nothing, and neither does a file that nothing copies.
        os.utime(d / "a", (1, 1)); (d / "other").write_text("x")
        self.assertEqual(cached(self.build(d)), ["1", "2", "3", "4", "5"])
        (d / "dir/x").unlink(); (d / "dir/new").mkdir(); (d / "dir/link").symlink_to("y")
        self.assertEqual(cached(self.build(d)), ["1", "2", "3"])
        self.assertEqual(self.look("cat /ls"), "/dir:\nlink\nnew\ny\n\n/dir/new:\n")
        os.chmod(d / "dir/y", 0o755)
        self.assertEqual(cached(self.build(d)), ["1", "2", "3"])
        self.assertEqual(cached(self.build(d, "--no-cache")), ["1"])
        # The same size and time, but another content under another name of the same file.
        self.assertIn("exit code: 5", self.build({"Dockerfile": ALPINE + "RUN echo said; exit 5\n"}, code=1))

    def test_nothing_old_on_top_of_something_new(self):
        """The same command can make other files. What was built on the old ones does not fit any more."""
        d = self.folder({"Dockerfile": f"FROM {base.ALPINE} AS a\nRUN echo {time.time_ns()}; cat /proc/sys/kernel/random/uuid > /id\nRUN cp /id /next\nFROM {base.ALPINE}\nCOPY --from=a /id /next /\nRUN --mount=from=a,target=/m cat /m/id > /mounted\nRUN cat /id > /last\n"})
        see = lambda: self.look("cat /id /next /mounted /last").split()
        self.build(d)
        first = see()
        self.assertEqual(len(set(first)), 1, first)
        self.assertEqual(self.build(d).count("CACHED"), 7)
        self.build(d, "--no-cache-filter", "a")
        second = see()
        self.assertEqual(len(set(second)), 1, second)
        self.assertNotEqual(first, second)
        # Only the first step is forgotten.
        self.guest("cd /var/lib/boxcrane/docker/build/cache; for f in *; do grep -q '\"layer\":\"' $f; done; ls -t | head -5 | xargs rm")
        self.build(d)
        self.assertEqual(len(set(see())), 1)

    def test_the_cache_knows_the_difference(self):
        """Whatever a step can see counts. All of this was compared with Docker's engine."""
        def sees(d, *args):
            self.build(d, *args)
            return self.look("cat /n").strip()
        # Files that change and get back their old size and time.
        d = self.folder({"Dockerfile": ALPINE + "COPY v /n\n"})
        for text in ("1.8", "1.10", "2.0", "1.10", "1.8"):
            (d / "v").write_text(text)
            os.utime(d / "v", (1_600_000_000, 1_600_000_000))
            self.assertEqual(sees(d), text)
        d = self.folder({"Dockerfile": ALPINE + "COPY now/v /n\n", "one/v": "aaa", "two/v": "bbb"})
        for name, text in (("one", "aaa"), ("two", "bbb"), ("one", "aaa")):
            os.utime(d / name / "v", (1_600_000_000, 1_600_000_000))
            (d / "now").unlink(missing_ok=True)
            (d / "now").symlink_to(name)
            self.assertEqual(sees(d), text)
        # What is no part of the command.
        d = self.folder({"Dockerfile": ALPINE + "RUN (grep -c myhost /etc/hosts; df -m /dev/shm | awk 'END {print $2}') | xargs > /n\n"})
        self.assertEqual([sees(d), sees(d, "--add-host", "myhost:10.1.2.3"), sees(d, "--shm-size", "128m"), sees(d)], ["0 64", "1 64", "0 128", "0 64"])
        # An archive keeps its owners unless somebody else is named, also if that is root.
        with tarfile.open(fileobj=(data := io.BytesIO()), mode="w") as t:
            i = tarfile.TarInfo("f"); i.uid = i.gid = 1001; t.addfile(i)
        for flag, owner in (("", "1001"), ("--chown=0:0 ", "0"), ("", "1001"), ("--chown=5 ", "5"), ("--chown=0:0 ", "0")):
            self.build({"Dockerfile": ALPINE + f"ADD {flag}a.tar /t/\n", "a.tar": data.getvalue()})
            self.assertEqual(self.look("stat -c %u /t/f").strip(), owner, flag)
        step = ALPINE + "RUN --mount=%s sh -c '%s' > /n\n"
        for command, *kinds in (("touch /m/new 2>/dev/null && echo rw || echo ro", ("target=/m", "ro"), ("target=/m,rw", "rw")), ("cat /run/secrets/k 2>/dev/null | wc -c", ("type=secret,id=k", "0"), ("type=secret,id=k,required=true", "4"))):
            d = self.folder({"k": "tok\n"})
            for mount, text in kinds:
                f = self.folder({"Dockerfile": step % (mount, command)}) / "Dockerfile"
                self.assertEqual(sees(d, "-f", str(f), *(["--secret", f"id=k,src={d / 'k'}"] if "required" in mount else [])), text)

    def test_a_folder_that_is_made_again(self):
        """The working folder looks as before, in the same second, but it is another one, and empty."""
        for n in range(3):
            self.build({"Dockerfile": ALPINE + f"WORKDIR /app/b\nRUN echo {time.time_ns()} | tee /app/f > /app/b/f\nRUN rm -rf /app && mkdir -p /app/b\n"})
            self.assertEqual(self.look("find /app"), "/app\n/app/b\n")
        self.build({"Dockerfile": f"FROM {base.UBUNTU}\nWORKDIR /app\nRUN perl -e 'my ($f, $n, $v) = (\"/app\", \"user.note\", \"hi\"); syscall(5, $f, $n, $v, 2, 0) == 0 or die $!'\n"})
        self.assertEqual(self.docker("run", "--rm", "--network", "none", "built", "perl", "-e", 'my ($b, $f, $u) = ("\\0" x 9, "/app", "user.note"); my $n = syscall(8, $f, $u, $b, 9); print substr($b, 0, $n)'), "hi")

    def test_a_client_that_does_not_read(self):
        """Each question makes an answer. Nobody else waits for this client, and it cannot fill the memory."""
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.connect(self.socket)
        s.sendall(b"POST /grpc HTTP/1.1\r\nHost: d\r\nConnection: Upgrade\r\nUpgrade: h2c\r\n\r\nPRI * HTTP/2.0\r\n\r\nSM\r\n\r\n\0\0\0\4\0\0\0\0\0")
        s.settimeout(1.5)
        sent, ping = 0, b"\0\0\x08\6\0\0\0\0\0" + b"12345678"
        with self.assertRaises(socket.timeout):
            while sent < 400_000_000:
                s.sendall(ping * 60_000)
                sent += len(ping) * 60_000
        self.build({"Dockerfile": ALPINE + f"RUN echo {time.time_ns()}; seq 100000\n"})
        self.assertLess(int(self.guest("ps -C boxcrane-build -o rss= --sort=-rss | head -1")), 60_000)

    def test_clients_that_leave_at_the_end(self):
        """At the moment in which the engine gets their image. The builder once lost count, and took all builds along."""
        steady = self.begin(self.folder({"Dockerfile": ALPINE + "RUN echo started; sleep 14\n"}))
        builder = self.guest("pgrep -of '^boxcrane-build build'")
        end = time.time() + 10
        def leave(k):
            d = self.folder({"Dockerfile": ALPINE + "ARG N\nLABEL n=$N\n"})
            while time.time() < end:
                p = subprocess.Popen([base.DOCKER, "build", "--progress", "rawjson", "--build-arg", f"N={time.time_ns()}", "-t", f"left{k}", str(d)], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                for line in p.stderr:
                    if b"exporting" in line:
                        break
                p.kill(); p.wait(); p.stderr.close()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(leave, range(8)))
        self.assertEqual(self.guest("pgrep -of '^boxcrane-build build'"), builder)
        self.assertEqual(steady.wait(20), 0)

    def test_as_docker_does_it(self):
        """What Docker's own engine makes of the same, asked on 2026-12-30. Each of these once came out in another way."""
        def sees(dockerfile, look, files=(), *args):
            self.build({"Dockerfile": dockerfile, **dict(files)}, *args)
            return self.look(look).split()
        a = ALPINE
        cases = [
            ("a target that is a link", a + "RUN mkdir /real /dir && echo old > /real/f && ln -s /real/f /dir/f && ln -s /real/f /l && ln -s /data/www /www\nCOPY f /dir/\nCOPY f /l\nCOPY f /www/\nRUN --mount=type=tmpfs,target=/www/t true\n",
             "cat /dir/f /real/f /data/www/f; ls -d /data/www/* /l; [ -L /dir/f ] || echo file; [ -L /l ] && echo link", {"f": "new\n"}, "new new new /data/www/f /l file link".split()),
            ("modes in letters", a + "COPY --chmod=u=rwX,go=rX d /d\nCOPY --chmod=700 d/f /new/deep/f\nCOPY --chmod=go-r d/f /f\n", "stat -c '%n %a' /d /d/f /new /new/deep /new/deep/f /f", {"d/f": ""},
             "/d 755 /d/f 644 /new 700 /new/deep 700 /new/deep/f 700 /f 600".split()),
            ("folders of any depth", a + "COPY --parents **/p.json /1/\nCOPY --parents ./a/./**/p.json /2/\n", "cd /; find 1 2 -type f | sort", {"p.json": "", "a/p.json": "", "a/b/c/p.json": "", "a/q": ""},
             "1/a/b/c/p.json 1/a/p.json 1/p.json 2/b/c/p.json 2/p.json".split()),
            ("caches", a + "RUN --mount=type=cache,id=ID,target=/c echo 1 > /c/f; mkdir -p /c/s; echo 3 > /c/s/g\nRUN --mount=type=cache,id=ID,target=/c,uid=5,mode=0700 (ls /c; stat -c '%u %a' /c) > /o\nRUN --mount=type=cache,id=ID,source=s,target=/c cat /c/g >> /o\n"
             "RUN --mount=type=cache,id=ID,sharing=locked,target=/a --mount=type=cache,id=ID,sharing=locked,target=/b echo 4 > /a/h && cat /b/h >> /o\n".replace("ID", f"id{time.time_ns()}"), "cat /o", {}, "5 700 3 4".split()),
            ("files of the machine", a + "RUN echo mine > /etc/hostname; echo x > /etc/hosts\nWORKDIR /gone\nRUN rm -rf /gone\nRUN true\nFROM alpine:3.21\nCOPY --from=0 / /all\n", "cat /all/etc/hostname; grep -c x /all/etc/hosts; ls -d /all/gone", {}, None),
            ("a file that may be written", a + "RUN --mount=type=bind,source=f,target=/etc/motd,rw echo more >> /etc/motd && cat /etc/motd > /o\n", "cat /o; grep -c more /etc/motd; true", {"f": "one\n"}, "one more 0".split()),
            ("steps that need each other", a + "RUN echo a > /f\nFROM alpine:3.21 AS b\nONBUILD COPY --from=0 /f /g\nFROM b\nARG TARGETSTAGE\nRUN echo $TARGETSTAGE > /t\n", "cat /g /t", {}, "a default".split()),
            ("other names for files", a + "RUN mkdir -p /d/e /real && echo A > /d/a && ln /d/a /d/b && ln /d/a /d/e/c && ln -s /real /t\nFROM scratch AS s\nCOPY --from=0 /d /d\nFROM alpine:3.21\nRUN mkdir /real && ln -s /real /t\nCOPY --from=s /d /t/\nCOPY --from=s /d/a /d/b /u/\n",
             "stat -c '%h' /t/a /t/e/c /u/a", {}, "3 3 1".split()),
            ("one file in the place of another", a + "RUN mkdir /d /x && echo A > /d/a && ln /d/a /d/c && echo B > /x/a\nFROM alpine:3.21\nCOPY --from=0 /d/a /x/a /d/c /t/\n", "cat /t/a /t/c", {}, "B A".split()),
            ("--exclude", a + "COPY --exclude=/a --exclude=s --exclude=!s/k d /1/\nCOPY --parents --exclude=d/s d /2/\nCOPY --parents --exclude=s ./d/./* /3/\nCOPY --exclude=a d/a /4/\n", "cd /; find [1234] -type f | sort", {"d/a": "", "d/s/k": "", "d/s/l": ""},
             "1/a 1/s/k 2/d/a 3/a 4/a".split()),
            ("names of arguments alone", "ARG G=g\n" + a + "ENV E=e\nARG L=x M=y G=own\nARG L E G\nARG N\nRUN echo $L $M $G $E ${N-none} > /o\n", "cat /o", {}, "x y g e none".split()),
            ("texts in ONBUILD", a.strip() + " AS p\nENV W=who\nONBUILD COPY <<EOF /m\nhello $W\n  two\nEOF\nONBUILD COPY <<-'EOF' /n\n\t$W\n\tEOF\n"
             "ONBUILD RUN <<A cat > /r && cat <<B >> /r\nfrom $W\nA\nb\nB\nFROM p\n", "cat /m /n /r", {}, "hello who two $W from who b".split()),
            ("names that end in dots", a + "WORKDIR /w/v\nCOPY f /name..\nCOPY f /d/..\nCOPY f /e/x../\nCOPY f ..\n", "cd /; for f in name.. f e/x../f w/f; do [ -f $f ] && echo $f; done", {"f": ""}, "name.. f e/x../f w/f".split()),
            ("limits", a + "RUN ulimit -n > /o\n", "cat /o", {}, ["99"], "--ulimit", "nofile=99:200"),
        ]
        for name, dockerfile, look, files, expected, *args in cases:
            with self.subTest(name):
                if expected is None:
                    self.build({"Dockerfile": dockerfile, **files})
                    self.assertEqual(self.docker("run", "--rm", "--network", "none", "built", "sh", "-c", look + "; true").split(), ["mine", "0", "/all/gone"])
                else:
                    self.assertEqual(sees(dockerfile, look, files, *args), expected)

    def test_caches_that_begin_with_files(self):
        """RUN --mount=type=cache,from= runs again when those files change, and not when only the cache has another name."""
        step = "RUN --mount=type=cache,from=0,source=/s,target=/c%s cat /c/f > /o; head -c 9 /dev/urandom | od -tx1 >> /o\n"
        d = self.folder({"Dockerfile": ALPINE + "COPY f /s/f\n" + ALPINE + step % ",id=a", "f": "one"})
        seen = []
        for text, more in (("one", ",id=a"), ("two", ",id=a"), ("one", ",id=b"), ("one", ",id=b,uid=5")):
            (d / "f").write_text(text + "\n")
            (d / "Dockerfile").write_text(ALPINE + "COPY f /s/f\n" + ALPINE + step % more)
            self.build(d)
            seen.append(self.look("cat /o"))
        self.assertEqual([s.split()[0] for s in seen], ["one", "two", "one", "one"])
        self.assertEqual((seen[0] == seen[2], seen[0] == seen[3]), (True, False))
        d = self.folder({"Dockerfile": ALPINE + f"RUN --mount=type=cache,from=other,id={time.time_ns()},target=/c cat /c/f > /o\n", "other/f": ""})
        for text in ("first", "second"):
            (d / "other/f").write_text(text)
            self.build(d, "--build-context", f"other={d / 'other'}")
            self.assertEqual(self.look("cat /o"), text)

    def test_other_names_for_files(self):
        """Files of the client with several names, and names that are no text."""
        d = self.folder({"Dockerfile": ALPINE + "COPY c /c\n", "c/a": "one"})
        os.link(d / "c/a", d / "c/b")
        self.build(d)
        self.assertEqual(self.look("cat /c/a /c/b"), "oneone")
        (d / "c/a").write_text("two!")
        self.build(d)
        self.assertEqual(self.look("cat /c/a /c/b"), "two!two!")
        (d / "c/b").unlink(); (d / "c/b").write_text("three")
        self.build(d)
        self.assertEqual(self.look("cat /c/a /c/b"), "two!three")
        # It was another name, and is a file of its own with the same size and time.
        for name in "a", "b":
            (d / "c" / name).unlink()
        (d / "c/a").write_text("four"); os.link(d / "c/a", d / "c/b"); os.utime(d / "c/a", (1_600_000_000, 1_600_000_000))
        self.build(d)
        (d / "c/b").unlink(); (d / "c/b").write_text("five"); os.utime(d / "c/b", (1_600_000_000, 1_600_000_000))
        self.build(d)
        self.assertEqual(self.look("cat /c/a /c/b"), "fourfive")
        # The same content, mode and time in all of these, and still they are one file or two.
        for one in (False, True, False, True):
            for name in "a", "b":
                (d / "c" / name).unlink()
            (d / "c/a").write_text("the same")
            os.link(d / "c/a", d / "c/b") if one else (d / "c/b").write_text("the same")
            for name in "a", "b":
                os.utime(d / "c" / name, (1_600_000_000, 1_600_000_000))
            self.build(d)
            self.assertEqual(self.look("stat -c %h /c/a /c/b").split(), ["2", "2"] if one else ["1", "1"])
        for byte in ("376", "377"):
            self.build({"Dockerfile": ALPINE + f"RUN mkdir /o; touch \"/o/$(printf '\\{byte}')\"\n{ALPINE}COPY --from=0 /o /o\nCOPY --from=0 /o/* /p/\n"})
            self.assertEqual(self.look("cd /; for f in o/* p/*; do printf '%s' $f | od -An -to1; done").split(), ["157", "057", byte, "160", "057", byte])

    def test_archives_of_all_kinds(self):
        """With holes, packed with zstd, for which the workspace has no program, and one that says that a file is gone."""
        d = f"/root/kinds-{time.time_ns()}"
        self.addCleanup(self.guest, f"rm -r {d}")
        self.guest(f"""mkdir {d}; cd {d}; python3 - <<'E'
import ctypes, subprocess
f = open('s', 'wb'); f.seek(1 << 20); f.write(b'middle'); f.seek(3 << 20); f.write(b'end'); f.close()
for v in ('0.0', '0.1', '1.0'): subprocess.run(['tar', '--format=posix', '--sparse-version=' + v, '-S', '-cf', v + '.tar', 's'], check=True)
z = ctypes.CDLL('libzstd.so.1'); data = open('1.0.tar', 'rb').read(); room = ctypes.create_string_buffer(len(data) + 1000); z.ZSTD_compress.restype = ctypes.c_size_t
n = z.ZSTD_compress(room, ctypes.c_size_t(len(room)), data, ctypes.c_size_t(len(data)), 3); open('z.tar.zst', 'wb').write(room.raw[:n])
E
mkdir k; touch k/.wh.gone k/new k/.wh..wh..opq; tar -cf k.tar k/new k/.wh.gone k/.wh..wh..opq; printf 'FROM alpine:3.21\nADD 0.0.tar /a/\nADD 0.1.tar /b/\nADD 1.0.tar /c/\nADD z.tar.zst /d/\nCOPY s /e/\nRUN mkdir /k && touch /k/gone /k/before\nADD k.tar /\n' > Dockerfile; docker build -q -t kinds .""")
        self.assertEqual(self.look("md5sum /[abcde]/s | cut -d' ' -f1 | uniq -c | wc -l; stat -c %s /d/s; ls -A /k", "kinds").split(), ["1", str((3 << 20) + 3), "new"])
        # Pipes keep their whole mode. An archive that is packed and cut is no shorter archive, even if it is cut between two files.
        def packed(*entries):
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w") as t:
                for name, kind, mode, data in entries:
                    i = tarfile.TarInfo(name); i.type, i.mode, i.uid, i.size = kind, mode, 5, len(data); t.addfile(i, io.BytesIO(data))
            return out.getvalue()
        self.build({"Dockerfile": ALPINE + "ADD p.tar /p/\n", "p.tar": packed(("p", tarfile.FIFOTYPE, 0o6755, b""))})
        self.assertEqual(self.look("stat -c '%a %u' /p/p").split(), ["6755", "5"])
        whole = packed(*((n, tarfile.REGTYPE, 0o644, b"x" * 3000) for n in "abc"))
        z = zlib.compressobj(0, zlib.DEFLATED, 31)
        self.build({"Dockerfile": ALPINE + "ADD c.tgz /c/\n", "c.tgz": (z.compress(whole) + z.flush())[:15 + 2 * 3584]}, code=1)
        # The same for zstd: a frame of two blocks, and the first one has two whole files.
        block = lambda data, last: (len(data) << 3 | last).to_bytes(3, "little") + data
        frame = b"\x28\xb5\x2f\xfd\x00\x58" + block(whole[:2 * 3584], 0)
        self.build({"Dockerfile": ALPINE + "ADD c.tar.zst /c/\n", "c.tar.zst": frame}, code=1)
        self.build({"Dockerfile": ALPINE + "ADD c.tar.zst /c/\n", "c.tar.zst": frame + block(whole[2 * 3584:], 1)})
        self.assertEqual(self.look("ls /c").split(), ["a", "b", "c"])
        # Before there were folders in archives, a / at the end of a name said so.
        old = bytearray(packed(("d", tarfile.REGTYPE, 0o750, b""), ("d/x", tarfile.REGTYPE, 0o640, b"x")))
        old[1], old[156] = ord("/"), 0
        old[148:156] = b"%06o\0 " % (sum(old[:148]) + 8 * 32 + sum(old[156:512]))
        self.build({"Dockerfile": ALPINE + "ADD d.tar /o/\n", "d.tar": bytes(old)})
        self.assertEqual(self.look("stat -c '%F %a' /o/d /o/d/x").splitlines(), ["directory 750", "regular file 640"])
        device = tarfile.TarInfo("c")
        device.type, device.devmajor, device.devminor = tarfile.CHRTYPE, 300, 70000
        self.build({"Dockerfile": ALPINE + "ADD c.tar /o/\n", "c.tar": device.tobuf(tarfile.USTAR_FORMAT) + bytes(1024)})
        self.assertEqual(self.look("stat -c '%t %T' /o/c").split(), ["12c", "11170"])
        # A pipe in the place of a file that says how to build would never end.
        for name in "Dockerfile", ".dockerignore":
            context = packed(*((n, tarfile.FIFOTYPE if n == name else tarfile.REGTYPE, 0o644, b"" if n == name else data) for n, data in (("Dockerfile", ALPINE.encode()), (".dockerignore", b""))))
            for old in (False, True):
                if name == "Dockerfile" or old:
                    self.assertIn("that is no file", self.build({}, "-", data=context, old=old, code=1))

    def test_no_cache_means_none(self):
        """--no-cache also begins with empty folders for --mount=type=cache, once for all steps of a build."""
        step = "RUN --mount=type=cache,id=none-%d,target=/c echo %%s >> /c/x; cat /c/x > /%%s\n" % time.time_ns()
        d = self.folder({"Dockerfile": ALPINE + step % ("a", "1") + step % ("b", "2")})
        for args in ((), ("--no-cache",), ()):
            self.build(d, *args)
            self.assertEqual(self.look("cat /2").split(), ["a", "b"])
        # The same for the stages that --no-cache-filter names.
        f = self.folder({"Dockerfile": f"FROM {base.ALPINE} AS one\nARG W\n" + "RUN --mount=type=cache,id=some-%d,target=/c echo $W >> /c/x; cat /c/x > /1\nFROM one AS two\n" % time.time_ns()})
        for n, stage, expected in ((1, "two", "1"), (2, "one", "2"), (3, "two", "2 3")):
            self.build(f, "--no-cache-filter", stage, "--build-arg", f"W={n}")
            self.assertEqual(self.look("cat /1").split(), expected.split())
        (d / "Dockerfile").write_text(ALPINE + step % ("c", "1") + step % ("b", "2"))
        self.build(d)
        self.assertEqual(self.look("cat /2").split(), ["a", "b", "c", "b"])

    def test_ignored_files_of_every_folder(self):
        d = self.folder({"Dockerfile": ALPINE + "COPY --from=more / /m/\nCOPY . /c/\n", "f": "", ".dockerignore": "f\n", "other/f": "", "other/secret": "", "other/.dockerignore": "**/secret\n"})
        self.build(d, "--build-context", f"more={d / 'other'}")
        self.assertEqual(self.look("cd /; find c m -type f | sort").split(), ["c/.dockerignore", "c/Dockerfile", "c/other/.dockerignore", "c/other/f", "c/other/secret", "m/.dockerignore", "m/f"])

    def test_a_context_in_the_place_of_a_name(self):
        """All names of an image count, and a stage with that name is replaced."""
        d = self.folder({"o/f": "other", "Dockerfile": f"FROM {base.ALPINE} AS Dep\nRUN echo stage > /f\n{ALPINE}COPY --from=Dep /f /1\nCOPY --from=0 /f /2\nCOPY --from=nothing.invalid/x:latest /f /3\nCOPY --from=docker.io/library/nothing-here /f /4\n"})
        self.build(d, *(a for name in ("dep", "nothing.invalid/x", "nothing-here") for a in ("--build-context", f"{name}={d / 'o'}")))
        self.assertEqual(self.look("cat /1 /2 /3 /4"), "other" * 4)

    def test_builds_that_begin_with_each_other(self):
        """`service:` in Compose, and targets of docker buildx bake."""
        d = self.folder({"base/Dockerfile": ALPINE + "ARG N\nENV E=env\nRUN echo base $N > /b\n", "app/Dockerfile": "FROM base\nCOPY --from=other /b /o\nRUN cat /b /o > /all; echo $E >> /all\n"})
        target = lambda **k: {"context": "base", **k}
        (d / "docker-bake.json").write_text(json.dumps({"target": {"one": target(args={"N": "1"}), "two": target(args={"N": "2"}, tags=["built-two"]), "app": {"context": "app", "tags": ["built"], "contexts": {"base": "target:one", "other": "target:two"}}}}))
        for _ in range(2):
            p = subprocess.run([base.DOCKER, "buildx", "bake", "--progress", "plain", "app", "two"], cwd=d, env=self.cli, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr[-2000:])
            self.assertEqual(self.look("cat /all").split(), ["base", "1", "base", "2", "env"])
        if (Path(self.cli["HOME"]) / ".docker/cli-plugins/docker-compose").exists():
            (d / "compose.yaml").write_text("services:\n  one: {image: built-two, build: {context: base, args: {N: '5'}}}\n  app: {image: built, build: {context: app, additional_contexts: {base: 'service:one', other: 'service:one'}}}\n")
            self.docker("compose", "-f", str(d / "compose.yaml"), "build", timeout=90)
            self.assertEqual(self.look("cat /all").split(), ["base", "5", "base", "5", "env"])

    def test_much_output_fills_no_memory(self):
        """What builds print is kept for those who come late, but not all of it."""
        d = self.folder({"Dockerfile": ALPINE + "".join(f"RUN --network=none head -c 1900000 /dev/zero | tr '\\0' x | fold -w 99; echo {k} {time.time_ns()}\n" for k in range(40))})
        with ThreadPoolExecutor(3) as pool:
            for p in pool.map(lambda k: subprocess.run([base.DOCKER, "build", "-q", "-t", f"built{k}", "--build-arg", f"HTTP_PROXY={k}", str(d)], env=self.cli, capture_output=True, timeout=120), range(3)):
                self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertLess(int(self.guest("ps -C boxcrane-build -o rss= --sort=-rss | head -1")), 80_000)

    def test_what_is_no_dockerfile(self):
        """Another frontend, or all steps at once as buildctl sends them: whoever asks for that hears that it does not work."""
        field = lambda n, text: bytes([n << 3 | 2, len(text)]) + text
        frame = lambda kind, flags, stream, data: len(data).to_bytes(3, "big") + bytes([kind, flags]) + stream.to_bytes(4, "big") + data
        path = b"/moby.buildkit.v1.Control/Solve"
        head = b"\x83\x86\x44" + bytes([len(path)]) + path + b"\x5f\x10application/grpc\x40\x02te\x08trailers"
        for what in (field(6, b"custom.v0"), field(6, b"gateway.v0"), field(2, b"\x0a\x02hi")):
            question = field(1, b"name%d" % time.time_ns()) + what
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(5)
                s.connect(self.socket)
                s.sendall(b"POST /grpc HTTP/1.1\r\nHost: d\r\nConnection: Upgrade\r\nUpgrade: h2c\r\n\r\nPRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + frame(4, 0, 0, b"")
                    + frame(1, 4, 1, head) + frame(0, 1, 1, b"\0" + len(question).to_bytes(4, "big") + question))
                seen = b""
                while b"Dockerfiles" not in seen:
                    piece = s.recv(4096)
                    self.assertTrue(piece, seen)
                    seen += piece

    def test_messages_without_an_end(self):
        """Together, clients cannot fill the memory with what they only begin to say. Others go on."""
        steady = self.begin(self.folder({"Dockerfile": ALPINE + "RUN echo started; sleep 6\n"}))
        head = b"POST /grpc HTTP/1.1\r\nHost: d\r\nConnection: Upgrade\r\nUpgrade: h2c\r\n\r\nPRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + bytes(3) + b"\x04" + bytes(5)
        def begin(k):
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(self.socket)
                s.settimeout(4)
                s.sendall(head)
                try:
                    for i in range(3):
                        # A call without any fields that count, and 15 of 16 MB of its question.
                        s.sendall(b"\0\0\3\1\4" + (2 * i + 1).to_bytes(4, "big") + b"\x83\x86\x84")
                        for part in range(960):
                            s.sendall(b"\0\x40\0\0\0" + (2 * i + 1).to_bytes(4, "big") + (b"\0\0\xf0\0\0" + bytes(16379) if part == 0 else bytes(16384)))
                    time.sleep(1)
                except OSError:
                    pass
        with ThreadPoolExecutor(12) as pool:
            done = pool.map(begin, range(12))
            most = 0
            for _ in range(8):
                most = max(most, int(self.guest("ps -C boxcrane-build -o rss= --sort=-rss | head -1")))
                time.sleep(.2)
            list(done)
        self.assertLess(most, 700_000)
        self.assertEqual(steady.wait(20), 0)

    def test_the_mac_is_switched_off(self):
        """Whenever the VM is killed: an image that is there is whole, and so is all that the cache gives out."""
        d = self.folder({"Dockerfile": ALPINE + "".join(f"RUN echo {time.time_ns()}; for i in $(seq 40); do head -c 100000 /dev/urandom > /f{k}-$i; done; sha256sum /f{k}-* > /sums{k}\n" for k in range(4)) + "RUN cat /sums* | sha256sum -c > /checked\n"})
        for wait in (None, .03, .12):
            with self.subTest(wait=wait):
                tag = f"off{time.time_ns()}"
                p = subprocess.Popen([base.DOCKER, "build", "-q", "-t", tag, str(d)], env=self.cli, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                p.wait() if wait is None else time.sleep(wait)
                self.kill_vm()
                p.wait(20)
                type(self).start()
                # The list of images can be the one from before.
                if self.run_docker("image", "inspect", tag).returncode == 0:
                    self.assertEqual(self.look("cat /sums* | sha256sum -c | grep -c OK", tag), "160\n")
                self.build(d)
                self.assertEqual(self.look("cat /sums* | sha256sum -c | grep -c OK"), "160\n")
                self.docker("rmi", "-f", "built")

    def test_half_a_layer_is_never_used(self):
        """The VM is killed long after a step is over. Another build that makes the same files may not find them empty."""
        n = time.time_ns()
        d = self.folder({"Dockerfile": ALPINE + "COPY data /data\nRUN echo started; sleep 987\n", "Other": ALPINE + f"RUN echo {n}\nCOPY data /data\n", **{f"data/{k}": f"{n} {k}\n" * 20 for k in range(200)}})
        p = self.begin(d)
        # Names and sizes go to the disk with this, and what is in the files not yet.
        self.guest("cd /var/lib/boxcrane; echo > written; python3 -c \"import os; os.fsync(os.open('written', os.O_WRONLY))\"; rm written")
        self.kill_vm()
        p.wait(20)
        type(self).start()
        self.build(d, "-f", str(d / "Other"))
        self.assertEqual(self.look("find /data -type f -size +0 | wc -l"), "200\n")

    def test_deleted_files(self):
        self.build({"Dockerfile": ALPINE + "RUN rm -rf /etc/apk /media && rm /etc/motd\nRUN rm -rf /etc/crontabs && mkdir /etc/crontabs && echo n > /etc/crontabs/n\nRUN mv /etc/issue /etc/issue2\nCOPY --from=0 /etc /copy\n".replace("COPY --from=0 /etc /copy\n", "")})
        self.assertEqual(self.look("ls -d /etc/apk /media /etc/motd /etc/issue 2>/dev/null; ls /etc/crontabs /etc/issue2"), "/etc/issue2\n\n/etc/crontabs:\nn\n")
        self.build({"Dockerfile": "FROM built AS b\nFROM scratch\nCOPY --from=b / /\n"})
        self.assertEqual(self.look("ls -d /etc/apk /media /etc/motd /etc/issue 2>/dev/null; ls /etc/crontabs"), "n\n")

    def test_mounts_of_run(self):
        self.build({"a": "from the client\n", "Dockerfile": f"""FROM {base.ALPINE} AS s
RUN mkdir /d && echo d > /d/f
FROM {base.ALPINE}
RUN --mount=target=/ctx cat /ctx/a > /1; touch /ctx/x 2>/dev/null || echo ro >> /1
RUN --mount=type=bind,from=s,source=/d,target=/m,rw sh -c 'echo w > /m/g; cat /m/* > /2'
RUN --mount=type=tmpfs,target=/t,size=2m df -k /t | awk 'END {{print $2}}' > /3
RUN --mount=type=cache,target=/c,uid=5,gid=6,mode=750 stat -c '%u %g %a' /c > /4
RUN --network=none ls /sys/class/net > /5
RUN --mount=type=secret,id=no true; ls -d /ctx /m /t /c /run/secrets 2>/dev/null > /6 || true
""" })
        self.assertEqual(self.look("for i in 1 2 3 4 5 6; do cat /$i; echo -; done"), "from the client\nro\n-\nd\nw\n-\n2048\n-\n5 6 750\n-\nlo\n-\n-\n")

    def test_an_agent_for_keys(self):
        """RUN --mount=type=ssh reaches the agent of the client."""
        # Asks the agent for its keys, without any program for that.
        ask = """use IO::Socket::UNIX; my $s = IO::Socket::UNIX->new($ENV{SSH_AUTH_SOCK} // "/none") or do { print "no agent"; exit }; print $s pack("NC", 1, 11); $s->flush; read $s, my $n, 4; read $s, my $all, unpack("N", $n); print $all =~ /boxcrane-test-key/ ? "the key" : "no key";"""
        d = self.folder({"ask": ask, "Dockerfile": f"FROM {base.UBUNTU}\nCOPY ask /ask\nRUN --mount=type=ssh perl /ask > /keys\nRUN perl /ask > /none\n"})
        sock = f"{d}/agent"
        agent = subprocess.Popen(["/usr/bin/ssh-agent", "-D", "-a", sock], stdout=subprocess.DEVNULL)
        self.addCleanup(agent.kill)
        self.wait_for(lambda: os.path.exists(sock))
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "boxcrane-test-key", "-f", f"{d}/key"], check=True)
        subprocess.run(["/usr/bin/ssh-add", "-q", f"{d}/key"], env={"SSH_AUTH_SOCK": sock}, check=True, capture_output=True)
        self.build(d, "--ssh", f"default={sock}", "--no-cache")
        self.assertEqual(self.look("cat /keys; echo; cat /none"), "the key\nno agent")
        self.assertIn("no SSH key", self.build({"Dockerfile": ALPINE + "RUN --mount=type=ssh,required=true true\n"}, code=1))

    def test_contexts_of_all_kinds(self):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as t:
            for name, text in {"Dockerfile": ALPINE + "COPY f /f\n", "f": "packed\n"}.items():
                i = tarfile.TarInfo(name); i.size = len(text); t.addfile(i, io.BytesIO(text.encode()))
        for old in (False, True):
            self.build({}, "-", data=out.getvalue(), old=old)
            self.assertEqual(self.look("cat /f"), "packed\n")
            self.build({}, "-", data=(ALPINE + f"RUN echo stdin{old} > /f\n").encode(), old=old)
            self.assertEqual(self.look("cat /f"), f"stdin{old}\n")
        lib = self.folder({"l": "lib\n"})
        self.build({"sub/My.Dockerfile": "FROM base\nCOPY --from=lib l /l\nCOPY f /f\n", "f": "f\n", "sub/My.Dockerfile.dockerignore": "x\n"}, "--build-context", f"lib={lib}", "--build-context", f"base=docker-image://{base.ALPINE}", "-f", "/dev/null", code=1)
        d = self.folder({"sub/My.Dockerfile": "FROM base\nCOPY --from=lib l /l\nCOPY . /all\n", "f": "f\n", "x": "x", "sub/My.Dockerfile.dockerignore": "x\nsub\n"})
        self.build(d, "--build-context", f"lib={lib}", "--build-context", f"base=docker-image://{base.ALPINE}", "-f", str(d / "sub/My.Dockerfile"))
        self.assertEqual(self.look("cat /l; ls /all"), "lib\nf\n")

    def test_a_large_context(self):
        """Many files and a big one, and the second time only what is new."""
        d = self.folder({"Dockerfile": ALPINE + "COPY . /c\nRUN find /c -type f | wc -l > /n; md5sum /c/big > /m\n"})
        for i in range(3000):
            (d / f"d{i % 50}").mkdir(exist_ok=True); (d / f"d{i % 50}/f{i}").write_text(str(i))
        big = os.urandom(1 << 20) * 100
        (d / "big").write_bytes(big)
        self.build(d)
        import hashlib
        self.assertEqual(self.look("cat /n /m"), f"3002\n{hashlib.md5(big).hexdigest()}  /c/big\n")
        (d / "d1/f1").write_text("new")
        said = self.build(d)
        sent = re.search(r"transferring context: ([\d.]+)(k?B|MB)", said.split("load build context")[1])
        self.assertIn(sent[2], ("B", "kB"), said)
        self.assertEqual(self.look("cat /c/d1/f1"), "new")
        self.build(d, old=True)

    # ---- What goes wrong

    def test_mistakes_say_what_and_where(self):
        for lines, code, expected in [("RUN exit 7", 1, 'exit code: 7'), ("COPY nope /x", 1, '"/nope": not found'), ("FOO x", 1, "unknown instruction: FOO"), ("RUN --network=host true", 1, "network.host is not allowed"), ("RUN --security=insecure true", 1, "only in sandboxes"), ("USER ghost\nRUN true", 1, "unable to find user ghost"), ("COPY --from=nothing.invalid/x /a /b", 1, "nothing.invalid/x"), ("COPY --from=0 /a /b", 1, "circular dependency")]:
            with self.subTest(lines=lines):
                said = self.build({"Dockerfile": ALPINE + "ENV A=1\n" + lines + "\n"}, code=code)
                self.assertIn(expected, said)
                self.assertRegex(said, rf"Dockerfile:{3 + lines.count(chr(10))}\b")
                self.assertIn(">>> " + lines.split("\n")[-1], said)
        # What ONBUILD leaves in an image has its text with it, letter by letter.
        text = "COPY <<-EOF /m\n\thello $W\nEOF"
        self.build({"Dockerfile": ALPINE + f"ENV W=who\nONBUILD {text}\n"}, "-t", "parent")
        self.addCleanup(self.run_docker, "rmi", "-f", "parent")
        self.assertEqual(json.loads(self.docker("image", "inspect", "parent"))[0]["Config"]["OnBuild"], [text])
        self.build({"Dockerfile": "FROM parent\nRUN echo and >> /m\n"})
        self.assertEqual(self.look("cat /m"), "hello who\nand\n")
        self.assertIn("unterminated heredoc", self.build({"Dockerfile": ALPINE.strip() + " AS p\nONBUILD COPY <<EOF /m\nhello\n"}, code=1))
        self.assertIn('target stage "x" could not be found', self.build({"Dockerfile": ALPINE}, "--target", "x", code=1))
        self.assertIn("linux/amd64", self.build({"Dockerfile": ALPINE}, "--platform", "linux/amd64", code=1))
        self.assertEqual(self.left(), "")

    def test_attacks(self):
        """Archives, links, images and requests that try to get out. See containers_build_attack.py."""
        said = self.guest("cat > /root/attack.py; python3 /root/attack.py", data=(base.BOX.parent.parent / "containers_build_attack.py").read_bytes())
        self.assertIn("\n0 bad", said, "\n".join(l for l in said.splitlines() if not l.startswith("ok")))

    def test_clients_that_leave(self):
        d = self.folder({"Dockerfile": ALPINE + "RUN echo started; sleep 987\n"})
        for old in (False, True):
            for how in (signal.SIGINT, signal.SIGKILL):
                with self.subTest(old=old, how=how):
                    p = self.begin(d, old)
                    self.assertNotEqual(self.left(), "")
                    p.send_signal(how); p.wait(10)
                    self.wait_for(lambda: self.left() == "", 5)
        self.assertEqual(self.guest("pgrep -xf 'sleep 987'; true"), "")

    def begin(self, d, old=False):
        p = subprocess.Popen([base.DOCKER, "build", *([] if old else ["--progress", "plain"]), "--no-cache", "-t", "long", str(d)], env={**self.cli, "DOCKER_BUILDKIT": "0" if old else "1"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        seen = b""
        while b"started" not in seen.replace(b"echo started", b""):
            piece = os.read(p.stdout.fileno(), 4096)
            self.assertTrue(piece, seen)
            seen += piece
        threading.Thread(target=p.stdout.read, daemon=True).start()
        return p

    def test_a_builder_or_an_engine_that_is_killed(self):
        d = self.folder({"Dockerfile": ALPINE + "RUN echo started; sleep 987\n"})
        box = self.container()
        for who in ("pkill -9 -f '^boxcrane-build build'", "pkill -9 -x boxcrane-docker"):
            with self.subTest(who=who):
                p = self.begin(d)
                self.guest(who)
                self.assertNotEqual(p.wait(15), 0)
                self.wait_for(lambda: self.left() == "")
                self.build({"Dockerfile": ALPINE + f"RUN echo {time.time_ns()}\n"})
                self.assertEqual(self.docker("inspect", "-f", "{{.State.Running}}", box), "true\n")

    def test_a_crash_ends_nobody_else(self):
        """A process that crashes by itself, and not by somebody's signal, once took its parent along, up to the VM."""
        box = self.container()
        for who in ("-x boxcrane-digger", "-x boxcrane-maker", "-x boxcrane-porter", "-x boxcrane-docker"):
            with self.subTest(who=who):
                self.guest(f"pkill -SEGV {who}")
                time.sleep(.3)
                self.assertEqual(self.docker("exec", box, "echo", "there"), "there\n")
        d = self.folder({"Dockerfile": ALPINE + "RUN echo started; sleep 987\n"})
        p = self.begin(d)
        builder = self.guest("pgrep -of '^boxcrane-build build'")
        self.guest("pkill -nx -SEGV boxcrane-build")
        self.assertNotEqual(p.wait(10), 0)
        self.assertEqual(self.guest("pgrep -of '^boxcrane-build build'"), builder)
        self.wait_for(lambda: self.left() == "", 5)
        self.assertIn("a build has ended by signal 11", self.guest("cat /var/log/boxcrane-docker.log"))

    def test_folders_without_end(self):
        """No build and no container leaves folders that nobody can delete, and none ends the builder."""
        nest = "perl -e 'for (1..%d) { mkdir \"d\" or die; chdir \"d\" or die }'"
        self.build({"Dockerfile": f"FROM {base.UBUNTU}\nRUN {nest % 1200}\n{ALPINE}COPY --from=0 /d /d\n"})
        builder = self.guest("pgrep -of '^boxcrane-build build'")
        self.assertIn("too many folders in each other", self.build({"Dockerfile": f"FROM {base.UBUNTU}\nRUN {nest % 30000}\n"}, code=1))
        self.assertEqual(self.guest("pgrep -of '^boxcrane-build build'"), builder)
        self.docker("run", "--rm", "--network", "none", base.UBUNTU, "sh", "-c", nest % 30000)
        self.wait_for(lambda: self.left() == "" and self.guest("ls -d /var/lib/boxcrane/docker/containers/*/upper/d 2>/dev/null; true") == "")

    def test_stop_during_a_build(self):
        d = self.folder({"Dockerfile": ALPINE + f"RUN echo {time.time_ns()} > /early\nRUN echo started; trap '' TERM; while :; do echo x >> /x; done\n"})
        p = self.begin(d)
        t = time.monotonic()
        self.machine("stop")
        self.assertLess(time.monotonic() - t, 3)
        self.assertNotEqual(p.wait(15), 0)
        time.sleep(.5)
        type(self).start()
        self.assertEqual(self.left(), "")
        self.build({"Dockerfile": ALPINE + "RUN echo again\n"})

    # ---- Many at once, and nothing

    def test_stages_at_the_same_time(self):
        stamp = time.time_ns()
        stages = "".join(f"FROM {base.ALPINE} AS s{i}\nRUN echo {stamp}; sleep 1; echo {i} > /{i}\n" for i in range(4))
        d = self.folder({"Dockerfile": stages + ALPINE + "".join(f"COPY --from=s{i} /{i} /r/\n" for i in range(4))})
        t = time.monotonic()
        self.build(d)
        self.assertLess(time.monotonic() - t, 2.5)
        self.assertEqual(self.look("cat /r/*"), "0\n1\n2\n3\n")
        # One mistake ends the others.
        d = self.folder({"Dockerfile": f"FROM {base.ALPINE} AS a\nRUN sleep 98.7\nFROM {base.ALPINE} AS b\nRUN sleep .3; exit 4\n" + ALPINE + "COPY --from=a / /a\nCOPY --from=b / /b\n"})
        t = time.monotonic()
        self.assertIn("exit code: 4", self.build(d, code=1))
        self.assertLess(time.monotonic() - t, 3)
        self.wait_for(lambda: self.left() == "", 5)

    def test_stages_that_ask_at_the_same_time(self):
        """One asks for images to be kept, which takes until they are on the disk. The others ask for addresses, which takes
        no time. Each gets its own answer."""
        names = ("twice", "plain", "shared0", "shared1", "shared2", "shared3")
        with self.registry() as at:
            self.addCleanup(self.run_docker, "rmi", "-f", *(at + n for n in names))
            for _ in range(4):
                self.run_docker("rmi", "-f", *(at + n for n in names))
                text = ALPINE.strip() + " AS images\n" + "".join(f"COPY --from={at}{n} /name /{n}\n" for n in names)
                for k in range(3):
                    text += ALPINE.strip() + f" AS s{k}\n" + 12 * "RUN ip -4 -o addr show eth0 | grep -o 'inet 172.17.25' >> /all\n"
                text += ALPINE + "COPY --from=images / /i\n" + "".join(f"COPY --from=s{k} /all /s{k}\n" for k in range(3))
                self.build({"Dockerfile": text}, "--no-cache")
                self.assertEqual(self.look("cd /i; cat " + " ".join(names)), "".join(names))
                self.assertEqual(self.look("cat /s? | sort | uniq -c").split(), ["36", "inet", "172.17.25"])

    def test_caches_in_another_order(self):
        """Stages at the same time whose steps want the same two caches for themselves, half of them the other way round."""
        # Of a cache only its place counts for whether a step has run already, so the steps say that they are new.
        now = time.time_ns()
        a, b = (f"--mount=type=cache,sharing=locked,id={x}{now},target=/{x}" for x in "ab")
        # And one of them at a second place, too.
        again = a.replace("target=/a", "target=/again")
        text = ""
        for k in range(4):
            mounts = " ".join((a, b, again) if k % 2 else (b, again, a))
            text += ALPINE.strip() + f" AS s{k}\n" + "".join(f"RUN {mounts} : {now} {k} {n}; n=$(cat /a/n || echo 0); echo $((n + 1)) > /a/n; cp /again/n /b/n\n" for n in range(25))
        text += ALPINE + "".join(f"COPY --from=s{k} /etc/issue /{k}\n" for k in range(4)) + f"RUN {b} : {now}; cp /b/n /n\n"
        self.build({"Dockerfile": text}, timeout=60)
        # None has begun before another one was done.
        self.assertEqual(self.look("cat /n"), "100\n")

    def test_a_cache_that_is_replaced_while_a_step_waits(self):
        """A step has one of its caches for itself and waits for the other one. Then a build with --no-cache puts a new one in
        the place of the first. The step goes on with the one that it has, and never writes where that build is writing."""
        now = time.time_ns()
        where = "/var/lib/boxcrane/docker/build/mounts/*/files"
        cache = lambda x, to: f"--mount=type=cache,sharing=locked,id={x}{now},target=/{to}"
        # It says that it has its caches, and ends when it is told to.
        stay = lambda name: f"touch /flag/{name}; until [ -e /flag/{name}-end ]; do sleep .05; done"
        is_there = lambda name: self.guest(f"ls {where}/{name} 2>/dev/null; true") != ""
        waits = lambda: "->" in self.guest("cat /proc/locks")
        tell = lambda name: self.guest(f"touch $(ls {where}/{name})-end")
        self.addCleanup(self.run_docker, "rmi", "-f", "holds", "waits", "writes")
        seen = []
        # Which of two caches a step takes first is not said anywhere, so each of them is the first one once.
        for first, second in ("xy", "yx"):
            holds, writes, log = f"holds-{first}{now}", f"writes-{first}{now}", f"log-{first}"
            with ThreadPoolExecutor(3) as pool:
                start = lambda tag, mounts, text, *more: pool.submit(self.build, {"Dockerfile": ALPINE + f"RUN {mounts} : {now}; {text}\n"}, "-t", tag, *more)
                a = start("holds", f"{cache(second, 'b')} --mount=type=cache,id=flag1{now},target=/flag", stay(holds))
                self.wait_for(lambda: is_there(holds))
                b = start("waits", f"{cache(first, 'a')} {cache(second, 'b')} {cache(first, 'again')}", f"echo one >> /a/{log}; cat /again/{log} > /log")
                self.wait_for(waits)
                c = start("writes", f"{cache(first, 'a')} --mount=type=cache,id=flag2{now},target=/flag", f"echo begin >> /a/{log}; {stay(writes)}; echo end >> /a/{log}; cat /a/{log} > /log", "--no-cache")
                self.wait_for(lambda: is_there(writes))
                tell(holds)
                a.result()
                # Now it has both, or it waits for the build that writes.
                self.wait_for(lambda: b.done() or waits())
                tell(writes)
                b.result(), c.result()
            self.assertEqual(self.look("cat /log", "writes"), "begin\nend\n")
            seen.append(self.look("cat /log", "waits"))
        self.assertEqual(sorted(seen), ["begin\nend\none\n", "one\n"])

    def test_pruning_while_steps_use_their_caches(self):
        """A step that wants a cache which is just being deleted gets a new one, and none that is gone."""
        now, ended = time.time_ns(), threading.Event()

        def prune():
            freed = []
            while not ended.is_set():
                freed.append(self.docker("builder", "prune", "-af", "--filter", "type=exec.cachemount").split()[-1] != "0B")
            return sum(freed)
        # So much that it takes a while to delete it, and then nothing that uses it.
        fill = "mkdir -p /a/d && cd /a/d && seq 30000 | xargs touch && echo x > x"
        steps = lambda n: "".join(f"RUN --network=none --mount=type=cache,id=many{now},target=/a : {now} {n} {k}; {fill}\nRUN --network=none : {now} {n} {k}; sleep .{k % 4}\n" for k in range(15))
        with ThreadPoolExecutor(4) as pool:
            pruning = [pool.submit(prune) for _ in range(2)]
            try:
                self.addCleanup(self.run_docker, "rmi", "-f", "built0", "built1")
                builds = [pool.submit(self.build, {"Dockerfile": ALPINE + steps(n)}, "-t", f"built{n}") for n in range(2)]
                [b.result() for b in builds]
            finally:
                ended.set()
            self.assertGreater(sum(p.result() for p in pruning), 5)

    def test_a_client_that_is_far_behind_at_the_end(self):
        """It takes nothing for a while, as when somebody has stopped the output of a terminal. In that time its build fails. Why it
        does is what it hears then, however much is still on its way."""
        def build(kilobytes):
            d = self.folder({"Dockerfile": ALPINE + f"RUN echo ready; sleep 1; yes {'x' * 99} | head -n {kilobytes * 10}; exit 73\n"})
            with open(d / "said", "w+b") as said:
                p = subprocess.Popen([base.DOCKER, "build", "--no-cache", "--progress", "plain", str(d)], env=self.cli, stdout=said, stderr=said, start_new_session=True)
                try:
                    self.wait_for(lambda: re.search(rb"\d ready$", (d / "said").read_bytes(), re.M))
                    # The command and buildx, which it has started.
                    os.killpg(p.pid, signal.SIGSTOP)
                    time.sleep(2)
                    os.killpg(p.pid, signal.SIGCONT)
                    p.wait(timeout=30)
                    return (d / "said").read_bytes()[-400:].decode()
                finally:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
        # Around the point from which on the builder waits for this client. A build has up to seven connections, and to a VM of
        # Apple's there can only be 24.
        with ThreadPoolExecutor(2 if base.APPLE else 4) as pool:
            for said in pool.map(build, range(950, 1350, 50)):
                self.assertIn("exit code: 73", said)

    @contextlib.contextmanager
    def lost_session(self):
        """A build whose client answers no more questions, because only that connection has ended. The one on which it waits
        for the build stays open for as long as this goes on."""
        d = self.folder({"Dockerfile": ALPINE + "RUN echo sleeps; sleep 987\n"})
        with Relay(self.socket) as relay:
            p = subprocess.Popen([base.DOCKER, "build", "--no-cache", "--progress", "plain", str(d)], env={**self.cli, "DOCKER_HOST": f"unix://{relay.path}"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            # Whatever it does, it does not do it for ever.
            alarm = threading.Timer(40, p.kill)
            alarm.start()
            try:
                said = ""
                while not re.search(r"\d sleeps$", said, re.M):
                    line = p.stdout.readline()
                    self.assertTrue(line, said)
                    said += line
                self.assertGreater(relay.cut(b"POST /session"), 0)
                said = p.communicate()[0]
                self.assertGreater(p.returncode, 0)
                self.assertIn("the client has closed the session of this build", said)
                yield
            finally:
                alarm.cancel()
                p.kill()
                p.wait()
                p.stdout.close()

    def test_a_session_that_ends_alone(self):
        """Whoever waits for the build hears that, and nothing of it is left. See also the last test."""
        with self.lost_session():
            self.wait_for(lambda: self.left() == "")
            self.build({"Dockerfile": ALPINE + "RUN echo and again\n"})

    def test_builds_at_the_same_time(self):
        """All with a network, which each has to itself, and with the same folder of the client."""
        d = self.folder({"Dockerfile": ALPINE + "ARG N\nCOPY f /f\nRUN ip -4 -o addr show eth0 | awk '{print $4}' > /ip; echo $N > /n; sleep .5\n", "f": "f"})
        all_of_them = range(base.AT_ONCE // 2 * 2)

        def one(n):
            p = subprocess.run([base.DOCKER, "build", "--no-cache", "-t", f"many{n}", "--build-arg", f"N={n}", str(d)], env={**self.cli, "DOCKER_BUILDKIT": str(n % 2)}, capture_output=True, timeout=60)
            return p.returncode, p.stderr[-500:]
        with ThreadPoolExecutor(len(all_of_them)) as pool:
            for code, said in pool.map(one, all_of_them):
                self.assertEqual(code, 0, said)
        seen = [self.look("cat /ip /n", f"many{n}").split() for n in all_of_them]
        self.assertEqual([int(s[1]) for s in seen], list(all_of_them))
        self.assertEqual(len({s[0] for s in seen}), len(seen))
        self.docker("rmi", *(f"many{n}" for n in all_of_them))

    def test_cache_and_prune(self):
        d = self.folder({"Dockerfile": ALPINE + f"RUN head -c 3000000 /dev/urandom > /{time.time_ns()}\nRUN --mount=type=cache,target=/c,id=pruned head -c 1000000 /dev/urandom > /c/x\n"})
        self.build(d)
        layers = lambda: set(self.guest("ls /var/lib/boxcrane/docker/layers").split())
        before = layers()
        self.docker("rmi", "built")
        self.assertEqual(layers(), before, "the cache still wants them")
        self.assertEqual(self.build(d).count("CACHED"), 3)
        self.assertRegex(self.docker("buildx", "du"), r"cached mount pruned|Total:\s+[\d.]+MB")
        self.docker("rmi", "built")
        said = self.docker("builder", "prune", "-af")
        self.assertRegex(said, r"Total:\s+[\d.]+MB")
        self.assertLess(len(layers()), len(before))
        self.assertEqual(self.build(d).count("CACHED"), 1)
        # What an image needs stays.
        self.docker("builder", "prune", "-af")
        self.look("true")


    def test_compose_builds(self):
        if not (Path(self.cli["HOME"]) / ".docker/cli-plugins/docker-compose").exists():
            self.skipTest("docker compose is not installed on this Mac")
        d = self.folder({"compose.yaml": "services:\n  one:\n    build: {context: ./one, args: {WHO: me}, target: t}\n  two:\n    build: {context: ., dockerfile_inline: \"FROM alpine:3.21\\nCOPY one/f /f\\n\"}\n", "one/Dockerfile": f"FROM {base.ALPINE} AS t\nARG WHO\nRUN echo $WHO > /who\nFROM t\nRUN exit 1\n", "one/f": "f\n"})
        self.docker("compose", "-p", "built", "-f", str(d / "compose.yaml"), "build", timeout=90)
        self.assertEqual(self.look("cat /who", "built-one") + self.look("cat /f", "built-two"), "me\nf\n")
        self.assertEqual(json.loads(self.docker("image", "inspect", "built-one"))[0]["Config"]["Labels"]["com.docker.compose.service"], "one")

    UP = {
        "compose.yaml": """services:
  web:
    build: {context: ./web, args: {WHO: world}}
    command: ["sh", "-c", "while true; do cat /hello | nc -l -p 8000; done"]
    volumes: ["data:/data"]
  asks:
    build:
      context: .
      dockerfile_inline: |
        FROM alpine:3.21
        COPY web/note /note
        CMD ["sh", "-c", "for i in $(seq 50); do nc -w 2 web 8000 </dev/null && break; sleep .1; done; cat /note"]
    depends_on: [web]
volumes: {data: {}}
""",
        "web/Dockerfile": "FROM alpine:3.21 AS made\nARG WHO\nRUN --mount=type=cache,target=/c echo \"hello $WHO\" > /hello\nFROM alpine:3.21\nCOPY --from=made /hello /hello\n",
        "web/note": "note one\n",
    }

    def test_compose_up_with_build(self):
        """Images that are built, a network and a volume of their own, and names on it. From the Mac and from the workspace."""
        if not (Path(self.cli["HOME"]) / ".docker/cli-plugins/docker-compose").exists():
            self.skipTest("docker compose is not installed on this Mac")
        d = self.folder(self.UP)
        up = ("up", "--build", "--abort-on-container-exit", "--exit-code-from", "asks", "-t", "0")
        def compose(*args):
            p = self.run_docker("compose", "-p", "tried", "-f", str(d / "compose.yaml"), *args, timeout=90)
            self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
            return (p.stdout + p.stderr).decode(errors="replace")
        self.addCleanup(compose, "down", "-v", "--rmi", "local", "-t", "0")
        for note in ("note one", "note two"):
            (d / "web/note").write_text(note + "\n")
            said = compose(*up)
            self.assertIn("hello world", said)
            self.assertIn(note, said)
        compose("up", "--build", "-d")
        self.assertEqual(len(self.docker("ps", "-q", "--filter", "label=com.docker.compose.project=tried", "--filter", "label=com.docker.compose.service=web").split()), 1)
        compose("down", "-v", "--rmi", "local", "-t", "0")
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as t:
            for name, text in self.UP.items():
                i = tarfile.TarInfo(name); i.size = len(text); i.mode = 0o644; t.addfile(i, io.BytesIO(text.encode()))
        self.guest("rm -rf /root/tried; mkdir /root/tried; tar -C /root/tried -xf -", data=out.getvalue())
        self.addCleanup(self.guest, "rm -rf /root/tried")
        said = self.guest(f"cd /root/tried; docker compose {' '.join(up)} 2>&1; echo code $?; docker compose down -v --rmi local -t 0 2>&1")
        self.assertIn("hello world", said, said)
        self.assertIn("code 0", said)

    # ---- With all that the engine does with images

    def test_a_built_image_goes_everywhere(self):
        """No archive of its layers was ever there, and still they come out as their checksums say, again and again."""
        since = self.guest("date +%s").strip()
        self.build({"big": os.urandom(3_000_000), "Dockerfile": ALPINE + "RUN mkdir -p /d/e && echo 1 > /d/a && chown 5:6 /d/a && chmod 4755 /d/a && ln /d/a /d/b && ln -s a /d/l && mkfifo /d/p && touch -d '2001-02-03 04:05:06' /d/a\n"
            "RUN rm /etc/issue && rm -r /etc/apk && mkdir /etc/apk && echo mine > /etc/apk/only && touch \"/d/$(printf '\\376')\"\nCOPY big /big\n"})
        look = "cd /; stat -c '%n %F %a %u %g %h %s %Y' d d/* etc/apk/* big; md5sum big; ls etc/issue etc/apk/world 2>&1; true"
        facts = lambda name="built": (self.docker("inspect", "-f", "{{.Id}} {{.RootFS.Layers}} {{.Size}}", name), self.look(look, name))
        before = facts()
        self.assertIn("d/a regular file 4755 5 6 2 2 981173106", before[1])
        # Who listens to events hears of it, as with Docker.
        said = self.docker("events", "--since", since, "--until", str(int(self.guest("date +%s")) + 1), "--filter", "type=image", "--format", "{{.Action}} {{.Actor.Attributes.name}}").split("\n")
        self.assertEqual([said.count("create " + before[0].split()[0]), said.count("tag built:latest")], [1, 1], said)
        self.assertEqual(self.docker("history", "--format", "{{.Size}}", "built").split("\n")[0], "3MB")
        saved = self.run_docker("save", "built").stdout
        with tarfile.open(fileobj=io.BytesIO(saved)) as t:
            blobs = {m.name[13:]: t.extractfile(m).read() for m in t if m.isfile() and m.name.startswith("blobs/sha256/")}
        self.assertGreaterEqual(len(blobs), 6)
        for name, data in blobs.items():
            self.assertEqual(hashlib.sha256(data).hexdigest(), name)
        self.assertEqual(self.run_docker("save", "built").stdout, saved)
        self.docker("rmi", "-f", "built")
        self.docker("builder", "prune", "-af")
        self.docker("load", data=saved)
        self.assertEqual(facts(), before)
        # Once more from what has come out of the archive, and then on from there.
        self.assertEqual(self.run_docker("save", "built").stdout, saved)
        self.build({"Dockerfile": "FROM built\nRUN rm /big; echo on > /on\n"}, "-t", "on")
        self.addCleanup(self.run_docker, "rmi", "-f", "on", "committed")
        c = self.docker("run", "-d", "on", "sh", "-c", "echo more > /more")
        self.docker("wait", c.strip())
        self.docker("commit", c.strip(), "committed")
        self.docker("rm", c.strip())
        self.assertEqual(self.look("cat /on /more; ls /big 2>&1; true", "committed").split("\n")[:2], ["on", "more"])

    def test_a_private_base_image(self):
        """FROM asks the client for its login, by a token and by a password, in both builders. Without one nothing."""
        with self.private_registry() as at:
            self.docker("login", "-u", "me", "--password-stdin", "localhost:5997", data=b'p@ss"word')
            self.addCleanup(self.run_docker, "logout", "localhost:5997")
            for path in ("team/base", "basic/base"):
                self.build({"Dockerfile": ALPINE + f"RUN echo {path} > /private\n"})
                # What was built can be pushed, too.
                self.docker("tag", "built", at + path)
                self.docker("push", at + path)
                for old in (False, True):
                    self.docker("rmi", "-f", at + path, "built")
                    self.docker("builder", "prune", "-af")
                    self.build({"Dockerfile": f"FROM {at}{path}\nRUN cat /private > /seen\n"}, old=old)
                    self.assertEqual(self.look("cat /seen"), path + "\n")
                self.docker("rmi", "-f", at + path, "built")
            self.docker("builder", "prune", "-af")
            self.docker("logout", "localhost:5997")
            for old in (False, True):
                said = self.build({"Dockerfile": f"FROM {at}team/base\nRUN true\n"}, old=old, code=1)
                self.assertRegex(said, "denied|authorization")
            # Neither the password nor a token is anywhere on the disk, as it is or packed for a header.
            word = base64.b64encode(b'me:p@ss"word').decode()
            self.assertEqual(self.guest(f"grep -rlaE -e 'p@ss.{{1,2}}word' -e '{word}' -e 'Bearer t0k' {self.STORE} /run/boxcrane 2>/dev/null; true"), "")

    def test_the_way_to_the_mac(self):
        """host-gateway and host.docker.internal are in a RUN what they are in a container."""
        look = "grep -E 'mac|host.docker.internal' /etc/hosts || true"
        seen = self.docker("run", "--rm", "--add-host", "mac:host-gateway", ALPINE.split()[1], "sh", "-c", look).split()
        self.assertTrue(seen)
        for old in (False, True):
            self.build({"Dockerfile": ALPINE + f"RUN ({look}) > /h\n"}, "--no-cache", "--add-host", "mac:host-gateway", old=old)
            self.assertEqual(self.look("cat /h").split(), seen)

    def test_builds_beside_other_images(self):
        """Layers are deleted while others begin to use some. Nobody ever misses one, and in the end none is left over."""
        self.docker("builder", "prune", "-af")
        needed = lambda: self.guest(f"cd {self.STORE}; python3 -c 'import json; print(len(set(l for m in json.load(open(\"index.json\")) for l in m[\"layers\"])))'; ls layers | wc -l").split()
        other = tar_of(("busybox", self.busybox()), ("x", os.urandom(200_000)))
        archives = [archive_of([f"beside{k}:1"], [other, tar_of((f"own{k}", os.urandom(100_000)))]) for k in range(3)]
        self.addCleanup(self.run_docker, "rmi", "-f", *[f"beside{k}:1" for k in range(3)], *[f"built{k}" for k in range(4)])
        end, wrong = time.time() + 12, []
        def again(what):
            n = 0
            while time.time() < end and not wrong:
                try: what(n)
                except Exception as e: wrong.append(repr(e)[-1500:])
                n += 1
        def build(k):
            def one(n):
                d = self.folder({"f": os.urandom(5000), "Dockerfile": ALPINE + f"COPY f /f{n % 3}\nRUN echo {n} > /n; sleep .1\nFROM {base.ALPINE}\nCOPY --from=0 / /all\n"})
                self.docker("build", "-q", "-t", f"built{k}", str(d))
                self.assertEqual(self.look("cat /all/n", f"built{k}"), f"{n}\n")
            return one
        def load(k):
            def one(n):
                self.docker("load", data=archives[k])
                self.assertEqual(self.docker("run", "--rm", f"beside{k}:1", "/busybox", "ls", f"/own{k}"), f"/own{k}\n")
                self.docker("rmi", "-f", f"beside{k}:1")
            return one
        clear = lambda n: (self.docker("builder", "prune", "-af"), self.docker("image", "prune", "-f"), time.sleep(.3))
        # To a VM of Apple's there can only be 24 connections.
        jobs = [build(0), load(0), clear] if base.APPLE else [build(0), build(1), build(2), load(0), load(1), load(2), clear]
        with ThreadPoolExecutor(len(jobs)) as pool:
            for x in pool.map(again, jobs): pass
        self.assertEqual(wrong, [])
        self.docker("image", "prune", "-f")
        self.docker("builder", "prune", "-af")
        self.wait_for(lambda: len(set(needed())) == 1)

    def test_an_image_that_goes_while_there_is_a_builder(self):
        """What only that needed is gone soon, and not only when the builder has ended, a minute after the last build. While a
        build is at work it waits."""
        layers = lambda: set(self.guest(f"ls {self.STORE}/layers").split())
        archive = archive_of(["goes:1"], [tar_of(("busybox", self.busybox()), ("x", os.urandom(100_000)))])
        self.addCleanup(self.run_docker, "rmi", "-f", "goes:1")
        self.build({"Dockerfile": ALPINE + "RUN true\n"})
        builder = self.guest("pgrep -f '^boxcrane-build'")
        before = layers()
        self.docker("load", data=archive)
        mine = layers() - before
        self.assertEqual(len(mine), 1)
        self.docker("rmi", "goes:1")
        self.wait_for(lambda: not mine & layers(), 5)
        self.docker("load", data=archive)
        mine = layers() - before
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.build, {"Dockerfile": ALPINE + f"RUN echo {time.time_ns()}; sleep 3\n"})
            self.wait_for(lambda: "build" in self.left())
            self.docker("rmi", "goes:1")
            time.sleep(1)
            self.assertFalse(job.done())
            self.assertTrue(mine & layers())
            job.result()
            self.wait_for(lambda: not mine & layers(), 5)
        # Of the first of these two builds there is no image, only a result, with which the second one begins.
        self.docker("load", data=archive)
        d = self.folder({"one/Dockerfile": f"FROM goes:1\nRUN [\"/busybox\", \"sleep\", \"2.{time.time_ns()}\"]\n", "two/Dockerfile": "FROM one\nRUN [\"/busybox\", \"true\"]\n",
            "docker-bake.json": json.dumps({"target": {"one": {"context": "one"}, "two": {"context": "two", "tags": ["built"], "contexts": {"one": "target:one"}}}})})
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(subprocess.run, [base.DOCKER, "buildx", "bake", "--progress", "plain", "two"], cwd=d, env=self.cli, capture_output=True, text=True, timeout=60)
            self.wait_for(lambda: "build" in self.left())
            self.docker("rmi", "goes:1")
            self.assertEqual(job.result().returncode, 0, job.result().stderr[-2000:])
        self.assertTrue(mine & layers())
        self.docker("rmi", "built")
        self.wait_for(lambda: not mine & layers(), 5)
        self.assertEqual(self.guest("pgrep -f '^boxcrane-build'"), builder)
        # What a build has done before somebody ends it is kept, also if there is something to clear away just then.
        for n in range(3):
            d = self.folder({"f": f"{time.time_ns()}", "Dockerfile": ALPINE + "COPY f /f\nRUN echo started; sleep 99\n"})
            self.docker("load", data=archive)
            p = self.begin(d)
            self.docker("rmi", "goes:1")
            p.send_signal(signal.SIGINT)
            p.wait()
            self.wait_for(lambda: not mine & layers(), 5)
            (d / "Dockerfile").write_text(ALPINE + "COPY f /f\n")
            self.assertRegex(self.build(d), r"COPY f /f\n#\d+ CACHED")

    def test_nothing_is_there_without_builds(self):
        """A minute after the last build the builder is gone, with its cgroup and all memory that it had. A client that is
        still there without a build does not change that."""
        with self.lost_session():
            self.build({"Dockerfile": ALPINE + f"RUN head -c 200000000 /dev/zero > /{time.time_ns()}\n"})
            self.assertNotEqual(self.guest("pgrep -f '^boxcrane-build'"), "")
            self.assertLess(int(self.guest("ps -o rss= -p $(pgrep -f '^boxcrane-build')").split()[0]), 12_000)
            self.wait_for(lambda: self.guest("pgrep -f '^boxcrane-build'; ls -d /sys/fs/cgroup/boxcrane-build 2>/dev/null; true") == "", 75)
        self.build({"Dockerfile": ALPINE + "RUN echo and again\n"})


# The tests of the containers themselves have run already.
for name in dir(base.Containers):
    if name.startswith("test_") and name not in vars(Builds):
        setattr(Builds, name, None)

if __name__ == "__main__":
    unittest.main(verbosity=2)
