"""Clients that Boxcrane's own engine for containers has not deserved: damaged requests, some that never end, and too many.

    DOCKER=/path/to/docker python3 engine/containers_fuzz.py [SECONDS] [SEED]

It uses the workspace of containers_test.py, see there. In all that time every other client must be answered soon. In the
end the same processes must be there, with nothing in their log and nothing left open."""
import errno
import json
import os
import random
import select
import signal
import socket
import sys
import threading
import time

import containers_test
from containers_test import ALPINE, APPLE, Containers, UBUNTU
from containers_test_more import archive_of, tar_of, zstd_of

SECONDS = float(sys.argv[1]) if len(sys.argv) > 1 else 66
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else random.randrange(1 << 32)
ROUNDS = 3
# A request that is not whole ends after 60 s, see SLOW in engine.blood.
SLOW = 60
# In a VM of Apple's, 24 clients can talk to Docker at once.
SLOW_ONES, THREADS = (8, 4) if APPLE else (1500, 6)


def request(method, path, body=None, *more):
    data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
    head = [f"{method} {path} HTTP/1.1", "Host: docker", "Content-Type: application/json", *more]
    if not any(x.startswith("Transfer-Encoding") for x in more):
        head.append(f"Content-Length: {len(data)}")
    return "\r\n".join(head).encode() + b"\r\n\r\n" + data


BODY = {"Image": ALPINE, "Cmd": ["true"], "Env": ["A=1"], "Tty": False, "OpenStdin": True, "StdinOnce": True, "User": "1000:1000", "WorkingDir": "/tmp", "Hostname": "h", "StopSignal": "INT", "StopTimeout": 3, "Domainname": "d.e",
        "Healthcheck": {"Test": ["CMD-SHELL", "echo x"], "Interval": 1000000, "Timeout": 5000000, "StartPeriod": 9000000, "StartInterval": 1000000, "Retries": 2},
        "HostConfig": {"AutoRemove": True, "NetworkMode": "none", "Binds": ["/tmp:/data:ro"], "CapAdd": ["NET_ADMIN"], "CapDrop": ["ALL"], "Memory": 67108864, "MemorySwap": -1, "NanoCpus": 1500000000, "CpuShares": 512, "PidsLimit": 100,
                       "ShmSize": 1048576, "Tmpfs": {"/run": "size=1m"}, "SecurityOpt": ["no-new-privileges"], "Mounts": [{"Type": "tmpfs", "Target": "/c"}], "ExtraHosts": ["a:1.2.3.4"], "GroupAdd": ["6"],
                       "Ulimits": [{"Name": "nofile", "Soft": 100, "Hard": 200}], "Sysctls": {"kernel.shmmax": "1000000"}, "CpusetCpus": "0-1", "CpusetMems": "0", "OomScoreAdj": 100, "Annotations": {"a": "b"}, "VolumesFrom": ["there:ro"]}}
# `there` is a container that runs all the time.
FILES = tar_of(("f", b"x" * 700), ("d", None), ("d/g", b"y"))
WHOLE = [
    request("GET", "/_ping"), request("HEAD", "/_ping"), request("GET", "/v1.47/version"), request("GET", "/info"),
    request("GET", '/v1.47/containers/json?all=1&filters={"name":{"there":true}}'), request("GET", "/containers/there/json"),
    request("GET", "/containers/there/logs?stdout=1&stderr=1&tail=5"), request("POST", "/containers/there/resize?h=24&w=80"),
    request("POST", "/v1.47/containers/create?name=x", BODY), request("POST", "/v1.47/containers/create", {"Image": ALPINE, "Cmd": ["true"], "HostConfig": {"AutoRemove": True, "NetworkMode": "bridge"}}),
    request("POST", "/containers/there/exec", {"Cmd": ["true"], "AttachStdout": True, "Tty": True}), request("POST", "/containers/there/exec", {"Cmd": ["true"], "Env": ["X=1"], "User": "nobody", "Privileged": True}),
    request("POST", "/exec/0123456789/start", {"Detach": False}, "Connection: Upgrade", "Upgrade: tcp"), request("GET", "/exec/0123456789/json"),
    request("POST", "/containers/nobody/start"), request("POST", "/containers/nobody/stop?t=1"), request("POST", "/containers/nobody/kill?signal=KILL"), request("DELETE", "/containers/nobody?force=1&v=1"),
    request("POST", "/containers/nobody/wait?condition=removed"), request("POST", "/containers/nobody/rename?name=b"),
    request("GET", "/images/json"), request("GET", f"/images/{ALPINE}/json"), request("DELETE", "/images/nothing:1"),
    # No download, because a damaged address would be that of somebody else.
    request("POST", "/containers/create", b'1a;x=y\r\n{"Image":"a","Cmd":["b","c"\r\n2\r\n]}\r\n0\r\n\r\n', "Transfer-Encoding: chunked"),
    request("POST", "/build?t=x", b"no tar at all"), request("GET", "/events"), request("GET", "/networks"), request("PUT", "/containers/there/archive?path=/", b"\0" * 600),
    request("GET", '/events?since=1700000000.5&until=1&filters={"type":["container"],"label":{"a=b":true}}'), request("GET", "/containers/there/stats?stream=0&one-shot=1"), request("GET", "/containers/there/top?ps_args=-o%20pid,comm"),
    request("GET", "/containers/there/logs?stdout=1&timestamps=1&since=1&until=1700000000&tail=3"), request("GET", "/containers/there/stats"),
    request("HEAD", "/containers/there/archive?path=/etc/hosts"), request("GET", "/containers/there/archive?path=/etc/."), request("PUT", "/containers/there/archive?path=/tmp&noOverwriteDirNonDir=1&copyUIDGID=1", FILES),
    request("PUT", "/containers/there/archive?path=/tmp", b"%x\r\n%b\r\n0\r\n\r\n" % (len(FILES), FILES), "Transfer-Encoding: chunked"), request("POST", "/images/load", archive_of(["fuzz:1"], [FILES])), request("POST", "/images/load?quiet=1", zstd_of(FILES)),
    # No import and no push either, for the same reason as above: both can name a computer.
    request("GET", "/images/get?names=fuzz:1&names=fuzz:2"), request("GET", "/images/fuzz:1/history"), request("POST", "/images/fuzz:1/tag?repo=fuzz&tag=3"),
    request("GET", '/images/json?filters={"reference":["f*:?"],"dangling":["false"],"before":["fuzz:1"]}'), request("POST", '/images/prune?filters={"dangling":["true"],"until":["1700000000"]}'), request("POST", "/commit?container=there&repo=fuzz&tag=4&pause=1&comment=c", {"Env": ["B=2"]}),
    request("POST", "/containers/there/update", {"Memory": 67108864, "NanoCpus": 0, "PidsLimit": 200, "RestartPolicy": {"Name": "no"}}), request("POST", "/containers/nobody/pause"), request("POST", "/containers/nobody/unpause"),
    # Not `containers/prune`: with a damaged filter it rightly removes what an innocent client has just created.
    request("GET", '/containers/json?all=1&filters={"label":["nobody"],"status":["exited"],"until":["10m"]}'),
    request("GET", '/containers/json?all=1&limit=3&filters={"name":["^/(there|n.t[0-9]{1,3})$"],"health":["healthy","none"],"network":["net"],"volume":["/v"],"exited":["0"],"publish":["80-90/tcp"],"expose":["80"],"ancestor":["alpine:3.21"],"before":["there"]}'),
    # One that is looked at a thousand times each second, for as long as the next requests take.
    request("POST", "/containers/create?name=ill", {"Image": ALPINE, "Cmd": ["sleep", "5"], "Healthcheck": {"Test": ["CMD", "sh", "-c", "yes; sleep 9 &"], "Interval": 1000000, "Timeout": 3000000, "Retries": 1}, "HostConfig": {"NetworkMode": "none"}}),
    request("POST", "/containers/ill/start"), request("GET", "/containers/ill/json"), request("POST", "/containers/ill/pause"), request("POST", "/containers/ill/unpause"), request("POST", "/containers/ill/restart?t=0"), request("DELETE", "/containers/ill?force=1"),
]
# Networks, volumes and ports. No fixed port of the Mac: a damaged one would be another one, which somebody may need.
NET = {"Image": ALPINE, "Cmd": ["true"], "Volumes": {"/v": {}}, "ExposedPorts": {"80/tcp": {}}, "NetworkingConfig": {"EndpointsConfig": {"net": {"Aliases": ["a", "b"], "IPAMConfig": {"IPv4Address": "10.88.0.9"}, "MacAddress": "02:00:00:00:00:09"}}},
       "HostConfig": {"NetworkMode": "net", "Binds": ["vol:/d:ro"], "PortBindings": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": ""}]}, "Dns": ["1.1.1.1"], "DnsSearch": ["a.b"], "Mounts": [{"Type": "volume", "Source": "vol2", "Target": "/e", "VolumeOptions": {"NoCopy": True, "Labels": {"a": "b"}}}]}}
WHOLE += [
    request("POST", "/networks/create", {"Name": "n1", "Driver": "bridge", "Internal": True, "Labels": {"a": "b"}, "Options": {"com.docker.network.bridge.name": "br-x"}, "IPAM": {"Driver": "default", "Config": [{"Subnet": "10.99.0.0/24", "Gateway": "10.99.0.1", "IPRange": "10.99.0.0/25"}]}}),
    request("POST", "/networks/create", {"Name": "n2"}), request("GET", '/networks?filters={"name":{"n":true},"label":{"a=b":true}}'), request("GET", "/networks/net"), request("DELETE", "/networks/n1"), request("DELETE", "/networks/n2"),
    request("POST", "/networks/net/connect", {"Container": "there", "EndpointConfig": {"Aliases": ["x"], "IPAMConfig": {"IPv4Address": "10.88.0.7"}}}), request("POST", "/networks/net/disconnect", {"Container": "there", "Force": True}), request("POST", "/networks/prune?filters={}"),
    request("POST", "/volumes/create", {"Name": "v3", "DriverOpts": {"type": "none", "o": "bind", "device": "/tmp"}}), request("DELETE", "/volumes/v3"),
    request("POST", "/containers/create", {**NET, "HostConfig": {"NetworkMode": "net", "Links": ["there:friend"], "Sysctls": {"net.core.somaxconn": "9"}}}), request("POST", "/containers/create", {**NET, "HostConfig": {"Links": ["there"]}}),
    request("POST", "/volumes/create", {"Name": "v1", "Labels": {"a": "b"}}), request("POST", "/volumes/create", {}), request("GET", '/volumes?filters={"dangling":{"true":true}}'), request("GET", "/volumes/vol"), request("DELETE", "/volumes/v1?force=1"), request("POST", "/volumes/prune"),
    request("POST", "/containers/create?name=net1", NET), request("POST", "/containers/net1/start"), request("DELETE", "/containers/net1?force=1&v=1"), request("POST", "/containers/create", {**NET, "HostConfig": {"NetworkMode": "container:there"}}),
]
PIECES = [b"\0", b"%00", b"\r\n", b"\r\n\r\n", b"\n", b"../", b"/../../../etc/passwd", b"..%2f..%2f", b"%", b"%zz", b"?", b"&", b"=", b" ", b"HTTP/1.1", b"HTTP/9.9", b"Content-Length: 99999999999999999999\r\n",
          b"Content-Length: -1\r\n", b"Content-Length: 4194305\r\n", b"Content-Length: 1\r\nContent-Length: 2\r\n", b"Transfer-Encoding: chunked\r\n", b"ffffffffffffffff\r\n", b"0\r\n\r\n", b"-1", b"9223372036854775808",
          b"1e400", b'"', b"{", b"}", b"[" * 200, b"null", b"\\u0000", b"\\ud800", b"\xff\xfe\x80", "ß€😀".encode(), b"A" * 5000, b'"HostConfig":', b'"Binds":["/:/x"]', b"Connection: close\r\n", b"Expect: 100-continue\r\n"]
# Each of these gets an answer, or the end of the connection, at once.
KNOWN = {
    "a length that is no number": b"POST /containers/create HTTP/1.1\r\nContent-Length: ten\r\n\r\n",
    "a length below 0": b"POST /containers/create HTTP/1.1\r\nContent-Length: -5\r\n\r\n",
    "a huge length": b"POST /containers/create HTTP/1.1\r\nContent-Length: 18446744073709551615\r\n\r\n{}",
    "two lengths": b"POST /containers/create HTTP/1.1\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\n{}x",
    "a huge chunk": b"POST /containers/create HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nffffffff\r\n",
    "a chunk without a length": b"POST /containers/create HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nhello\r\n",
    "a chunk that is longer": b"POST /containers/create HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}{}\r\n0\r\n\r\n",
    "a chunk whose length does not end": b"POST /containers/create HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n2;" + b"a" * 1000,
    "a head without end": b"GET / HTTP/1.1\r\nX: " + b"a" * 70000,
    "many lines": b"GET / HTTP/1.1\r\n" + b"a: b\r\n" * 12000,
    "a 0 in the path": b"GET /containers/a\0b/json HTTP/1.1\r\n\r\n",
    "a 0 in the path, as text": b"GET /containers/there%00/json HTTP/1.1\r\n\r\n",
    "a way out of the folder": b"GET /containers/..%2f..%2f..%2fetc/json HTTP/1.1\r\n\r\n",
    "a way out in a name": request("POST", "/containers/create?name=../../x", BODY),
    "a way out in an image": request("POST", "/images/create?fromImage=../../etc/passwd&tag=.."),
    "a way out in a tag": request("POST", "/images/create?fromImage=a&tag=../../../b"),
    "an option of curl in an image": request("POST", "/images/create?fromImage=-K/etc/passwd&tag=1"),
    "deep JSON": request("POST", "/containers/create", b"[" * 1_000_000),
    "deep JSON in the right place": request("POST", "/containers/create", b'{"Image":"' + ALPINE.encode() + b'","Labels":' + b'{"a":' * 100_000 + b"1" + b"}" * 100_000 + b"}"),
    "very many variables": request("POST", "/containers/create", {**BODY, "Env": [f"V{k}=" for k in range(250_000)]}),
    "very many folders": request("POST", "/containers/create", {**BODY, "HostConfig": {"Binds": [f"/a{k}:b" for k in range(150_000)]}}),
    "very many ports": request("POST", "/containers/create", {**NET, "HostConfig": {"PortBindings": {f"{k}/tcp": [{}] for k in range(1, 60_000)}}}),
    "very many volumes": request("POST", "/containers/create", {**NET, "Volumes": {f"/v{k}": {} for k in range(100_000)}}),
    "very many networks": request("POST", "/containers/create", {**NET, "NetworkingConfig": {"EndpointsConfig": {f"n{k}": {} for k in range(100_000)}}}),
    "very many names": request("POST", "/networks/net/connect", {"Container": "there", "EndpointConfig": {"Aliases": [f"a{k}" for k in range(200_000)]}}),
    "very many limits": request("POST", "/containers/create", {**BODY, "HostConfig": {"Ulimits": [{"Name": "nofile", "Soft": 1, "Hard": 2}] * 60_000}}),
    "very many settings": request("POST", "/containers/create", {**BODY, "HostConfig": {"Sysctls": {f"net.a{k}": "1" for k in range(80_000)}}}),
    "very many links": request("POST", "/containers/create", {**NET, "HostConfig": {"NetworkMode": "net", "Links": [f"there:a{k}" for k in range(150_000)]}}),
    "a way out in a setting": request("POST", "/containers/create", {**BODY, "HostConfig": {"Sysctls": {"net/../kernel/core_pattern": "|/tmp/x"}}}),
    "a long health check": request("POST", "/containers/create", {**BODY, "Healthcheck": {"Test": ["CMD", *["a" * 1000] * 3000]}}),
    "a way out in a volume": request("POST", "/volumes/create", {"Name": "../../x"}),
    "a way out in the name of a bridge": request("POST", "/networks/create", {"Name": "b", "Options": {"com.docker.network.bridge.name": "../../x"}}),
    "a 0 in a folder": request("POST", "/containers/create", {**BODY, "HostConfig": {"Binds": ["/tmp\0/x:/y"]}}),
    "no HTTP": b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" * 20 + b"\r\n\r\n",
    "HTTP/2": b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n",
}
# These are odd but not wrong. An answer has to come as soon.
FINE = {
    "patterns that would take for ever": request("GET", "/containers/json?all=1&filters=" + json.dumps({"name": ["(a*)*b", "(t|th|the)*x", "(h?){200}h{200}"]}).replace(" ", "")),
    "very many patterns": request("GET", "/containers/json?all=1&filters=" + json.dumps({"name": [f"^(a|b){k}.*c$" for k in range(1500)]}).replace(" ", "")),
    "names of networks and volumes by pattern": request("GET", "/networks?filters=" + json.dumps({"name": ["(b*)*x"]}).replace(" ", "")),
}


def damage(r, data):
    for _ in range(r.randint(1, 4)):
        at = r.randrange(len(data) + 1)
        end = min(at + r.randrange(40), len(data))
        data = r.choice([
            lambda: data[:at] + bytes([r.randrange(256)]) + data[at + 1:], lambda: data[:at] + r.choice(PIECES) + data[at:], lambda: data[:at] + data[end:],
            lambda: data[:at] + data[at:end] + data[at:], lambda: data[:at], lambda: data + r.choice(WHOLE)])()
    return data


class Fuzz:
    def __init__(self):
        self.sent = self.answers = self.none = 0
        self.wrong = []
        self.longest = 0
        self.stop = time.time() + SECONDS
        self.round = 0

    def connect(self):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(10)
        s.connect(Containers.socket)
        return s

    def ask(self, data, r=None):
        """What comes back, all of it, after the client has said that it sends no more."""
        with self.connect() as s:
            try:
                while data:
                    n = len(data) if r is None else r.choice([len(data), len(data), r.randint(1, 50)])
                    s.sendall(data[:n])
                    data = data[n:]
                if r is not None and r.random() < .15:
                    return None  # It leaves without a word.
                s.shutdown(socket.SHUT_WR)
                out = b""
                while piece := s.recv(65536):
                    out += piece
                    if len(out) > 1 << 24:
                        break
                return out
            except (BrokenPipeError, ConnectionResetError):
                return b""
            except OSError as e:
                if e.errno != errno.ENOTCONN:  # macOS says that when the other end has gone
                    raise
                return b""

    def guard(self, work, *args):
        try:
            work(*args)
        except Exception as e:
            self.wrong.append((work.__name__, repr(e)[-1500:]))

    def damaged(self, k):
        r = random.Random(SEED * 100 + 10 * self.round + k)
        while time.time() < min(self.stop, self.round_end):
            data = damage(r, r.choice(WHOLE))
            try:
                out = self.ask(data, r)
            except socket.timeout:
                self.wrong.append(("no answer", data[:300]))
                continue
            self.sent += 1
            if out:
                self.answers += 1
                if not out.startswith(b"HTTP/1.1 ") or b" 500 " in out[:20]:
                    self.wrong.append((out[:100], data[:300]))
            elif out is not None:
                self.none += 1

    def innocent(self):
        """Somebody who only wants to work."""
        while time.time() < self.stop:
            t = time.time()
            out = Containers.docker("run", "--rm", "--label", "innocent", ALPINE, "echo", "hello", timeout=20)
            self.longest = max(self.longest, time.time() - t)
            if out != "hello\n":
                self.wrong.append(("run", out))
            time.sleep(.05)

    def slow(self):
        """Clients that send a byte now and then, and never a whole request. All of them have to go after a while, or
        earlier if there are too many clients, see crowd()."""
        all = []
        for k in range(SLOW_ONES):
            s = self.connect()
            s.setblocking(False)
            s.send((b"POST /containers/create HTTP/1.1\r\nContent-Length: 100\r\n\r\n{", b"GET /_ping HT", b"POST /exec/1/start HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n64\r\n")[k % 3])
            all.append(s)
        since = time.time()
        while time.time() < since + SLOW + 4 and all:
            time.sleep(3)
            for s in all[:]:
                try:
                    s.send(b"a")
                except (BrokenPipeError, ConnectionResetError):
                    s.close()
                    all.remove(s)
        if all and SECONDS > SLOW:
            self.wrong.append(("slow clients that are still there", len(all)))
        for s in all:
            s.close()

    # Runs in the workspace: more clients than the engine lets in, some without a word and some that do not read.
    CROWD = r'''
import resource, socket, time
resource.setrlimit(resource.RLIMIT_NOFILE, (20000, 20000))
def connect():
    s = socket.socket(socket.AF_UNIX); s.connect("/run/docker.sock"); s.settimeout(10); return s
all = [connect() for _ in range(6000)]
s = connect(); s.sendall(b"GET /_ping HTTP/1.1\r\n\r\n"); assert s.recv(100).startswith(b"HTTP/1.1 200"), "a full house"
deaf = [connect() for _ in range(50)]
for s in deaf:
    s.setblocking(False)
    try:
        for _ in range(2000): s.send(b"GET /containers/json?all=1 HTTP/1.1\r\n\r\n" * 50)
    except (BlockingIOError, BrokenPipeError): pass
s = connect(); s.sendall(b"GET /_ping HTTP/1.1\r\n\r\n"); assert s.recv(100).startswith(b"HTTP/1.1 200"), "deaf ones"
time.sleep(1); print("fine")
'''

    def crowd(self):
        out = Containers.guest("python3 -", data=self.CROWD.encode())
        if out != "fine\n":
            self.wrong.append(("crowd", out))

    def run(self):
        print(f"seed {SEED}, {SECONDS:.0f} s", flush=True)
        Containers.setUpClass()
        try:
            for what in ("network", "volume"):
                Containers.docker(what, "prune", "-f", *(["-a"] if what == "volume" else []))
            Containers.docker("network", "create", "--subnet", "10.88.0.0/24", "net")
            Containers.docker("run", "-d", "--name", "there", "--memory", "64m", ALPINE, "sleep", "9999")
            # A damaged request can become one that deletes all images which nobody uses.
            Containers.docker("create", "--name", "needs-it", UBUNTU, "true")
            Containers.docker("run", "--rm", ALPINE, "true")
            time.sleep(1.5)
            test = Containers()
            before, store, processes, log = test.left(), test.at_rest(), test.processes(), Containers.guest("cat /var/log/boxcrane-docker.log")
            memory = lambda: {k: int(Containers.guest(f"grep VmRSS /proc/{p}/status").split()[1]) for k, p in test.processes().items() if p}
            rss = memory()
            for name, data in {**KNOWN, **FINE}.items():
                t = time.time()
                try:
                    out = self.ask(data)
                except socket.timeout:
                    out = b"nothing for a long time"
                if time.time() - t > 2 or out and not (out.startswith(b"HTTP/1.1 4") or out.startswith(b"HTTP/1.1 5") or b'"error"' in out or name in FINE and out.startswith(b"HTTP/1.1 200")):
                    self.wrong.append((name, time.time() - t, out[:200]))
            self.stop = time.time() + SECONDS
            others = [threading.Thread(target=self.guard, args=(f,)) for f in (self.innocent, self.slow, self.crowd)]
            for t in others:
                t.start()
            # What the first round takes for its tables stays. It must not become more each time.
            sizes, ids, pictures = [], 0, 0
            for self.round in range(ROUNDS):
                self.round_end = time.time() + SECONDS / ROUNDS - 2
                threads = [threading.Thread(target=self.guard, args=(self.damaged, k)) for k in range(THREADS)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                # Not that of somebody who is just about to start it.
                left = [x.split()[0] for x in Containers.docker("ps", "-a", "--no-trunc", "--filter", "status=created", "--filter", "status=exited", "--format", "{{.ID}} {{.Names}} {{.Labels}}").splitlines() if "innocent" not in x and " needs-it " not in x + " "]
                ids += len(left)
                for k in range(0, len(left), 50):
                    Containers.run_docker("rm", "-fv", *left[k:k + 50])
                Containers.run_docker("rm", "-fv", "net1", "ill")
                Containers.run_docker("network", "disconnect", "net", "there")
                for what in ("network", "volume"):
                    Containers.docker(what, "prune", "-f", *(["-a"] if what == "volume" else []))
                # That took this one as well, and the next round needs it.
                Containers.docker("network", "create", "--subnet", "10.88.0.0/24", "net")
                # And what images came of it.
                keep = {Containers.docker("inspect", "-f", "{{.Id}}", x).strip() for x in (ALPINE, UBUNTU)}
                made = {x for x in Containers.docker("images", "-aq", "--no-trunc").split()} - keep
                pictures += len(made)
                for k in range(0, len(made), 50):
                    Containers.run_docker("rmi", "-f", *sorted(made)[k:k + 50])
                sizes.append(memory()["docker"])
            for t in others:
                t.join()
            if sizes[-1] > sizes[0] * 1.3 + 4096:
                self.wrong.append(("memory", sizes))
            Containers.docker("run", "--rm", ALPINE, "true")
            for _ in range(80):
                after = test.left()
                if all(after[k] <= before[k] + (12 if k == "files" else 2) for k in before) and test.stored() == store:
                    break
                time.sleep(.1)
            else:
                self.wrong.append(("left behind", before, after, store, test.stored()))
            if test.processes() != processes:
                self.wrong.append(("processes", processes, test.processes()))
            said = Containers.guest("cat /var/log/boxcrane-docker.log")
            if said != log:
                self.wrong.append(("log", said[-2000:]))
            print(f"{self.sent} damaged requests: {self.answers} answers, {self.none} connections ended without one. {ids} containers and {pictures} images came of them.")
            print(f"longest `docker run` of an innocent client {self.longest * 1000:.0f} ms. KB of memory before {rss}, of the engine after each round {sizes}, after {memory()}. Left {before}, then {after}")
        finally:
            Containers.doClassCleanups()
        for w in self.wrong[:10]:
            print("WRONG", w)
        print("ok" if not self.wrong else f"{len(self.wrong)} mistakes", flush=True)
        return not self.wrong


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("ended by SIGTERM")))
    raise SystemExit(0 if Fuzz().run() else 1)
