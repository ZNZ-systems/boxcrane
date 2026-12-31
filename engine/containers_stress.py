"""Ten thousand containers one after the other, many at once, and what is left of them.

    DOCKER=/path/to/docker python3 engine/containers_stress.py [CONTAINERS] [AT ONCE]

It uses the workspace of containers_test.py, see there. Nothing may stay behind: no descriptor, cgroup, mount, namespace,
cable, folder or process, also none that only the kernel knows of, and no memory, neither in Linux nor on the Mac."""
import json
import re
import signal
import socket
import subprocess
import sys
import threading
import time

from containers_test import ALPINE, AT_ONCE as USUAL, BOX, NAME, Containers

COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000
AT_ONCE = int(sys.argv[2]) if len(sys.argv) > 2 else USUAL
ROUNDS = 5

LOOK = r'''
import glob, json, os
def read(p):
    try: return open(p).read()
    except OSError: return ""
own, r = {}, {}
for p in glob.glob("/proc/[0-9]*"):
    n = read(p + "/comm").strip()
    if n.startswith("boxcrane-") and n[9:] in ("keeper", "docker", "maker", "digger", "porter", "scribe", "logger") and ") Z " not in read(p + "/stat"): own[n[9:]] = p
r["files"] = sum(len(os.listdir(p + "/fd")) for p in own.values())
r["processes"] = len(own)
r["others"] = len([p for p in glob.glob("/proc/[0-9]*/comm") if read(p).strip() in ("boxcrane-spare", "boxcrane-enter", "boxcrane-errand", "boxcrane-layer")])
r["zombies"] = len([p for p in glob.glob("/proc/[0-9]*/stat") if ") Z " in read(p)])
r["groups"] = len(glob.glob("/sys/fs/cgroup/docker/*/")) + len(glob.glob("/sys/fs/cgroup/docker/*/*/"))
r["dying groups"] = int(read("/sys/fs/cgroup/cgroup.stat").split("nr_dying_descendants ")[1].split()[0])
r["mounts"] = read("/proc/self/mountinfo").count("\n")
r["cables"] = len(glob.glob("/sys/class/net/veth*"))
r["folders"] = len(os.listdir("/var/lib/boxcrane/docker/containers"))
r["volumes"] = len(os.listdir("/var/lib/boxcrane/docker/volumes"))
r["trash"] = len([n for n in os.listdir("/var/lib/boxcrane/docker") if n.startswith("trash-")])
# Also those that belong to nobody any more.
for n in ("net_namespace", "mnt_cache", "pid_namespace", "task_struct", "sock_inode_cache"):
    if objects := read(f"/sys/kernel/slab/{n}/objects"): r["kernel " + n] = int(objects.split()[0])
r["notes KB"] = os.path.getsize("/run/boxcrane/containers") // 1024
r["memory KB"] = {k: int(read(p + "/status").split("VmRSS:")[1].split()[0]) for k, p in own.items()}
m = dict((l.split(":")[0], int(l.split()[1])) for l in read("/proc/meminfo").split("\n") if l)
r["kernel's own MB"] = (m["SUnreclaim"] + m["KernelStack"] + m["PageTables"] + m["Percpu"]) // 1024
# What Linux keeps of files and names as long as nobody else needs the memory, and all the rest.
cache = m["Cached"] + m["Buffers"] + m["SReclaimable"]
r["cache MB"], r["in use MB"] = cache // 1024, (m["MemTotal"] - m["MemFree"] - cache) // 1024
r["pids"] = {k: p[6:] for k, p in own.items()}
print(json.dumps(r))
'''


class Socket(socket.socket):
    head = b""


class Client:
    """Just enough of HTTP, because http.client takes longer than the engine."""

    def send(self, method, path, body=None):
        s = Socket(socket.AF_UNIX)
        s.settimeout(60)
        s.connect(Containers.socket)
        data = json.dumps(body).encode() if body is not None else b""
        s.sendall(f"{method} {path} HTTP/1.1\r\nHost: d\r\nConnection: close\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data)
        return s

    def wait(self, c):
        """Once the engine has said that it listens. Or the container could be gone before that."""
        s = self.send("POST", f"/containers/{c}/wait?condition=removed")
        s.head = s.recv(4096)
        return s

    def rest(self, s, want=(200, 201, 204)):
        out = s.head
        while piece := s.recv(65536):
            out += piece
        s.close()
        status = int(out[9:12])
        if status not in want:
            raise AssertionError(out[-400:])
        return out.split(b"\r\n\r\n", 1)[1]

    def ask(self, *args, **kw):
        return self.rest(self.send(*args), **kw)

    def create(self, network, command, host={}, **more):
        return json.loads(self.ask("POST", "/containers/create", {"Image": ALPINE, "Cmd": command, "HostConfig": {"AutoRemove": True, "NetworkMode": network, **host}, **more}))["Id"]

    def run(self, network, code, command=None, **more):
        c = self.create(network, command or (["true"] if code == 0 else ["sh", "-c", f"exit {code}"]), **more)
        end = self.wait(c)
        self.ask("POST", f"/containers/{c}/start")
        got = re.search(rb'"StatusCode":(\d+)', self.rest(end))
        assert got and int(got[1]) == code, (c, code, got)

    def execute(self, c, tty):
        e = json.loads(self.ask("POST", f"/containers/{c}/exec", {"Cmd": ["sh", "-c", "echo in; exit 3"], "AttachStdout": True, "Tty": tty}))["Id"]
        assert b"in" in self.ask("POST", f"/exec/{e}/start", {"Detach": False, "Tty": tty}), "the command has said nothing"
        assert json.loads(self.ask("GET", f"/exec/{e}/json"))["ExitCode"] == 3

    def one(self, k):
        network = ("none", "bridge")[k % 2]
        kind = k // 2 % 10
        if kind < 4:
            self.run(network, k % 3)
        elif kind == 4:
            # Looked at again and again until it ends, also in the middle of that.
            self.run(network, 0, command=["sleep", ".02"], Healthcheck={"Test": ["CMD-SHELL", ("true", "sleep 9 & sleep 9", "exit 1")[k % 3]], "Interval": 1_000_000, "Timeout": 5_000_000})
        elif kind == 5:
            # A network of a user, a port of the Mac, and a volume that nobody has given a name.
            self.run("stress", 0, host={"PortBindings": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": ""}]}}, Volumes={"/v": {}})
        elif kind == 6:
            self.run(network, 0, Tty=True)
        elif kind == 7:
            c = self.create(network, ["sleep", "99"])
            self.ask("POST", f"/containers/{c}/start")
            for n in range(3):
                self.execute(c, n == 2)
            end = self.wait(c)
            self.ask("POST", f"/containers/{c}/kill")
            assert b'"StatusCode":137' in self.rest(end)
        elif kind == 8:
            c = self.create(network, ["true"])
            if k % 3:
                time.sleep(.003)
            self.ask("DELETE", f"/containers/{c}")
        else:
            # Kept, stopped, started again, and then gone with force.
            c = json.loads(self.ask("POST", "/containers/create", {"Image": ALPINE, "Cmd": ["sleep", "99"], "HostConfig": {"NetworkMode": network}}))["Id"]
            self.ask("POST", f"/containers/{c}/start")
            self.ask("POST", f"/containers/{c}/stop?t=0")
            self.ask("POST", f"/containers/{c}/start")
            self.ask("DELETE", f"/containers/{c}?force=1")


def look():
    """Once the engine is quiet, and has as many sandboxes ready as each time."""
    Client().run("none", 0)
    before = None
    for _ in range(60):
        time.sleep(.5)
        now = json.loads(Containers.guest("python3 -", data=LOOK.encode()))
        same = {k: v for k, v in now.items() if k in ("files", "groups", "cables", "folders", "mounts", "others")}
        if same == before and now["groups"] >= 6:
            break
        before = same
    sizes = []
    for vm in subprocess.run(["pgrep", "-f", f"^{BOX.parent}/boxcrane-vm --serve start {NAME}( |$)"], capture_output=True, text=True).stdout.split():
        now["files on the Mac"] = len(subprocess.run(["lsof", "-nP", "-a", "-p", vm], capture_output=True, text=True).stdout.splitlines())
        said = subprocess.run(["footprint", "-p", vm], capture_output=True, text=True).stdout
        if found := re.search(r"phys_footprint: ([\d.]+) (\w+)", said):
            sizes.append(float(found[1]) * {"KB": 1 / 1024, "MB": 1, "GB": 1024}[found[2]])
    now["footprint on the Mac, MB"] = round(max(sizes, default=0))
    return now


def main():
    Containers.setUpClass()
    mistakes = []
    try:
        numbers = iter(range(COUNT))
        lock = threading.Lock()

        def work(until):
            client = Client()
            while not mistakes:
                with lock:
                    k = next(numbers, None) if work.done < until else None
                    if k is None:
                        return
                    work.done += 1
                try:
                    client.one(k)
                except Exception as e:
                    mistakes.append((k, repr(e)[:600]))

        work.done = 0
        Containers.run_docker("network", "create", "stress")
        first = look()
        print("at first", json.dumps(first), flush=True)
        all = [first]
        for r in range(1, ROUNDS + 1):
            t = time.time()
            threads = [threading.Thread(target=work, args=(COUNT * r // ROUNDS,)) for _ in range(AT_ONCE)]
            for x in threads:
                x.start()
            for x in threads:
                x.join()
            took = time.time() - t
            all.append(look())
            print(f"after {work.done} containers, {COUNT / ROUNDS / took:.0f} each second:", json.dumps(all[-1]), flush=True)
        # Whether the rest is really only cache. Linux names the pages that are free to the Mac within some seconds.
        Containers.guest("sync; echo 3 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory; sleep 6")
        all.append(look())
        print("without what Linux keeps of files:", json.dumps(all[-1]), flush=True)
        # What the first round has brought stays: memory for tables, and code that was read.
        one, last = all[1], all[-1]
        for key in ("files", "processes", "others", "zombies", "groups", "mounts", "cables", "folders", "volumes", "trash"):
            if last[key] > first[key]:
                mistakes.append((key, [x[key] for x in all]))
        for key in [k for k in last if k.startswith("kernel ")] + ["dying groups"]:
            # Linux clears some of it away late, so what counts is that it does not grow with each round.
            if last[key] > max(x[key] for x in all[1:-1]) * 1.2 + 200:
                mistakes.append((key, [x.get(key) for x in all]))
        # Idle connections to the guest stay for the next clients, at most 16.
        if last["files on the Mac"] > first["files on the Mac"] + 20:
            mistakes.append(("files on the Mac", [x["files on the Mac"] for x in all]))
        for name, size in last["memory KB"].items():
            if size > one["memory KB"][name] * 1.1 + 512:
                mistakes.append(("memory", name, [x["memory KB"][name] for x in all]))
        for key, more in (("in use MB", 4), ("footprint on the Mac, MB", 10)):
            if last[key] > one[key] + more:
                mistakes.append((key, [x[key] for x in all]))
        if last["pids"] != first["pids"]:
            mistakes.append(("a process has ended", first["pids"], last["pids"]))
        said = Containers.guest("cat /var/log/boxcrane-docker.log")
        if said:
            mistakes.append(("log", said[-1000:]))
    finally:
        try:
            Containers.run_docker("network", "rm", "stress")
        finally:
            Containers.doClassCleanups()
    for m in mistakes[:10]:
        print("WRONG", m)
    print("ok" if not mistakes else f"{len(mistakes)} mistakes")
    return not mistakes


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("ended by SIGTERM")))
    raise SystemExit(0 if main() else 1)
