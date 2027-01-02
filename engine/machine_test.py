"""Run after agents.sh on Apple silicon. No access to the user's VM store."""
import concurrent.futures
import contextlib
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import resource
import re
import select
import shutil
import signal
import smoke
import socket
import statistics
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request

from smoke import APPLE, CHOICE, add_dead_blocks, allocated, bad_drive, copy_disk, fill_up, full_disk, read_slowly

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"
PANIC = """echo 2 >/proc/sys/vm/panic_on_oom
cd /sys/fs/cgroup; echo +memory >cgroup.subtree_control; mkdir small
echo 4M >small/memory.max; echo $$ >small/cgroup.procs; tail /dev/zero"""

# Whether this run asks for Docker's own engine. Tests that need one of the two say so themselves.
MOBY = CHOICE.get("BOXCRANE_DOCKER") == "moby"

# An image that needs no network: it only has links into the /usr of the workspace, which each container mounts.
IMPORT = "mkdir -p image/usr && cd image && ln -s usr/bin bin && ln -s usr/lib lib && tar -c . | docker import - guest\n"

# An image, a volume with a file and a container that has ended.
STORE = IMPORT + """docker volume create kept
docker run --name once --network none -v /usr:/usr:ro -v kept:/data guest sh -c 'echo saved >/data/file'"""

# For each line with a number N it replies with N small writes. Python leaves Nagle on.
PIECES = b"""import socketserver
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            for _ in range(int(line)):
                self.wfile.write(b"x")
socketserver.ThreadingTCPServer(("127.0.0.1", 8889), Handler).serve_forever()
"""

# Puts the new file in place as soon as its input ends, sooner than `cat && mv` can.
SWAP = """import os
with open("part", "wb") as f:
    while data := os.read(0, 9999): f.write(data); f.flush()
os.rename("part", "all")"""


def trim_functions(pause):
    """The part of ubuntu/start that gives file cache back, with a look every `pause` seconds and not every 10."""
    script = (BOX.parent / "ubuntu-start").read_text()
    return script[script.index("trim_docker() {"):script.index("trim_cache </dev/null")] + f"pause() {{ command sleep {pause}; }}\n"


class Workspace(smoke.Case):
    def setUp(self):
        # In the usual place the path would be too long for the socket of a workspace. Then
        # `boxcrane` cannot call it and leaves everything to boxcrane-vm.
        temp = tempfile.TemporaryDirectory(prefix="agent test ", dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.addCleanup(smoke.end_rest)
        self.home = Path(temp.name)
        self.env = {"HOME": temp.name, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", **CHOICE}
        self.box = BOX
        self.addCleanup(self.shutdown)

    def machine(self, *args, data=None, code=0, timeout=90, **kw):
        p = subprocess.run([self.box, "machine", *args], input=data, capture_output=True,
                           env=self.env, timeout=timeout, **kw)
        if code is None:
            self.assertNotEqual(p.returncode, 0, p.stdout)
        else:
            self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout

    def guest(self, *args, name="dev", **kw):
        return self.machine("exec", name, "--", *args, **kw)

    def start(self, name, *args, engine=None):
        """Starts a workspace, perhaps with BOXCRANE_DOCKER, and answers what its user is told."""
        env = {**self.env, **({"BOXCRANE_DOCKER": engine} if engine else {})}
        p = subprocess.run([self.box, "machine", "start", name, *args], env=env, capture_output=True, timeout=90)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stderr.decode()

    def engine(self, name="dev"):
        """Who runs the containers of a workspace: dockerd, which starts with the first question, or our own engine."""
        return self.guest("sh", "-c", """docker ps -q >/dev/null || exit
            pgrep -x dockerd >/dev/null && echo moby
            [ ! -e /run/boxcrane/engine.ready ] || echo native""", name=name).decode().strip()

    def stored(self, name="dev"):
        """Whether all that STORE has made is there, and of use."""
        out = self.guest("sh", "-ec", """docker images -q guest | wc -l; docker ps -aq --filter name=once | wc -l
            docker run --rm --network none -v /usr:/usr:ro -v kept:/data guest cat /data/file""", name=name)
        return out == b"1\n1\nsaved\n"

    def socket_on_the_mac(self, name="dev"):
        return self.home / "Library/Application Support/boxcrane/machines" / name / "docker.sock"

    def shutdown(self):
        # A signal to all of us must not end the stop. After one there is little time, see end_rest().
        own = {"start_new_session": True, "timeout": 5 if smoke.End.told else 90}
        for line in self.machine("list", **own).decode().splitlines():
            name, state, *_ = line.split()
            if state == "running":
                self.machine("stop", name, **own)

    def test_lifecycle(self):
        m = self.machine
        m("start", "../bad", code=125)
        m("start", "dev", "--cpus", "0", code=125)
        m("start", "dev", "--cpus", "2", "--memory", "3072")
        m("start", "dev", code=125)
        log = Path(m("config", "dev").decode().strip()).with_name("boot.log").read_text()
        if APPLE:
            self.assertIn("PIPE 262144\n", log, "libboxcrane.dylib is not in effect")
        else:
            self.assertGreater(int(re.search(r"PIPE (\d+)\n", log)[1]), 262144, "a narrow connection to the VM")
            self.assertNotIn("Apple's framework", log)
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
        # The Mac hears it, and forgets that there was no network.
        note = self.home / "Library/Application Support/boxcrane/machines/dev/no-network"
        for _ in range(20):
            if not note.exists():
                break
            time.sleep(.1)
        self.assertFalse(note.exists())

    @unittest.skipUnless(APPLE, "Linux in our own VMs is up before that write could be done, and its reads would wait for it")
    def test_fork_mounts_quickly(self):
        """macOS needs 30 ms for the first write to a cloned disk. Linux must not be the one that waits for it."""
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "512")
        waits = []
        for _ in range(3):
            m("fork", "dev", "copy")
            m("start", "copy", "--cpus", "2", "--memory", "512")
            # What Linux has spent on writes to its disk since it booted, in milliseconds. Without the
            # flushes, which it counts there too: a copy of a running disk needs four, 5 ms each.
            waits.append(int(self.guest("awk", '$3 == "vda" {print $11 - $20}', "/proc/diskstats", name="copy")))
            m("stop", "copy")
            m("rm", "copy", "--yes")
        self.assertLess(min(waits), 15, waits)

    def test_bx_is_boxcrane(self):
        """`bx` is a second name of the program. Also through links, and in messages of boxcrane-vm."""
        folder = self.home / "a folder"
        folder.mkdir()
        for file in ("boxcrane", "boxcrane-vm", "libboxcrane.dylib"):
            shutil.copy2(BOX.with_name(file), folder)
        os.link(folder / "boxcrane", folder / "bx")
        (self.home / "bin").mkdir()
        for name, to in ("bx", "bx"), ("crate", "bx"), ("boxcrane", "boxcrane"):
            (self.home / "bin" / name).symlink_to(folder / to)
        machine = self.home / "Library/Application Support/boxcrane/machines/dev"
        machine.mkdir(parents=True)
        (machine / "root.img").touch()
        for name, words, called in ("bx", [], "bx"), ("crate", [], "bx"), ("boxcrane", ["machine"], "boxcrane machine"):
            def says(*args):
                p = subprocess.run([self.home / "bin" / name, *words, *args], capture_output=True, env=self.env, timeout=10)
                return p.returncode, (p.stdout + p.stderr).decode()
            self.assertTrue(says("--help")[1].startswith(f"Usage: {called} "))
            self.assertEqual(says("strat", "dev"), (2, f'boxcrane: unknown command "strat"\nDid you mean: {called} start\n'))
            self.assertEqual(says("exec", "dev", "--", "true"), (125, f"engine: dev is stopped. Run {called} start dev\n"))

    def begin_like_the_first(self, *options):
        """Makes the workspace dev. From here on it starts as if it had the first network on the Mac, which takes macOS
        a while: with the address that it notes, before DHCP has answered. The Mac says so only if no other VM has a
        network, and a test must not depend on that. So this uses a copy of the engine whose start script does not ask.
        It also runs /etc/before, which can change what this start meets, and the functions in /etc/instead."""
        # macOS gives a VM no network if it starts in the moment in which the last other one leaves. So one stays.
        for _ in range(3):
            self.machine("start", "other", "--cpus", "1", "--memory", "512")
            if b" inet " in self.guest("ip", "-4", "address", "show", "dev", "eth0", name="other"):
                break
            self.machine("stop", "other")
        else:
            self.fail("macOS gives no network")
        self.machine("start", "dev", "--cpus", "2", "--memory", "1024", *options)
        self.guest("sudo", "bash", "-ec", """cd /opt/boxcrane; mv busybox busybox.real; echo 0 >/etc/dhcp-takes; touch /etc/before /etc/instead
            printf '#!/bin/sh\\ntest "$1" != udhcpc || sleep "$(cat /etc/dhcp-takes)"\\nexec /opt/boxcrane/busybox.real "$@"\\n' >busybox; chmod 755 busybox""")
        self.machine("stop", "dev")
        folder = self.home / "engine"
        folder.mkdir()
        for file in ("boxcrane", "boxcrane-vm", "libboxcrane.dylib", "kernel", "ramdisk"):
            shutil.copy2(BOX.with_name(file), folder)
        (folder / "ubuntu.img").symlink_to(BOX.with_name("ubuntu.img"))
        script = BOX.with_name("ubuntu-start").read_text()
        for line, after in (("unset BX_HOST_KEY BX_ADDRESSES", "first=yes addresses=$(cut -d' ' -f2 /var/lib/boxcrane/address || true)\n. /etc/before"), ("exec {early_word}<> <(:)", ". /etc/instead")):
            self.assertEqual(script.count(f"\n{line}\n"), 1)
            script = script.replace(f"\n{line}\n", f"\n{line}\n{after}\n")
        (folder / "ubuntu-start").write_text(script)
        self.box = folder / "boxcrane"
        self.machine("start", "dev")  # notes the address
        self.dhcp_has_answered()
        self.machine("stop", "dev")

    def dhcp_has_answered(self):
        self.guest("sh", "-c", "for i in $(seq 150); do test -e /run/boxcrane/confirmed && exit; sleep .1; done; cat /run/dhcp.log >&2; ip address >&2; exit 1")

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs the internet")
    def test_names_after_the_start(self):
        """macOS's DNS server drops all questions in the first seconds of a new network. glibc then waits 5 s, and musl gives up."""
        m = self.machine
        self.begin_like_the_first("--docker")
        m("start", "dev")
        self.guest("sh", "-c", "docker pull -q alpine:3.22 && docker network create own")
        self.guest("sudo", "sh", "-c", """echo 'iptables -w -t raw -I PREROUTING -p udp --sport 53 -j DROP
            (sleep 2.2; iptables -w -t raw -D PREROUTING -p udp --sport 53 -j DROP) </dev/null >/dev/null 2>&1 &' >/etc/before""")
        web = ("wget", "-q", "-T", "20", "-O", "/dev/null", "http://example.com")
        for who, command in {
            "glibc": ("curl", "-sS", "-m", "20", "-o", "/dev/null", "http://example.com"),
            "musl": ("sudo", "/opt/boxcrane/busybox", *web),
            "musl in a container": ("docker", "run", "--rm", "alpine:3.22", *web),
            "musl behind Docker's own DNS server": ("docker", "run", "--rm", "--network", "own", "alpine:3.22", *web),
        }.items():
            with self.subTest(who):
                self.machine("stop", "dev")
                m("start", "dev")
                began = time.monotonic()
                self.guest(*command)
                self.assertLess(time.monotonic() - began, 4.5)
        # Nothing of that stays.
        self.guest("sh", "-c", "for i in $(seq 60); do ip rule | grep -q 'dport 53' || exit 0; sleep .1; done; exit 1")
        self.assertNotIn(b"options", self.guest("cat", "/etc/resolv.conf"))

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs the internet")
    def test_network_follows_the_start(self):
        """The first network on the Mac takes macOS a while. The start does not wait for it, but the first command that needs it does."""
        m = self.machine

        def seconds(call, *args, **kw):
            began = time.monotonic()
            call(*args, **kw)
            return time.monotonic() - began

        web = ("curl", "-sS", "-m", "20", "-o", "/dev/null")
        self.begin_like_the_first()

        # A stop that comes before the network must not leave the disk to a VM that waits for it.
        for _ in range(2):
            m("start", "dev")
            m("stop", "dev")
            self.assertLess(seconds(m, "start", "dev"), 1.5)
            self.machine("stop", "dev")

        m("start", "dev")
        self.guest("sudo", "sh", "-c", "echo 2 >/etc/dhcp-takes")
        for url in ("https://example.com", "https://1.1.1.1"):  # with and without DNS
            self.machine("stop", "dev")
            self.assertLess(seconds(m, "start", "dev"), 1.5)
            self.guest(*web, url)
        # Once DHCP has answered, Linux asks for its neighbours as usual.
        self.guest("sh", "-c", "for i in $(seq 100); do grep -qx 0 /proc/sys/net/ipv4/neigh/eth0/app_solicit && exit; sleep .1; done; exit 1")

        # If only DHCP is silent, the network works, also after the 5 s that a start waits otherwise.
        self.guest("sudo", "sh", "-c", "echo 60 >/etc/dhcp-takes")
        self.machine("stop", "dev")
        self.assertLess(seconds(m, "start", "dev"), 1.5)
        self.guest(*web, "https://1.1.1.1")
        time.sleep(6)
        self.guest(*web, "https://1.1.1.1")

        # If the gateway is not there either, programs hear so after those 5 s, and the user too, once.
        self.guest("sudo", "sed", "-i", r"s/ \([0-9.]*\)\.1 / \1.250 /", "/var/lib/boxcrane/address")
        self.guest("mkdir", "project")  # where `run` goes

        def said(*args):
            return subprocess.run([self.box, "machine", *args], capture_output=True, env=self.env, timeout=30, stdin=subprocess.DEVNULL).stderr.decode()

        line = "boxcrane: macOS gave no network address. Shell, exec and forward work. The network comes up by itself once an address is free.\n"
        note = self.home / "Library/Application Support/boxcrane/machines/dev/no-network"
        for look in (("exec", "dev", "--", "true"), ("run", "dev", "--", "sudo", "true"), ("status",)):
            self.machine("stop", "dev")
            began = time.monotonic()
            self.assertEqual(said("start", "dev"), "")
            self.assertLess(time.monotonic() - began, 1.5)
            if look[0] == "exec":
                self.assertIn(line, said("exec", "dev", "--", *web, "https://1.1.1.1"))
                self.assertLess(time.monotonic() - began, 10)
            else:
                for _ in range(100):
                    if note.exists():
                        break
                    time.sleep(.1)
                self.assertEqual(said(*look), line.replace(": ", ": dev: ", 1) if look[0] == "status" else line)
            self.assertEqual(said(*look), "")

        # Nobody hears it any more once the network is there.
        self.guest("sudo", "sh", "-c", "echo 6 >/etc/dhcp-takes")
        self.machine("stop", "dev")
        m("start", "dev")
        for there in (True, False):
            for _ in range(150):
                if note.exists() == there:
                    break
                time.sleep(.1)
            self.assertEqual(note.exists(), there)
        self.assertEqual(said("exec", "dev", "--", *web, "https://1.1.1.1"), "")

        # An address that macOS does not keep for this workspace is never used.
        self.guest("sudo", "sh", "-c", "echo 2 >/etc/dhcp-takes; echo addresses=192.0.2.1 >/etc/before")
        self.machine("stop", "dev")
        self.assertGreater(seconds(m, "start", "dev"), 2)

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs a network of macOS")
    def test_changes_before_dhcp_stay(self):
        """Commands run before DHCP has answered. The answer must not undo what they have changed."""
        self.begin_like_the_first()
        self.machine("start", "dev")
        self.guest("sudo", "sh", "-c", "echo 1 >/etc/dhcp-takes")
        look = ("sh", "-c", "cat /etc/resolv.conf; ip -4 route show default; ip -4 -o address show dev eth0 | grep -c inet; cat /proc/sys/net/ipv4/neigh/eth0/mcast_solicit")
        for change in ("true", """printf 'nameserver 9.9.9.9\\noptions edns0\\n' >/etc/resolv.conf; ip address add 10.9.8.7/24 dev eth0
                ip route replace default via 10.9.8.1 dev eth0; echo 7 >/proc/sys/net/ipv4/neigh/eth0/mcast_solicit"""):
            self.machine("stop", "dev")
            self.machine("start", "dev")
            self.guest("sudo", "sh", "-ec", "test ! -e /run/boxcrane/confirmed; " + change)
            before = self.guest(*look)
            self.dhcp_has_answered()
            time.sleep(3)  # what the start has changed for a while is back by then
            after = self.guest(*look)
            if change == "true":
                self.assertEqual(before.replace(b"100000", b"3"), after)
            else:
                self.assertEqual(after, b"nameserver 9.9.9.9\noptions edns0\ndefault via 10.9.8.1 dev eth0 \n2\n7\n")
                self.assertEqual(before, after)

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs the internet")
    def test_dhcp_names_another_address(self):
        """What has begun with the noted address goes on, and nobody is without a way to the network for a moment."""
        self.begin_like_the_first()
        self.machine("start", "dev")
        self.dhcp_has_answered()  # it writes the note that is changed below
        _, own, _, router, _ = self.guest("cat", "/var/lib/boxcrane/address").decode().split()
        # One that nobody uses. macOS keeps those of old VMs on its list, with the time when they ended.
        leases = re.findall(r"ip_address=(\S+).*?lease=0x(\w+)", Path("/var/db/dhcpd_leases").read_text(), re.S)
        taken = {ip for ip, end in leases if int(end, 16) > time.time() - 60}
        wrong = next(ip for ip in (f"{router.rsplit('.', 1)[0]}.{n}" for n in range(254, 1, -1)) if ip not in taken and ip != own)

        # A server on the Mac, for this workspace only. It answers each byte.
        def serve(c, address):
            with c, contextlib.suppress(OSError):
                while address[0] in (own, wrong) and c.recv(1):
                    c.sendall(b"y" * 1000)

        def accept():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=serve, args=server.accept(), daemon=True).start()

        server = socket.create_server(("", 0), backlog=64)
        self.addCleanup(server.close)
        threading.Thread(target=accept, daemon=True).start()
        # Linux does not wait for the gateway here, so that connections begin before DHCP answers.
        self.guest("sudo", "sh", "-c", f"echo 1 >/etc/dhcp-takes; echo 'hold_packets() {{ :; }}' >/etc/instead; sed -i 's/ {own} / {wrong} /' /var/lib/boxcrane/address")
        self.machine("stop", "dev")
        self.machine("start", "dev")
        said = json.loads(self.guest("python3", "-c", """
import json, socket, sys, threading, time
to = sys.argv[1], int(sys.argv[2])
def call(times):
    n = 0
    with socket.create_connection(to, timeout=10) as s:
        try:
            for i in range(times):
                if i: time.sleep(.1)  # the next word is ours
                s.sendall(b"x")
                while n < 1000 * (i + 1):
                    if not (d := s.recv(4096)): return s.getsockname()[0], n
                    n += len(d)
        except OSError as e: return str(e), n
        return s.getsockname()[0], n
long = []; t = threading.Thread(target=lambda: long.extend(call(40))); t.start()
short, lost, end = [], [], time.monotonic() + 3
while time.monotonic() < end:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u: u.sendto(b"x", ("192.0.2.9", 9))
        short.append(call(1))
        time.sleep(.01)  # after 9,900 calls in two seconds the Mac does not answer any more
    except OSError as e: lost.append(str(e))
t.join(); print(json.dumps([long, short, lost]))""", router, str(server.getsockname()[1])))
        long, short, lost = said
        self.assertEqual((long, lost), ([wrong, 40000], []))
        self.assertEqual({n for _, n in short}, {1000})
        self.assertEqual({ip for ip, _ in short}, {own, wrong})
        self.guest("sh", "-c", "for i in $(seq 80); do ip -4 address show dev eth0 | grep -q ' %s/' || exit 0; sleep .1; done; exit 1" % wrong)
        self.assertEqual(self.guest("sh", "-c", "ip -4 route get 1.1.1.1 | grep -o 'src [0-9.]*'; sudo iptables -t nat -S | grep -c -e --syn -e -j.SNAT; true"), f"src {own}\n0\n".encode())

        # In another range nothing gets out before DHCP answers. What has begun by then must arrive too.
        self.guest("sudo", "sh", "-c", "echo >/etc/instead; read -r mac _ mask _ </var/lib/boxcrane/address; echo $mac 192.168.99.7 $mask 192.168.99.1 192.168.99.1 >/var/lib/boxcrane/address")
        self.machine("stop", "dev")
        self.machine("start", "dev")
        self.assertIn(b" 192.168.99.7/", self.guest("ip", "-4", "address", "show", "dev", "eth0"))
        self.guest("curl", "-sS", "-m", "20", "-o", "/dev/null", "https://1.1.1.1")

        # A program with musl asks the old gateway for a name, once more after 2.5 s, and then gives up.
        self.dhcp_has_answered()
        self.guest("sudo", "sh", "-c", "echo .2 >/etc/dhcp-takes; read -r mac _ mask _ </var/lib/boxcrane/address; echo $mac 192.168.99.7 $mask 192.168.99.1 192.168.99.1 >/var/lib/boxcrane/address")
        self.machine("stop", "dev")
        self.machine("start", "dev")
        self.guest("sudo", "/opt/boxcrane/busybox", "wget", "-q", "-T", "20", "-O", "/dev/null", "http://example.com")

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
        """The process of a crashed VM stays for a moment, see leave(). Its forwards must not."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("tmux", "new", "-d", "python3 -m http.server 8888 --bind 127.0.0.1")
        self.guest("sh", "-c", "until grep -q ':22B8 ' /proc/net/tcp; do sleep .05; done")
        # Its environment tells it from the process of a test that runs beside this one, or has just crashed too.
        hosts = subprocess.check_output(["pgrep", "-f", f"^{BOX}-vm --serve start dev"], text=True).split()
        host, = (int(pid) for pid in hosts if self.env["HOME"] in subprocess.run(["ps", "-wwE", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout)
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
            if APPLE:
                os.kill(host, 0)  # That was during its two seconds.

    def exec_until_up(self, script, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE):
        """Starts a command and returns its client once the command runs."""
        p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "bash", "-c", "touch up; " + script],
                             env=self.env, stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL,
                             # nohup or a script in the background may have switched them off for us.
                             preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL) for s in (signal.SIGINT, signal.SIGHUP)])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        if p.stdout:
            self.addCleanup(p.stdout.close)
        self.guest("sh", "-c", "for i in $(seq 100); do test -e up && exec rm up; sleep .05; done; exit 1", data=b"")
        return p

    def sleepers(self, want, seconds=3):
        """Waits until exactly these `sleep N` run in Linux."""
        for _ in range(seconds * 20):
            found = self.guest("sh", "-c", "pgrep -ax sleep | cut -d' ' -f3 | grep '^[3-9]..$' | sort; true", data=b"").decode().split()
            if found == want:
                return
            time.sleep(.05)
        self.assertEqual(found, want)

    def over_ssh(self, *words, **kw):
        """The same command by the way that `bx exec` takes if the command server is not there."""
        config = Path(self.machine("config", "dev").decode().strip())
        line = "exec " + " ".join("'" + w.replace("'", "'\\''") + "'" for w in words)
        return subprocess.run(["/usr/bin/ssh", "-F", config, "dev", line], env=self.env, capture_output=True, timeout=30, **kw)

    def has_server(self):
        """Whether the last command came through the command server. SSH names the caller's port."""
        return self.guest("sh", "-c", 'echo "$SSH_CLIENT"') == b"127.0.0.1 0 22\n"

    def test_killed_client_ends_command(self):
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        tree = "sleep 301 | sleep 302 & (sleep 303; true) & timeout 304 sleep 305 & sleep 306 >log 2>&1; true"
        far, terminal = os.openpty()
        line, writer = os.pipe()
        for fd in (far, terminal, line, writer):
            self.addCleanup(os.close, fd)
        with tempfile.TemporaryFile() as script:
            script.write(b"input\n" * 1000)
            null, pipe = subprocess.DEVNULL, subprocess.PIPE
            for sig, stdin, stdout in ((signal.SIGINT, terminal, terminal), (signal.SIGTERM, null, pipe), (signal.SIGHUP, script, null),
                                       (signal.SIGKILL, line, terminal), (signal.SIGKILL, null, pipe), (signal.SIGKILL, line, pipe),
                                       (signal.SIGKILL, script, pipe)):
                script.seek(0)
                client = self.exec_until_up(tree, stdin, stdout)
                client.send_signal(sig)
                self.assertEqual(client.wait(timeout=5), -sig)
                self.sleepers([])
        # Also while the client is paused, while its output is full, and with input that nobody reads.
        with open("/dev/zero", "rb") as zeros:
            for script, stdin in (("yes & sleep 310", subprocess.DEVNULL), ("yes & sleep 311", zeros)):
                client = self.exec_until_up(script, stdin)
                client.send_signal(signal.SIGSTOP)
                time.sleep(.3)
                self.assertEqual(self.guest("echo", "others go on"), b"others go on\n")
                client.kill()
                self.sleepers([])
        # A program in system() ignores the same signals as a background job of Bash.
        for script in ("python3 -c 'import os; os.system(\"sleep 312; true\")'", "awk 'BEGIN { system(\"sleep 312; true\") }'"):
            client = self.exec_until_up(script + " >log 2>&1; true")
            self.sleepers(["312"])
            client.kill()
            self.sleepers([])
        self.exec_until_up("trap '' TERM; sleep 307; sleep 308").kill()
        self.sleepers([], seconds=9)

    def test_killed_at_any_moment(self):
        """Also when Linux has only just made the process, which is slow with one CPU."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "1024")

        def call(i):
            line, writer = os.pipe()
            p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sh", "-c", "echo >>begun; exec sleep 309"], env=self.env,
                                 stdin=line if i % 2 else subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(.004 + i % 57 / 1000)
            p.kill()
            p.wait()
            os.close(line)
            os.close(writer)

        with concurrent.futures.ThreadPoolExecutor(30) as pool:
            list(pool.map(call, range(600)))
            self.assertGreater(int(self.guest("sh", "-c", "wc -l <begun")), 20, "killed before anything began")
            self.sleepers([])
            # The calls of killed clients keep their places until Linux gets to them. The next ones
            # must not take SSH for that reason. There they would run on.
            self.guest("sudo", "sh", "-c", """setsid sh -c 'for i in $(seq 12); do
                pkill -STOP -f ^-boxcrane-exec; sleep .3; pkill -CONT -f ^-boxcrane-exec; sleep .1; done; touch /run/thawed' >/dev/null 2>&1 </dev/null &""")
            list(pool.map(call, range(600)))
        for _ in range(100):
            if self.guest("sh", "-c", "test -e /run/thawed && echo yes; true"):
                break
            time.sleep(.1)
        self.sleepers([])

    def test_killed_client_spares_detached(self):
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        # Node forgets that a shell or nohup made it ignore signals.
        server = "node -e 'require(`http`).createServer((_, r) => r.end(`ok`)).listen(%d, `127.0.0.1`)' >log 2>&1 &"
        self.guest("sh", "-c", server % 8001)
        client = self.exec_until_up(server % 8002 + """
            nohup sleep 401 & setsid sleep 402 & tmux new-session -d 'sleep 403'; (sleep 404 >log 2>&1 &)
            sleep 405 >log 2>&1 &
            until curl -fs 127.0.0.1:8002 >/dev/null; do sleep .1; done; touch served
            sleep 406""")
        self.guest("sh", "-c", "for i in $(seq 100); do test -e served && exit; sleep .1; done; exit 1")
        client.kill()
        self.sleepers(["401", "402", "403", "404", "405"])
        time.sleep(6)  # longer than SIGKILL takes
        self.sleepers(["401", "402", "403", "404", "405"])
        for port in (8001, 8002):
            self.assertEqual(self.guest("curl", "-fsS", f"127.0.0.1:{port}"), b"ok")

    def test_killed_client_and_root(self):
        """The same rule for what runs below sudo, which agent can neither look at nor end."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        detached = """sudo nohup sleep 501 >log 2>&1 & nohup sudo sleep 502 >log 2>&1 & sudo setsid sleep 503 >log 2>&1 &
            sudo -b sleep 504 </dev/null >log 2>&1; sudo sleep 505 </dev/null >log 2>&1 & sudo -u nobody nohup sleep 506 >log 2>&1 &"""
        kept = ["501", "502", "503", "504", "505", "506"]
        up = lambda n: f"until [ $(pgrep -fc '^sleep 5') = {n} ]; do sleep .05; done; touch all;"
        wait = ("sh", "-c", "for i in $(seq 100); do test -e all && exec rm all; sleep .1; done; exit 1")
        client = self.exec_until_up(detached + f"""
            sudo sh -c 'sleep 507; sleep 508' & sudo bash -c 'sleep 509 & wait' & sudo -u nobody sh -c 'sleep 510; true' & sleep 511 & {up(10)}
            exec sudo timeout 512 sleep 512""")
        self.guest(*wait)
        client.kill()
        self.sleepers(kept)
        self.exec_until_up("exec sudo sh -c 'trap \"\" TERM; sleep 513; sleep 514'").kill()
        self.sleepers(kept, seconds=9)
        self.guest("sudo", "pkill", "-x", "sleep")

        # Without root's help, a process that cannot be judged stays. The others end.
        for what, change in (
            ("sudo wants a password", "echo 'agent ALL=(ALL) NOPASSWD: ALL, PASSWD: /run/boxcrane/boxcrane-exec' | sudo tee /etc/sudoers.d/zz >/dev/null"),
            ("sudo hangs", "sudo rm /etc/sudoers.d/zz; sudo cp -p /usr/bin/sudo /usr/bin/other; printf '#!/bin/sh\\nsleep 4; exec other \"$@\"' >slow; chmod +x slow; sudo mv slow /usr/bin/sudo"),
            ("sudo is missing", "other rm /usr/bin/sudo"),
        ):
            with self.subTest(what):
                self.guest("bash", "-c", change)
                root = "other" if "other" in change else "sudo"
                client = self.exec_until_up(f"{root} sleep 521 >log 2>&1 & {root} sh -c 'sleep 522; true' & nohup sleep 523 & sleep 524 & {up(4)} sleep 525")
                self.guest(*wait)
                client.kill()
                self.sleepers(["521", "522", "523"])
                time.sleep(6 if what == "sudo hangs" else 0)  # longer than that, and than SIGKILL takes
                self.sleepers(["521", "522", "523"])
                self.guest(root, "pkill", "-x", "sleep")
        self.guest("other", "cp", "-p", "/usr/bin/other", "/usr/bin/sudo")

    def test_exec_without_surprises(self):
        """A call that ends by itself does what it did over SSH."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        bx = f"'{BOX}' machine exec dev --"

        def mac(script):
            p = subprocess.run(["/bin/bash", "-c", script], env=self.env, capture_output=True, timeout=30)
            return p.returncode, p.stdout, p.stderr

        with self.subTest("a reader that leaves is no reason to stop, whatever the input does"):
            for i, stdin in enumerate(("</dev/null", "<<<input", "< <(sleep 2)", "< <(sleep .2; echo late)", "< <(head -c 300000 /dev/zero)")):
                self.assertEqual(mac(f"set -o pipefail; {bx} sh -c '(yes; true); sleep .5; touch done{i}' {stdin} | head -1")[:2], (0, b"y\n"), stdin)
                self.guest("rm", f"done{i}")
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                script = f"(sleep .4; seq 9) | {bx} sh -c 'cat >/dev/null; seq 100000 2>/dev/null; sleep .1; echo >>ran' | head -1"
                list(pool.map(mac, [script] * 16))
            self.assertEqual(self.guest("sh", "-c", "wc -l <ran"), b"16\n")

        with self.subTest("all input arrives, also when Linux gives this user only small pipes"):
            crowd = self.exec_until_up("exec python3 -c 'import os, time; p = [os.pipe() for _ in range(1100)]; open(\"crowd\", \"w\"); time.sleep(60)'")
            self.guest("sh", "-c", "for i in $(seq 100); do test -e crowd && exit; sleep .1; done; exit 1")
            for size in (0, 5, 40000, 65536, 65537, 9000000):
                data = os.urandom(size)
                with tempfile.TemporaryFile() as f:
                    f.write(b"skipped" + data)
                    f.seek(7)
                    out = subprocess.run([BOX, "machine", "exec", "dev", "--", "cat"], env=self.env, stdin=f, capture_output=True, timeout=20)
                self.assertEqual((out.returncode, len(out.stdout), out.stdout == data), (0, size, True))
                self.assertEqual(self.guest("cat", data=data), data)
            crowd.kill()

        with self.subTest("a flood on one output does not hold back the other, however slowly it is read"):
            for loud, quiet, word in (("stdout", "stderr", "echo late >&2"), ("stderr", "stdout", "echo late")) * 2:
                flood = f"import os\nwhile True: os.write({1 if loud == 'stdout' else 2}, bytes(1 << 20))"
                reader, writer = os.pipe()
                self.addCleanup(os.close, reader)
                p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sh", "-c", f'python3 -c "$0" & sleep .2; {word}; wait', flood],
                                     env=self.env, stdin=subprocess.DEVNULL, **{loud: writer, quiet: subprocess.PIPE})
                os.close(writer)
                pipe = getattr(p, quiet)
                for clean in (pipe.close, p.wait, p.kill):
                    self.addCleanup(clean)
                # About 2 MB are on their way at any time. The word comes after those, not after all.
                taken = 0
                while not select.select([pipe], [], [], .02)[0]:
                    taken += len(os.read(reader, 40000))
                    self.assertLess(taken, 6 << 20, f"{quiet} waits behind {loud}")
                self.assertEqual(os.read(pipe.fileno(), 100), b"late\n")
                p.kill()

        with self.subTest("a program may write a lot before it reads the first answer"):
            p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "cat"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.addCleanup(p.kill)
            data = os.urandom(3000000)
            writer = threading.Thread(target=lambda: (p.stdin.write(data), p.stdin.close()))
            writer.start()
            writer.join(timeout=10)
            self.assertFalse(writer.is_alive(), "blocked")
            self.assertEqual(p.stdout.read(), data)
            p.stdout.close()

        with self.subTest("input is a pipe, never a socket: BusyBox cat would hold back what comes next"):
            ours, theirs = socket.socketpair()
            far, terminal = os.openpty()
            for fd in (ours, theirs):
                self.addCleanup(fd.close)
            for fd in (far, terminal):
                self.addCleanup(os.close, fd)
            for stdin in (subprocess.DEVNULL, subprocess.PIPE, ours, terminal):
                p = subprocess.run([BOX, "machine", "exec", "dev", "--", "readlink", "/proc/self/fd/0"], env=self.env, stdin=stdin,
                                   stdout=subprocess.PIPE, timeout=10)
                self.assertEqual(p.stdout[:6], b"pipe:[")
            data = os.urandom(3000000)
            self.assertEqual(self.guest("sudo", "/opt/boxcrane/busybox", "cat", data=data), data)

        with self.subTest("a command that leaves its input unread still has its exit code"):
            for _ in range(10):
                self.guest("sh", "-c", "head -c 5 >/dev/null; exit 3", data=bytes(5000000), code=3)

        with self.subTest("Bash finds the program, and no other one of the same name later in PATH"):
            self.guest("bash", "-ec", """mkdir one two; cp .bashrc saved
                printf '#!/none\\n' >one/tool; cp /bin/true one/busy
                for f in tool busy plain; do printf '#!/bin/sh\\necho wrong\\n' >two/$f; done; echo 'echo $0 $#; exit 3' >one/plain; chmod +x one/* two/*
                (echo 'export PATH=~/one:~/two:$PATH RC=x$RC'; cat saved) >.bashrc""")
            self.guest("tool", code=127)
            self.guest("sh", "-c", "exec 9>>one/busy; setsid sleep 3 >/dev/null 2>&1 </dev/null &")
            self.guest("busy", code=126)
            self.assertEqual(self.guest("plain", "a b", code=3), b"/home/agent/one/plain 1\n")
            self.guest("no-such-command", code=127)
            self.guest("/etc/passwd", code=126)

        with self.subTest("the same login as with SSH"):
            look = """import os, resource
for k, v in sorted(os.environ.items()): print(k, v if not k.startswith("SSH_") else len(v.split()))
print(os.getresuid(), os.getresgid(), os.getgroups(), os.getcwd(), os.umask(0), os.nice(0), os.getsid(0) == os.getpid())
for n in sorted(dir(resource)):
    if n.startswith("RLIMIT_"): print(n, resource.getrlimit(getattr(resource, n)))
for line in open("/proc/self/status"):
    if line.startswith(("Sig", "Cap", "NoNew", "Secc")): print(line.strip())
for n in sorted(os.listdir("/proc/self/fd")): print(n, os.readlink("/proc/self/fd/" + n).split(":")[0] if int(n) < 3 else "")
for n in ("oom_score_adj", "cgroup"): print(open("/proc/self/" + n).read())
try: os.wait()
except ChildProcessError: print("no child")"""
            ours, theirs = self.guest("python3", "-c", look, data=b""), self.over_ssh("python3", "-c", look, input=b"")
            self.assertIn(b"RC x\n", ours)
            self.assertEqual(ours.decode(), theirs.stdout.decode())
            for words in (("sh", "-c", "kill -9 $$"), ("sh", "-c", "sleep .2 & echo hi; exit 4"), ("printf", "%s|", "é", "", "it's", "$HOME")):
                p = self.over_ssh(*words, stdin=subprocess.DEVNULL)
                self.assertEqual(self.guest(*words, code=p.returncode), p.stdout, words)

    def test_input_that_breaks_off(self):
        """A command never takes the part of its input that has arrived for all of it."""
        self.machine("start", "dev", "--cpus", "2", "--memory", "512")
        def call(stdin, *words):
            p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", *words], env=self.env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for clean in (p.stdout.close, p.stderr.close, p.wait, p.kill):
                self.addCleanup(clean)
            return p

        def result(p):
            return *p.communicate(timeout=20), p.returncode

        def until(test):
            self.guest("sh", "-c", f"for i in $(seq 400); do {test} && exit; sleep .01; done; exit 1")

        with self.subTest("a directory, a socket without a connection: nothing runs"):
            folder = os.open("/", os.O_RDONLY)
            self.addCleanup(os.close, folder)
            self.assertEqual(result(call(folder, "touch", "ran")), (b"", b"boxcrane: cannot read the input: Is a directory\n", 125))
            for lonely in (socket.socket(), socket.create_server(("127.0.0.1", 0))):
                with lonely:
                    self.assertEqual(result(call(lonely, "touch", "ran")), (b"", b"boxcrane: cannot read the input: Socket is not connected\n", 125))
            self.guest("test", "!", "-e", "ran")

        with self.subTest("a connection that is reset"):
            with socket.create_server(("127.0.0.1", 0)) as server, socket.create_connection(server.getsockname()) as far:
                near, _ = server.accept()
                with near:
                    p = call(near, "python3", "-c", SWAP)
                far.sendall(b"half")
                until("test -s part")
                far.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.assertEqual(result(p), (b"", b"boxcrane: cannot read the input: Connection reset by peer\n", 125))
            self.guest("sh", "-c", "sleep .2; rm part; test ! -e all")

        with self.subTest("a client that is killed"):
            for words in (("python3", "-c", SWAP), ("sudo", "python3", "-c", SWAP), ("sh", "-c", "cat >part && mv part all")) * 5:
                line, writer = os.pipe()
                p = call(line, *words)
                os.close(line)
                os.write(writer, b"half")
                until("test -s part")
                p.kill()
                p.wait()
                os.close(writer)
                self.guest("sh", "-c", "sleep .2; sudo rm part; test ! -e all")

        with self.subTest("every message of a datagram socket arrives"):
            near, far = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            with near, far:
                for text in (b"one ", b"two ", b""):  # an empty one is the end
                    far.send(text)
                self.assertEqual(result(call(near, "cat")), (b"one two ", b"", 0))

        with self.subTest("a named pipe ends with its last writer, however late that comes"):
            fifo = self.home / "fifo"
            os.mkfifo(fifo)
            reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)  # or this would wait for the writer
            p = call(reader, "cat")
            os.close(reader)
            time.sleep(.3)
            # Fails if nobody reads the pipe any more, where a normal open would wait for ever.
            with open(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK), "wb", buffering=0) as writer:
                for text in (b"one ", b"two "):
                    time.sleep(.3)
                    writer.write(text)
            self.assertEqual(result(p), (b"one two ", b"", 0))

        with self.subTest("what ignores SIGTERM ends with its input, long before SIGKILL"):
            for sudo in ((), ("sudo",)):
                line, writer = os.pipe()
                p = call(line, *sudo, "sh", "-c", "trap '' TERM; echo >up; cat; echo >ended")
                os.close(line)
                until("test -e up")
                p.kill()
                os.close(writer)
                until("test -e ended")
                self.guest("sudo", "rm", "up", "ended")

        with self.subTest("no input, or a terminal that this job may not read, is just the end"):
            bx = f"'{BOX}' machine exec dev -- sh -c 'cat; echo end'"
            for none in ("<&-", "0>/dev/null"):
                p = subprocess.run(["/bin/bash", "-c", f"{bx} {none}"], env=self.env, capture_output=True, timeout=20)
                self.assertEqual((p.stdout, p.stderr, p.returncode), (b"end\n", b"", 0))
            pid, terminal = pty.fork()
            if pid == 0:
                os.execve("/bin/bash", ["bash", "-c", f"trap '' TTIN; set -m; {bx} >'{self.home}/said' 2>&1 & wait"], self.env)
            os.write(terminal, b"typed\n")
            for _ in range(200):
                if (self.home / "said").exists() and (self.home / "said").read_bytes():
                    break
                time.sleep(.05)
            os.close(terminal)  # or the shell waits at its end until someone reads what was typed
            os.waitpid(pid, 0)
            self.assertEqual((self.home / "said").read_bytes(), b"end\n")

    def test_all_output_arrives(self):
        """Or the call fails and says why. Output must never be cut without a word."""
        self.machine("start", "dev", "--cpus", "2", "--memory", "512")
        lines = b"".join(b"%d\n" % i for i in range(1, 200001))
        bx = f"'{BOX}' machine exec dev --"
        open_input, writer = os.pipe()  # boxcrane passes calls with input on to boxcrane-vm and does the others itself
        for fd in (open_input, writer):
            self.addCleanup(os.close, fd)
        for stdin, stream in ((stdin, stream) for stdin in (subprocess.DEVNULL, open_input) for stream in ("stdout", "stderr")):
            to = " >&2" if stream == "stderr" else ""
            with self.subTest("a full pipe that does not block", stdin=stdin, stream=stream):
                code, data = read_slowly([BOX, "machine", "exec", "dev", "--", "sh", "-c", "seq 1 200000" + to], stream, stdin=stdin, env=self.env)
                self.assertEqual((code, len(data), data == lines), (0, len(lines), True))
            with self.subTest("a full disk", stdin=stdin, stream=stream), full_disk() as disk, open(disk + "/out", "wb") as f, tempfile.TemporaryFile() as rest:
                out = {"stdout": rest, "stderr": rest, stream: f}
                p = subprocess.run([BOX, "machine", "exec", "dev", "--", "sh", "-c", f"head -c 5000000 /dev/zero{to} && echo finished >state"], stdin=stdin, env=self.env, timeout=20, **out)
                self.assertEqual(p.returncode, 125)
                self.assertEqual(self.guest("sh", "-c", "cat state; >state"), b"finished\n")
                if stream == "stdout":
                    rest.seek(0)
                    self.assertEqual(rest.read(), b"boxcrane: cannot write the output: No space left on device\n")

        # An output that the caller has closed is like /dev/null. Nothing else may get its number.
        for closed in ("2>&-", ">&-", ">&- 2>&-", "<&- >&- 2>&-"):
            for stdin in ("</dev/null", "< <(sleep .1)"):
                with self.subTest("closed", closed=closed, stdin=stdin):
                    script = f"{bx} sh -c 'echo out; echo err >&2; echo finished >state; exit 3' {stdin} {closed}"
                    p = subprocess.run(["/bin/bash", "-c", script], env=self.env, capture_output=True, timeout=20)
                    said = b"" if ">&-" in closed.replace("2>&-", "") else b"out\n", b"" if "2>&-" in closed else b"err\n"
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (3, *said))
                    self.assertEqual(self.guest("sh", "-c", "cat state; >state"), b"finished\n")

        def lines_of(script):
            p = subprocess.run(["/bin/bash", "-c", script], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60)
            return p.stdout.count(b"\n")

        with self.subTest("many calls that share one pipe, which ssh makes non-blocking"):
            self.assertEqual(lines_of(f"for i in $(seq 90); do {bx} seq 10000 & done | (sleep .5; cat)"), 900000)
            self.assertEqual(lines_of(f"('{BOX}' machine ssh dev <<<'sleep 2' & sleep .7; {bx} seq 200000; wait) | (sleep 1.2; cat)"), 200000)
        with self.subTest("a terminal that does not block"):
            far, terminal = os.openpty()
            fcntl.fcntl(terminal, fcntl.F_SETFL, os.O_NONBLOCK)
            with subprocess.Popen([BOX, "machine", "exec", "dev", "--", "seq", "40000"], env=self.env, stdin=subprocess.DEVNULL, stdout=terminal) as p:
                os.close(terminal)
                time.sleep(.3)
                data = b""
                with contextlib.suppress(OSError):  # a terminal may end with one
                    while part := os.read(far, 4096):
                        data += part
            os.close(far)
            self.assertEqual((p.returncode, data.count(b"\n")), (0, 40000))

    def test_exec_without_command_server(self):
        """Without its help commands take SSH, and none runs twice or gets lost."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        self.assertTrue(self.has_server())
        server = "$(pgrep -u agent -of '^-boxcrane-exec')"

        # A new login after a change, as with SSH. sshd alone knows what to do with these files.
        self.guest("sudo", "sh", "-c", "echo NEW=yes >>/etc/environment; groupadd fans; usermod -aG fans agent")
        self.assertIn(b"fans", self.guest("sh", "-c", "id -Gn; test $NEW = yes"))
        self.assertTrue(self.has_server())
        for file in ("$HOME/.pam_environment", "$HOME/.ssh/rc", "/etc/ssh/sshrc"):
            with self.subTest("left to sshd", file=file):
                self.guest("sh", "-c", f"mkdir -p .ssh; echo | sudo tee {file}")
                self.assertFalse(self.has_server())
                self.guest("sh", "-c", f"sudo rm {file}")
                self.assertTrue(self.has_server())

        def once(what):
            self.guest("sh", "-c", ": >runs")
            began = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(5) as pool:
                list(pool.map(lambda i: self.guest("sh", "-c", f"echo {i} >>runs"), range(20)))
            self.assertLess(time.monotonic() - began, 20, what)
            self.assertEqual(sorted(map(int, self.guest("cat", "runs").split())), list(range(20)), what)

        def back():
            for _ in range(100):
                if self.has_server():
                    return
                time.sleep(.05)
            self.fail("the command server does not come back")

        self.guest("sh", "-c", f"kill -STOP {server}")
        once("server frozen")
        self.assertFalse(self.has_server())
        self.guest("sh", "-c", f"kill -CONT {server}")
        back()
        for _ in range(5):
            self.guest("sh", "-c", f"kill -KILL {server}")
            once("server killed")
            back()
        self.guest("sudo", "pkill", "-KILL", "-f", "^boxcrane-commands")
        self.guest("sh", "-c", f"kill -KILL {server}")
        once("nobody starts it again")
        self.assertFalse(self.has_server())
        self.machine("stop", "dev")

    def test_start_without_ssh(self):
        """A broken SSH login does not keep a workspace from starting, but it is not kept secret."""
        m = self.machine
        m("start", "dev", "--cpus", "1", "--memory", "512")
        folder = Path(m("config", "dev").decode().strip()).parent
        self.guest("sudo", "sh", "-c", "cp /etc/pam.d/sshd /root/kept; echo 'account required pam_deny.so' >/etc/pam.d/sshd")
        m("stop", "dev")
        m("start", "dev")
        self.assertEqual(self.guest("echo", "hi"), b"hi\n")
        for _ in range(100):
            if (folder / "ssh-failed").exists():
                break
            time.sleep(.1)
        self.assertIn("boxcrane: SSH does not work: ", (folder / "boot.log").read_text())
        p = subprocess.run([BOX, "machine", "ssh", "dev"], env=self.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
        self.assertEqual(p.returncode, 125)
        self.assertIn(b"SSH does not work in dev, only exec and run do.", p.stderr)
        m("fork", "dev", "copy")
        self.guest("sudo", "cp", "/root/kept", "/etc/pam.d/sshd")
        p = subprocess.run([BOX, "machine", "ssh", "dev"], env=self.env, capture_output=True, input=b"echo works", timeout=20)
        self.assertEqual((p.returncode, p.stdout[-6:]), (0, b"works\n"), p.stderr)
        self.assertFalse((folder / "ssh-failed").exists())
        self.guest("sudo", "sh", "-c", "echo 'account required pam_deny.so' >/etc/pam.d/sshd")
        m("stop", "dev")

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

    def test_stop_during_uploads(self):
        """It ends one process after the other. No command may take the end of the first for that of its input."""
        m = self.machine
        m("start", "dev", "--cpus", "4", "--memory", "1024")

        def upload(i, *sudo, ignore):
            swap = "import signal; signal.signal(15, signal.SIG_IGN)\n" * ignore + SWAP
            p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", *sudo, "sh", "-c", 'mkdir "$0"; cd "$0"; exec python3 -c "$1"', f"up{i}", swap],
                                 env=self.env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            with contextlib.suppress(BrokenPipeError):  # the workspace may be gone already
                os.write(p.stdin.fileno(), b"half")
            self.addCleanup(p.stdin.close)
            return p

        for way in ("directly", "through SSH"):
            with self.subTest(way):
                if way == "through SSH":
                    self.guest("sh", "-c", "sudo rm -r up*; mkdir -p .ssh; echo true >.ssh/rc")
                    self.assertFalse(self.has_server())
                # Half of them below sudo, and half of each kind ignore SIGTERM.
                uploads = [upload(i, *["sudo"][:i % 2], ignore=i // 2 % 2) for i in range(40)]
                self.guest("sh", "-c", "for i in $(seq 900); do test $(find up* -name part -size +0 | wc -l) = 40 && exit; sleep .01; done; exit 1")
                # And more that only begin while it stops.
                stop = subprocess.Popen([BOX, "machine", "stop", "dev"], env=self.env, stderr=subprocess.PIPE)
                late = []
                while stop.poll() is None and len(late) < 60:
                    late.append(upload(40 + len(late), "sudo", ignore=True))
                    time.sleep(.005)
                self.assertEqual((stop.wait(timeout=30), stop.stderr.read()), (0, b""))
                stop.stderr.close()
                for p in uploads:
                    self.assertEqual(p.wait(timeout=10), 255)
                for p in late:
                    p.wait(timeout=10)
                m("start", "dev")
                self.assertEqual(self.guest("sh", "-c", "ls -d up*/all 2>/dev/null; ls -d up?/part up[123]?/part | wc -l"), b"40\n")

    def test_stop_takes_no_more_calls(self):
        """Each new command would have to be told and waited for as well."""
        self.machine("start", "dev", "--cpus", "2", "--memory", "512")
        self.exec_until_up("trap '' TERM; while :; do sleep .1; done")  # the stop has to wait for this
        config = Path(self.machine("config", "dev").decode().strip())
        shared = ["/usr/bin/ssh", "-F", config, "-O", "check", "dev"]  # `bx start` does not wait for it
        self.assertTrue(any(subprocess.run(shared, capture_output=True).returncode == 0 or time.sleep(.05) for _ in range(100)))
        stop = subprocess.Popen([BOX, "machine", "stop", "dev"], env=self.env)
        time.sleep(.15)
        for data in (None, b"input"):
            p = subprocess.run([BOX, "machine", "exec", "dev", "--", "touch", "late"], env=self.env, capture_output=True, timeout=20,
                               **({"input": data} if data else {"stdin": subprocess.DEVNULL}))
            self.assertEqual(p.returncode, 125, p.stderr)
            self.assertRegex(p.stderr, b"^(boxcrane: dev is stopping\n$|engine: dev is stopped)")
        p = subprocess.run(["/usr/bin/ssh", "-F", config, "dev", "touch late"], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        self.assertEqual(p.returncode, 255, p.stderr)
        self.assertEqual(stop.wait(timeout=30), 0)
        self.machine("start", "dev")
        self.guest("test", "!", "-e", "late")

    def test_stop_lets_programs_finish(self):
        """Also those with a terminal of their own. What handles SIGTERM may not handle SIGHUP."""
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "512")
        last = """import os, signal, sys, time
def end(*_): time.sleep(.1); open(sys.argv[1] + ".done", "w").close(); os._exit(0)
signal.signal(signal.SIGTERM, end); open(sys.argv[1] + ".up", "w").close()
while True: time.sleep(1)"""
        self.guest("sh", "-c", "cat >last.py", data=last.encode())
        ways = {"exec": "exec python3 last.py exec", "sudo": "exec sudo python3 last.py sudo", "terminal": "exec script -qc 'python3 last.py terminal' /dev/null",
                "tmux": "tmux new-session -d; tmux send-keys 'python3 last.py tmux & disown' Enter", "detached": "nohup python3 last.py detached >/dev/null 2>&1 &"}
        for ssh in (False, True):
            with self.subTest("through SSH" if ssh else "directly"):
                self.guest("sh", "-c", "sudo rm -f *.up *.done" + "; mkdir -p .ssh; echo true >.ssh/rc" * ssh)
                self.assertEqual(self.has_server(), not ssh)
                for line in ways.values():
                    p = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sh", "-c", line], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self.addCleanup(p.wait)
                    self.addCleanup(p.kill)
                self.guest("sh", "-c", f"for i in $(seq 500); do test $(ls *.up | wc -l) = {len(ways)} && exit; sleep .02; done; ls *.up; exit 1")
                m("stop", "dev")
                m("start", "dev")
                self.assertEqual(self.guest("sh", "-c", "ls *.done").decode().split(), sorted(f"{way}.done" for way in ways))

    def test_stop_finds_the_orphans(self):
        """A process whose parent ends while the stop looks at them all is still there."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        script = (BOX.parent / "ubuntu-start").read_text()
        others = script[script.index("others() {"):].split("\n}\n")[0] + "\n}\n"
        # The server 9050 was still there when its child 9040 was read, and then it was gone. 9041 is
        # a child of the first process, and 3 one of the kernel.
        look = """set -euo pipefail; cd "$(mktemp -d)"
            for line in "1 init 0" "2 kthreadd 0" "3 kworker 2" "$PPID tini 1" "$$ bash $PPID" "9040 boxcrane-exec 9050" "9042 python3 9040" "9041 init 1"; do
                read -r pid name parent <<<"$line"; mkdir -p "proc/$pid"; echo "$pid ($name) S $parent 0 0 0 0 0 0 0 0 0 0 0 0 0 20 0 1 0 0" >"proc/$pid/stat"
            done\n""" + others.replace("/proc/", "proc/") + 'others; echo "${found[@]} ${last[@]} busy=$busy"'
        self.assertEqual(self.guest("bash", "-c", look), b"9042 9040 busy=1\n")

    def test_stop_near_end_of_start(self):
        """The start then cannot log in. It must not take that for a broken workspace and kill it."""
        m = self.machine
        m("start", "dev", "--cpus", "2", "--memory", "512")
        folder = Path(m("config", "dev").decode().strip()).parent
        # Keeps the server for commands away, and Linux from ending at once. It counts from the
        # line "ready", because that one waits for DHCP, which may have to ask twice.
        self.guest("sudo", "bash", "-c", """cd /usr/bin; cp -p su su.real
            printf '#!/bin/sh\\ntrap "" TERM; until test -e /run/boxcrane/init.pid; do sleep .05; done; sleep 1.5; exec /usr/bin/su.real "$@"\\n' >su.new; chmod 755 su.new; mv su.new su""")
        m("stop", "dev")
        with subprocess.Popen([BOX, "machine", "start", "dev"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as start:
            for _ in range(2000):
                if any(b"\nready\n" in log.read_bytes() for log in folder.glob("start-*.log")):
                    break
                time.sleep(.005)
            m("stop", "dev")
            self.assertEqual(start.wait(timeout=30), 125)
            self.assertEqual(start.stderr.read(), b"engine: dev was stopped while it started\n")
        self.assertEqual((folder / "stopped").read_text(), "clean")
        m("start", "dev")
        self.assertEqual(self.guest("echo", "hi"), b"hi\n")

    def test_first_ssh_is_quiet(self):
        """`bx start` leaves the login to the background. Nobody who comes at the same time may notice."""
        repo = self.home / "repo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", "--allow-empty"], check=True)
        config = self.home / "Library/Application Support/boxcrane/machines/dev/ssh_config"

        def ssh(_):
            p = subprocess.run(["/usr/bin/ssh", "-F", config, "dev", "echo hi"], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            return p.returncode, p.stdout, p.stderr

        def bx(*args):
            p = subprocess.run([BOX, "machine", *args], env=self.env, input=b"echo hi\n", capture_output=True, timeout=30)
            return p.returncode, p.stdout[-3:], p.stderr.replace(b"Pseudo-terminal will not be allocated because stdin is not a terminal.\r\n", b"")

        with concurrent.futures.ThreadPoolExecutor(10) as pool:
            for pause in (0, 0, .05, 1):
                for calls in (lambda: [ssh(0)], lambda: list(pool.map(ssh, range(10))), lambda: list(pool.map(lambda i: ssh(i) if i % 2 else bx("ssh", "dev"), range(6)))):
                    self.machine("start", "dev", "--cpus", "2", "--memory", "512")
                    time.sleep(pause)
                    self.assertEqual({*calls()}, {(0, b"hi\n", b"")})
                    self.machine("stop", "dev")
        for args in (("import", "dev", repo), ("diff", "dev")):
            self.machine("start", "dev")
            self.assertEqual(bx(*args)[::2], (0, b""))
            # From here on ssh may renew the connection by itself.
            for _ in range(60):
                if "controlmaster auto" in subprocess.check_output(["/usr/bin/ssh", "-G", "-F", config, "dev"], text=True, stdin=subprocess.DEVNULL):
                    break
                time.sleep(.05)
            else:
                self.fail("no shared connection")
            self.machine("stop", "dev")

    def test_start_after_guest_panic(self):
        """The process of the crashed VM stays for two seconds. It must not complain in the next start."""
        for _ in range(2):
            self.machine("start", "dev", "--cpus", "2", "--memory", "512")
            self.guest("sudo", "sh", "-c", PANIC, code=255)
            for _ in range(100):
                if b"stopped" in self.machine("list"):
                    break
                time.sleep(.02)
            self.machine("start", "dev")
            time.sleep(2.5)
            config = Path(self.machine("config", "dev").decode().strip())
            self.assertNotIn("SSH does not work", config.with_name("boot.log").read_text())
            self.assertFalse(config.with_name("ssh-failed").exists())
            self.machine("stop", "dev")

    def test_status_waits_once_for_the_silent(self):
        """However many workspaces take a call and then say nothing."""
        root = self.home / "Library/Application Support/boxcrane/machines"
        doors = []
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        for name in ("a1", "a2", "a3", "a4"):
            (root / name).mkdir(parents=True, mode=0o700)
            (root / name / "root.img").touch()
            lock = os.open(root / name, os.O_RDONLY)
            self.addCleanup(os.close, lock)
            fcntl.flock(lock, fcntl.LOCK_EX)  # so it looks as if it runs
            os.chdir(root / name)  # the whole path is too long for a socket
            door = socket.socket(socket.AF_UNIX)
            self.addCleanup(door.close)
            door.bind("forward.sock")
            door.listen(8)
            doors.append(door)
        self.addCleanup(lambda: [(root / name / "root.img").unlink() for name in ("a1", "a2", "a3", "a4")])  # for shutdown()
        began = time.monotonic()
        p = subprocess.run([BOX, "status", "--json"], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual((p.returncode, len(json.loads(p.stdout)["containers"])), (0, 4), p.stderr)
        self.assertLess(time.monotonic() - began, 3)

    def test_guest_cannot_use_forwarder(self):
        """The forwarder in Linux runs as root and serves only the Mac. With Boxcrane's kernel no
        program of the VM can reach it anyway. A kernel with CONFIG_VSOCKETS_LOOPBACK tests the check."""
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        call = """import socket
for what in (b"\\1", b"\\5"):  # asks for a stream to the SSH server, for the command server
    for cid in (1, 2, 3, 0xffffffff):  # loopback, the Mac, this VM, any
        for port in (1024, 1025, 1026):
            s = socket.socket(socket.AF_VSOCK)
            s.settimeout(3)
            try:
                s.connect((cid, port))
                s.sendall(what)
                print(cid, port, s.recv(99) or "hung up")
            except OSError as e:
                print(cid, port, e.strerror)
s = socket.socket(socket.AF_UNIX)
try: s.connect("/run/boxcrane/commands"); print("in")
except OSError as e: print(e.strerror)"""
        for user in ("agent", "nobody", "root"):
            lines = self.guest("sudo", "-u", user, "python3", "-c", call).decode().splitlines()
            self.assertEqual(lines.pop(), "in" if user == "root" else "Permission denied")
            self.assertEqual(len(lines), 24, lines)
            for line in lines:
                self.assertRegex(line, "hung up|refused|reset|Broken pipe|No such device|unreachable", lines)
        self.assertEqual(self.guest("echo", "hi"), b"hi\n")

    def test_no_empty_workspace_in_place_of_a_lost_one(self):
        """Neither for a disk that is gone, nor for a copy that was never finished."""
        m, root = self.machine, self.home / "Library/Application Support/boxcrane/machines"
        def says(text, *args):
            p = subprocess.run([BOX, "machine", *args], capture_output=True, text=True, env=self.env, timeout=60)
            self.assertEqual(p.returncode, 125, p.stderr)
            self.assertIn(text, p.stderr)
        (root / "dev").mkdir(parents=True, mode=0o700)
        (root / "dev/settings.json").write_text('{"cpus":1,"memory":512,"docker":false}')
        (root / "dev/start-1.log").touch()
        says("the disk of dev is missing", "start", "dev")
        self.assertEqual(sorted(f.name for f in (root / "dev").iterdir()), ["settings.json", "start-1.log"])
        m("rm", "dev", "--yes")
        self.assertEqual(list((root / "dev").iterdir()), [])
        says("no saved disk for dev", "rm", "dev", "--yes")
        # Some bytes are enough to copy. An empty folder is no obstacle, one with files is.
        (root / "dev/root.img").write_bytes(b"disk")
        for name in ("empty", "full"):
            (root / name).mkdir()
        (root / "full/stopped").touch()
        (root / ".copy-new").mkdir()
        (root / ".copy-new/root.img").write_bytes(b"left by a dead Mac")
        self.assertEqual([line.split()[0] for line in m("list").decode().splitlines()], ["dev"])
        for name in ("new", "empty"):
            m("fork", "dev", name)
            self.assertEqual((root / name / "root.img").read_bytes(), b"disk")
        says("If it holds files but no disk, remove full first", "fork", "dev", "full")
        self.assertEqual(sorted(f.name for f in root.iterdir()), ["dev", "empty", "full", "new"])

    def test_stop_says_why_the_drive_did_not_take_it(self):
        good = dict(self.env)
        self.env = good | bad_drive(self.home, errno.EIO, "full")
        self.machine("start", "dev", "--cpus", "1", "--memory", "512")
        self.env = good
        p = subprocess.run([BOX, "machine", "stop", "dev"], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(p.returncode, 125)
        self.assertRegex(p.stderr, r"unclean shutdown\. macOS could not write .*/dev/root\.img to its drive: Input/output error\. See ")

    def test_fork_takes_over_the_address(self):
        """macOS has 253 addresses for VMs and lends one for an hour to each MAC. That comes from the inode of the folder."""
        root = self.home / "Library/Application Support/boxcrane/machines"
        (root / "dev").mkdir(parents=True)
        (root / "dev/root.img").write_bytes(b"disk")
        self.machine("fork", "dev", "other")
        folders = set()
        for _ in range(3):
            self.machine("fork", "dev", "copy")
            self.assertEqual((root / "copy/root.img").read_bytes(), b"disk")
            folders.add((root / "copy").stat().st_ino)
            self.machine("rm", "copy", "--yes")
            self.assertEqual([line.split()[0] for line in self.machine("list").decode().splitlines()], ["dev", "other"])
        self.assertEqual(len(folders), 1)
        self.machine("fork", "dev", "copy")
        shutil.copytree(root / "copy", root / "by-hand")
        self.assertEqual(len({f.stat().st_ino for f in root.iterdir()}), 4)
        self.assertEqual({(root / name).stat().st_ino for name in ("dev", "other", "by-hand")} & folders, set())

    def test_unfinished_copies_go(self):
        """Those that nobody has locked, but only after a minute: their owner may be about to."""
        root = self.home / "Library/Application Support/boxcrane/machines"
        for name in ("dev", ".copy-old", ".copy-busy", ".copy-new"):
            (root / name).mkdir(parents=True)
            (root / name / "root.img").write_bytes(b"disk")
        for name in (".copy-old", ".copy-busy"):
            os.utime(root / name, (time.time() - 61, time.time() - 61))
        busy = os.open(root / ".copy-busy", os.O_RDONLY)
        self.addCleanup(os.close, busy)
        fcntl.flock(busy, fcntl.LOCK_EX)
        self.machine("fork", "dev", "one")
        self.assertEqual(sorted(f.name for f in root.iterdir()), [".copy-busy", ".copy-new", "dev", "one"])
        # A first start has made its folder and locked it, but there is nothing in it yet.
        (root / "three").mkdir()
        begun = os.open(root / "three", os.O_RDONLY)
        self.addCleanup(os.close, begun)
        fcntl.flock(begun, fcntl.LOCK_EX)
        self.machine("fork", "dev", "three", code=125)
        self.assertEqual(list((root / "three").iterdir()), [])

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
        # Apple's framework restarts a guest that panicked and tells nobody. Everyone must notice.
        m = self.machine
        m("start", "dev", "--cpus", "1", "--memory", "512")
        self.guest("sh", "-c", "echo saved > work; sync")
        # With an open input it is another program on the Mac that waits.
        waiting, typing = (subprocess.Popen([BOX, "machine", "exec", "dev", "--", "sleep", "60"], env=self.env,
                                            stdin=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                           for stdin in (subprocess.DEVNULL, subprocess.PIPE))
        for p in (waiting, typing):
            self.addCleanup(p.kill)
            self.addCleanup(p.stderr.close)
        self.addCleanup(typing.stdin.close)
        # Output on the console, even our own announcement, is not a crash.
        self.guest("sudo", "sh", "-c", "echo 'boxcrane: boot' >/dev/console; head -c 300000 /dev/zero | tr '\\0' R >/dev/console")
        time.sleep(.3)
        self.assertIsNone(waiting.poll())
        t0 = time.monotonic()
        self.guest("sudo", "sh", "-c", PANIC, code=255)
        for p in (waiting, typing):
            self.assertEqual(p.wait(timeout=5), 255)
            self.assertIn(b"dev has stopped. Linux crashed: Out of memory", p.stderr.read())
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

    def test_host_told_to_end(self):
        """macOS ends the process of a workspace with SIGTERM when the user logs out. Clients hear of it, the next start does not have to wait, and what was flushed is there."""
        m = self.machine
        for young in (True, False):  # a VM that has just started may first have to wait for macOS, see leave()
            with self.subTest(young=young):
                m("start", "dev", "--cpus", "1", "--memory", "512")
                self.guest("sh", "-c", "echo saved >>work; sync")
                # Not by its name: another test beside this one may have a dev too.
                log = Path(m("config", "dev").decode().strip()).with_name("boot.log")
                (host,) = (int(pid) for pid in subprocess.check_output(["/usr/sbin/lsof", "-t", "-c", "boxcrane-vm", "-a", "--", str(log)]).split())
                waiting = self.exec_until_up("sleep 60")
                if not young:
                    time.sleep(6)
                os.kill(host, signal.SIGTERM)
                self.assertEqual(waiting.wait(timeout=5), 255)
                t0 = time.monotonic()
                m("start", "dev")
                self.assertLess(time.monotonic() - t0, 5)
                self.assertEqual(self.guest("tail", "-n", "1", "work"), b"saved\n")
                m("stop", "dev")
                for _ in range(100):  # our own may still be giving its network interface back
                    try:
                        os.kill(host, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(.05)
                else:
                    self.fail("the process of the first VM is still there")

    def test_failed_start_reports_first(self):
        # One of Apple's VMs stays for two seconds after a failed start, or macOS would never
        # remove its network interface. Nobody has to wait for that. Ours gives it back itself.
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
            if not APPLE:
                self.assertFalse(in_use(), "the VM still runs")
                continue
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
        # The host stays for a moment. Another VM that is just ending goes away.
        time.sleep(3)
        after = orphans()
        time.sleep(1)
        self.assertEqual(after & orphans() - before, set())

    def memory_of(self, name):
        """A function that says how many MB macOS would have to compress or swap to get them back from this VM."""
        disk = Path(self.machine("config", name).decode().strip()).with_name("root.img")
        pids = subprocess.check_output(["/usr/sbin/lsof", "-t", "--", str(disk)], text=True).split()

        def held():
            if not APPLE:
                # vmmap does not count the memory that only Linux has touched, but this does.
                out = subprocess.run(["/usr/bin/footprint", *(x for pid in pids for x in ("-p", pid))], capture_output=True, text=True).stdout
                return sum(float(n) * {"KB": 1 / 1024, "MB": 1, "GB": 1024}[unit] for n, unit in re.findall(r"phys_footprint: ([\d.]+) (KB|MB|GB)", out))
            most = 0
            for pid in pids:
                out = subprocess.run(["vmmap", "-summary", pid], capture_output=True, text=True).stdout
                for line in out.splitlines():
                    if line.startswith("TOTAL  "):
                        dirty, swapped = (float(x[:-1]) * {"K": 1 / 1024, "M": 1, "G": 1024}[x[-1]] for x in line.split()[3:5])
                        most = max(most, dirty + swapped)
                        break
            return most

        return held

    def test_memory_returns(self):
        m = self.machine

        def guest(*args, **kw):
            return self.guest(*args, name="returns", **kw)

        m("start", "returns", "--cpus", "2", "--memory", "2048")
        held = self.memory_of("returns")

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
        trim = trim_functions(.016)
        # The disk work is not part of the 3 s: sync alone can take over a second on a busy Mac.
        guest("sudo", "sh", "-c", "head -c 900M /dev/zero > /var/tmp/big; sync; cat /var/tmp/big > /dev/null")
        guest("sudo", "timeout", "3", "bash", "-c", trim + "trim_cache", code=124)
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
            subprocess.run(["/usr/bin/ssh", "-F", config, "-O", "exit", "dev"], env=self.env, capture_output=True)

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

    def test_full_mac_disk(self):
        """There is no older disk to go back to. So Linux stops writing before it damages a file,
        and whoever stops or copies the workspace hears that data is missing, and why."""
        def bx(*args):
            p = subprocess.run([BOX, "machine", *args], capture_output=True, text=True, env=self.env, timeout=60)
            return p.returncode, p.stderr

        with full_disk("4g", "APFS", "/tmp") as disk:
            image = Path(disk, "Library/Application Support/boxcrane/machines/dev/root.img")
            image.parent.mkdir(parents=True)
            copy_disk(BOX.with_name("ubuntu.img"), image)
            fill_up(disk, 1500 << 20)
            home = self.env["HOME"]
            try:
                self.env["HOME"] = disk
                code, said = bx("start", "dev", "--cpus", "2", "--memory", "1024")
                self.assertEqual(code, 0, said)
                self.assertRegex(said, r"boxcrane: This Mac has only 15\d\d MB of free disk space")
                self.guest("sh", "-c", "seq 1 300000 >old; sha256sum old >sum; sync")
                # Until the stop all goes over SSH. After the next start nothing does.
                image.with_name("forward.sock").rename(image.with_name("away"))
                fill_up(disk, 100 << 20)
                # The image holds some hundred MB that Linux does not use. Those can be filled.
                self.guest("sh", "-c", "head -c 1200M /dev/urandom >big; sync")
                code, said = bx("exec", "dev", "--", "sh", "-c", "echo new >old")
                self.assertNotEqual(code, 0)
                self.assertIn("Read-only file system", said)
                lost = "Linux could not write everything to its disk"
                code, said = bx("fork", "dev", "copy")
                self.assertEqual(code, 125)
                self.assertIn(lost + ", so a copy would lack what was written last", said)
                code, said = bx("stop", "dev")
                self.assertEqual(code, 125)
                self.assertRegex(said, r"dev has stopped, but data is lost\. " + lost + r", because this Mac's disk is full: only \d+ MB are free")
                self.assertRegex(said, r"What was written in the last [34] minutes before it ended may be missing, older files are complete")
                self.assertIn("dev is stopped. " + lost, bx("exec", "dev", "--", "true")[1])
                os.unlink(disk + "/ballast")
                self.assertEqual(bx("start", "dev")[0], 0)
                self.assertEqual(self.guest("sh", "-c", "sha256sum -c sum && echo new >new"), b"old: OK\n")
                with self.subTest("a healthy disk, but the home belongs to root"):
                    self.guest("sudo", "chown", "root:root", "/home/agent")
                    self.assertEqual(bx("fork", "dev", "healthy"), (0, ""))
                    self.guest("sudo", "chown", "agent:agent", "/home/agent")
                self.assertEqual(bx("stop", "dev"), (0, ""))
                # A start ends early, as with Ctrl-C, but its VM already runs. The log of the run before says SAVED.
                self.assertTrue(image.with_name("boot.log").read_text().endswith("\nSAVED\n"))
                p = subprocess.Popen([BOX, "machine", "start", "dev"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env, start_new_session=True)
                end = time.monotonic() + 20
                while not (logs := [f for f in image.parent.glob("start-*.log") if "PORT " in f.read_text()]):
                    self.assertLess(time.monotonic(), end)
                os.killpg(p.pid, signal.SIGKILL)  # a test in the background may ignore SIGINT
                log = logs[0]
                self.assertEqual(p.wait(timeout=10), -signal.SIGKILL)
                while time.monotonic() < end and "\nready\n" not in log.read_text():
                    time.sleep(.01)
                # Only names, and there is space again. What is in the journal already has its space.
                fill_up(disk, 0)
                self.guest("sh", "-c", """for i in $(seq 100); do
                    mkdir d$i; (cd d$i; seq 5000 | xargs touch); sync
                    ! sudo dmesg | grep -q "Aborting journal" || exit 0
                done; exit 1""")
                os.unlink(disk + "/ballast")
                code, said = bx("fork", "dev", "copy")
                self.assertEqual(code, 125)
                self.assertIn(lost + ", so a copy would lack what was written last", said)
                code, said = bx("stop", "dev")
                self.assertEqual(code, 125)
                self.assertIn("dev has stopped, but data is lost. " + lost, said)
                self.assertIn(f"See {log}", said)
            finally:
                # Otherwise the clean-up would make this folder again, after its disk is gone.
                try:
                    self.shutdown()
                finally:
                    self.env["HOME"] = home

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

    def until_ready(self, name, times=1):
        self.guest("sh", "-c", f"until [ $(docker logs {name} | grep -c ready) = {times} ]; do sleep .05; done")

    def begin_to_stop(self):
        """A workspace with a container that never hears its stop signal, and three that take a second for it. Answers
        what tells how they are, and what stops the workspace and says how long that took."""
        m = self.machine
        m("start", "dev", "--memory", "1536", "--docker")
        self.guest("sh", "-ec", IMPORT + """
            run() { name=$1; shift; docker run -d --network none -v /usr:/usr:ro --name $name "$@"; }
            run plain --restart always guest /usr/local/bin/node -e 'setInterval(() => {}, 1000)'
            run once guest /usr/local/bin/node -e '
                process.once("SIGTERM", () => setTimeout(() => process.exit(3), 1000)); setInterval(() => {}, 1000); console.log("ready")'
            run init --init guest sh -c 'trap "sleep 1; exit 4" TERM; echo ready; while :; do sleep .1; done'
            run saves --restart unless-stopped -v "$HOME:/data" guest sh -c '
                trap "sleep 1; echo saved >> /data/log; exit 0" TERM; echo ready; while :; do sleep .1; done'
        """)
        # Before that they cannot hear the signal either.
        for name in ("once", "init", "saves"):
            self.until_ready(name)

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

        return containers, stop

    @unittest.skipIf(MOBY, "about our own engine")
    def test_docker_stop(self):
        """Whoever hears the stop signal has the time to act on it, and nobody waits for a container that cannot hear it."""
        m = self.machine
        containers, stop = self.begin_to_stop()
        # Docker gives the deaf one ten seconds, at least while it is young.
        self.assertLess(stop(), 6)
        m("start", "dev")
        self.assertEqual(containers(), ["true 0", "false 3", "false 4", "true 0"])
        self.assertEqual(self.guest("cat", "log"), b"saved\n")
        took = json.loads(self.guest("python3", "-c", """
import subprocess, time
began = time.monotonic()
subprocess.run(["docker", "stop", "plain"], check=True, stdout=subprocess.DEVNULL)
print(time.monotonic() - began)"""))
        self.assertLess(took, 2)
        self.assertEqual(containers()[0], "false 137")
        self.guest("docker", "start", "plain")
        self.until_ready("saves", 2)
        # Also if the engine has just been killed. Another one takes over, and the containers do not notice.
        self.guest("sudo", "pkill", "-KILL", "-x", "boxcrane-docker")
        self.assertLess(stop(), 6)
        m("start", "dev")
        self.assertEqual(containers()[::3], ["true 0", "true 0"])
        self.assertEqual(self.guest("cat", "log"), b"saved\nsaved\n")

    def test_moby_stop(self):
        self.env["BOXCRANE_DOCKER"] = "moby"
        m = self.machine
        containers, stop = self.begin_to_stop()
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

    @unittest.skipIf(MOBY, "about our own engine")
    def test_docker_gives_memory_back(self):
        """What a container has used belongs to the Mac again soon after its end, while others run on."""
        self.machine("start", "dev", "--memory", "2048", "--docker")
        held = self.memory_of("dev")
        self.guest("sh", "-ec", IMPORT + "docker run -d --name idle --network none -v /usr:/usr:ro guest sleep 9999")
        fill = "b = b'x' * (1000 << 20); assert b.count(b'x') == len(b); print('full', flush=True); import time; time.sleep(999)"
        self.guest("docker", "run", "-d", "--name", "big", "--network", "none", "-v", "/usr:/usr:ro", "guest", "python3", "-c", fill)
        self.guest("sh", "-c", "until docker logs big | grep -q full; do sleep .1; done")
        self.assertGreater(held(), 1000)
        self.guest("docker", "rm", "-f", "big")
        for _ in range(60):
            time.sleep(.5)
            if held() < 350:
                break
        else:
            self.fail(f"{held():.0f} MB still held 30 s after the container was removed")
        self.assertEqual(self.guest("docker", "exec", "idle", "echo", "here"), b"here\n")
        # There is no daemon of Docker's that could need any.
        self.guest("pgrep", "-x", "dockerd|containerd", code=1)

    def test_moby_gives_memory_back(self):
        """In our own VM Docker's programs leave the memory of a quiet workspace once, and nothing else does."""
        self.env["BOXCRANE_DOCKER"] = "moby"
        self.machine("start", "dev", "--memory", "2048", "--docker")
        group = "/sys/fs/cgroup/boxcrane-docker"
        lists = "/proc/sys/vm/percpu_pagelist_high_fraction"
        around = "/sys/block/vda/queue/read_ahead_kb"
        usual = int(self.guest("cat", around))
        self.guest("docker", "ps")
        # Only these programs were opened with a small value. Containers get the usual one.
        self.assertEqual(int(self.guest("cat", around)), usual)
        if b"boxcrane.own" not in self.guest("cat", "/proc/cmdline").split():
            # Apple's framework would not give the memory to the Mac.
            self.guest("test", "!", "-e", group)
            self.assertEqual(self.guest("cat", lists), b"0\n")
            return
        self.assertEqual(self.guest("cat", lists), b"128\n")
        self.assertEqual(self.guest("sh", "-c", "cat /proc/$(pgrep -xo dockerd)/cgroup /proc/$(pgrep -xo containerd)/cgroup"), b"0::/boxcrane-docker\n" * 2)

        self.guest("sh", "-c", "cat >cached.py", data=b"""import ctypes, os, sys
c, pages = ctypes.CDLL(None), 0
c.mmap.restype = ctypes.c_void_p
for name in sys.argv[1:]:
    fd = os.open(name, os.O_RDONLY)
    size = os.fstat(fd).st_size
    at = ctypes.c_void_p(c.mmap(None, ctypes.c_size_t(size), 1, 1, fd, ctypes.c_long(0)))
    there = (ctypes.c_ubyte * ((size + 16383) // 16384))()
    assert c.mincore(at, ctypes.c_size_t(size), there) == 0
    pages += sum(n & 1 for n in there)
print(pages >> 6)
""")

        def cached(*files):
            """MB of these files that Linux has in its memory."""
            return int(self.guest("sudo", "sh", "-c", f"python3 cached.py {' '.join(files)}"))

        def look(times, meanwhile="true"):
            # Every 0.3 s and not every 10 s. The workspace's own first trim is 40 s away.
            trim = f"daemons={group}\n{trim_functions(.3)}trim_cache"
            self.guest("sudo", "bash", "-c", f"({meanwhile}) & timeout {times * .3} bash -c \"$1\"; wait", "-", trim)

        # A container uses a file of its image. Linux counts that for containerd, which has
        # unpacked it, and not for the container.
        self.guest("sh", "-ec", """mkdir image; sudo cp /opt/boxcrane/busybox image; head -c 40M /dev/urandom >image/big; head -c 40M /dev/urandom >mine
            tar -C image -c . | docker import - box; docker run -d --name cc box /busybox sh -c '/busybox cat /big >/dev/null; /busybox sleep 900'; sync""")
        big = "/proc/$(docker inspect -f '{{.State.Pid}}' cc)/root/big"
        programs = "/usr/bin/dockerd", "/usr/bin/containerd"
        self.assertEqual(cached(big, "mine"), 80)
        self.assertGreater(cached(*programs), 80)

        # Then somebody reads the programs again, and that is no reason for another trim.
        look(24, f"sleep 3; python3 cached.py {' '.join(programs)} >left; cat {' '.join(programs)} >/dev/null")
        self.assertLess(int(self.guest("cat", "left")), 50)
        self.assertGreater(cached(*programs), 110)
        self.assertEqual(cached(big, "mine"), 80)

        # What Docker misses comes back in small steps, and not with 8 MB around each page.
        self.guest("sudo", "/proc/1/exe", "drop", group, *programs)
        self.guest("docker", "ps")
        self.assertLess(cached(*programs), 60)

    def restart(self):
        self.machine("stop", "dev")  # fails if the disk could not be made read-only
        time.sleep(.5)  # the Mac may hold the disk a moment longer
        self.machine("start", "dev")

    def many_first_clients(self):
        """All at once, straight to the socket and as impatient as Go."""
        self.assertEqual(self.guest("stat", "-c", "%F %U %G %a", "/run/docker.sock"), b"socket root docker 660\n")
        self.assertRegex(self.guest("python3", "-c", """
import socket
clients = [socket.socket(socket.AF_UNIX) for _ in range(200)]
for c in clients:
    c.setblocking(False)
    c.connect("/run/docker.sock")
    c.send(b"GET /_ping HTTP/1.0\\r\\n\\r\\n")
for c in clients:
    c.settimeout(30)
print({c.recv(12) for c in clients})
"""), rb"\A{b'HTTP/1.[01] 200'}\n\Z")

    def stop_while_docker_starts(self):
        self.machine("stop", "dev")
        time.sleep(.5)
        for wait in (0, .05, .1):
            self.machine("start", "dev")
            client = subprocess.Popen([BOX, "machine", "exec", "dev", "--", "docker", "ps"], env=self.env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(wait)
            self.machine("stop", "dev")
            client.wait(timeout=10)
            time.sleep(.5)

    @unittest.skipIf(MOBY, "about our own engine")
    def test_docker_starts_when_used(self):
        """Our own engine is there when the start ends, and so are the containers that start with the workspace."""
        self.machine("start", "dev", "--memory", "1536", "--docker")
        self.many_first_clients()
        self.guest("sh", "-ec", IMPORT + """
            run() { docker run -d --init --network none -v /usr:/usr:ro "$@"; }
            run --name web --restart always guest sleep 1000; run --name not guest sleep 2000
            run --name stopped --restart unless-stopped guest sleep 3000; docker stop stopped""")
        self.restart()
        # Nobody has asked the engine for anything yet.
        self.assertEqual(self.guest("pgrep", "-fx", "-a", "sleep [123]000").split()[1:], [b"sleep", b"1000"])
        self.assertTrue(self.guest("sh", "-c", "cat /proc/$(pgrep -fxo 'sleep 1000')/cgroup").startswith(b"0::/docker/"))
        self.assertEqual(self.guest("docker", "ps", "--format", "{{.Names}}"), b"web\n")
        self.guest("docker", "rm", "-f", "web", "not", "stopped")
        self.stop_while_docker_starts()

    def test_moby_starts_when_used(self):
        self.env["BOXCRANE_DOCKER"] = "moby"
        m, restart = self.machine, self.restart
        running = "pgrep -xc dockerd || true"
        m("start", "dev", "--memory", "1536", "--docker")
        self.assertEqual(self.guest("sh", "-c", running), b"0\n")
        self.many_first_clients()

        # Only containers that restart by themselves bring dockerd up with the VM.
        self.guest("sh", "-ec", IMPORT + """
            docker run -d --init --network none -v /usr:/usr:ro --name web guest sleep 1000""")
        restart()
        self.assertEqual(self.guest("sh", "-c", running), b"0\n")
        self.guest("docker", "update", "--restart", "on-failure", "web")
        self.guest("docker", "start", "web")
        restart()
        self.assertEqual(self.guest("pgrep", "-fxc", "sleep 1000"), b"1\n")
        # Its memory must not count as that of Docker, see trim_docker in ubuntu/start.
        self.assertTrue(self.guest("sh", "-c", "cat /proc/$(pgrep -fxo 'sleep 1000')/cgroup").startswith(b"0::/docker/"))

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

        self.stop_while_docker_starts()

    def test_docker_by_default(self):
        """Nobody has to choose: a new workspace and its forks get our own engine, with all that is stored in there."""
        self.env.pop("BOXCRANE_DOCKER", None)
        m = self.machine
        self.assertNotIn("boxcrane:", self.start("dev", "--memory", "1536", "--docker"))
        self.assertEqual(self.engine(), "native")
        self.guest("test", "!", "-e", "/var/lib/docker")
        # It answers on the Mac, too.
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(self.socket_on_the_mac()))
            s.sendall(b"GET /_ping HTTP/1.0\r\n\r\n")
            self.assertRegex(s.recv(12), rb"HTTP/1.[01] 200")
        self.guest("sh", "-ec", STORE)
        m("fork", "dev", "live")
        m("stop", "dev")
        m("fork", "dev", "copy")
        for name in ("dev", "live", "copy"):
            self.assertNotIn("boxcrane:", self.start(name, "--memory", "1536", "--docker"))
            self.assertEqual((self.engine(name), self.stored(name)), ("native", True))
            m("stop", name)

    def test_moby_data_stays(self):
        """A workspace whose images, containers and volumes belong to Docker's own engine keeps that one, until its user moves them."""
        self.env.pop("BOXCRANE_DOCKER", None)
        m = self.machine
        p = subprocess.run([BOX, "machine", "start", "dev", "--docker"], env={**self.env, "BOXCRANE_DOCKER": "podman"}, capture_output=True, timeout=60)
        self.assertEqual((p.returncode, p.stderr), (125, b"engine: BOXCRANE_DOCKER is \"podman\". Use native for Boxcrane's own engine, or moby for Docker's\n"))

        def begin(name, engine=None):
            """Starts it and answers who runs its containers, and whether its user was told that Docker's engine stays."""
            said = self.start(name, "--memory", "1536", "--docker", engine=engine)
            if said:
                self.assertRegex(said, rf"\Aboxcrane: {name} stays on Docker's own engine \(Moby\).*docker save.*\n\Z")
            found = self.engine(name)
            self.assertEqual(self.socket_on_the_mac(name).exists(), found == "native")
            return found, bool(said)

        def again(name, engine=None):
            m("stop", name)
            return begin(name, engine)

        self.assertEqual(begin("dev", "moby"), ("moby", False))
        # dockerd has made its folders by now, but nobody has stored anything.
        self.guest("sudo", "test", "-e", "/var/lib/docker/volumes/metadata.db")
        self.assertEqual(again("dev"), ("native", False))
        self.assertEqual(again("dev", "moby"), ("moby", False))
        self.guest("sh", "-ec", STORE)
        self.assertEqual(again("dev"), ("moby", True))
        self.assertTrue(self.stored())
        m("fork", "dev", "copy")
        m("stop", "dev")
        self.assertEqual(begin("copy"), ("moby", True))
        self.assertTrue(self.stored("copy"))

        # What the message says: whoever asks for our engine gets it, and moves the images. Nothing goes away by itself.
        self.guest("docker", "save", "-o", "guest.tar", "guest", name="copy")
        self.assertEqual(again("copy", "native"), ("native", False))
        self.assertEqual(self.guest("sh", "-ec", "docker images -q; docker ps -aq; docker volume ls -q", name="copy"), b"")
        self.guest("docker", "load", "-i", "guest.tar", name="copy")
        self.assertEqual(again("copy"), ("moby", True))
        self.assertTrue(self.stored("copy"))
        m("stop", "copy")
        self.start("copy", engine="native")
        self.guest("sudo", "rm", "-rf", "/var/lib/docker", name="copy")
        self.assertEqual(again("copy"), ("native", False))
        self.assertEqual(self.guest("docker", "run", "--rm", "--network", "none", "-v", "/usr:/usr:ro", "guest", "echo", "moved", name="copy"), b"moved\n")

        # Docker kept images in another way before version 29, and still does where it began like that.
        self.guest("sudo", "sh", "-c", """echo '{"storage-driver": "overlay2"}' >/etc/docker/daemon.json""", name="copy")
        self.assertEqual(again("copy", "moby"), ("moby", False))
        self.guest("sh", "-ec", "tar -C image -c . | docker import - guest; docker info -f '{{.Driver}}' | grep -qx overlay2", name="copy")
        self.assertEqual(again("copy"), ("moby", True))

        # And with userns-remap all of it is one folder further down.
        m("stop", "copy")
        self.start("copy", engine="native")
        self.guest("sudo", "sh", "-c", """rm -rf /var/lib/docker; echo '{"userns-remap": "default"}' >/etc/docker/daemon.json""", name="copy")
        self.assertEqual(again("copy", "moby"), ("moby", False))
        self.assertEqual(again("copy"), ("native", False))
        self.assertEqual(again("copy", "moby"), ("moby", False))
        self.guest("docker", "volume", "create", "db", name="copy")
        self.guest("sudo", "sh", "-ec", "ls -d /var/lib/docker/*.*/volumes/db; test ! -e /var/lib/docker/volumes/db", name="copy")
        self.assertEqual(again("copy"), ("moby", True))
        self.assertEqual(self.guest("docker", "volume", "ls", "-q", name="copy"), b"db\n")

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

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs Docker Hub")
    def test_compose_project(self):
        """`boxcrane up` copies a project into a workspace of its own and opens its ports on the Mac."""
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        shop = self.home / "my shop"
        (shop / "site").mkdir(parents=True)
        (shop / "site/index.html").write_text("one")
        (shop / "Dockerfile").write_text("FROM busybox:1.37\nCOPY app.txt /\n")
        (shop / "app.txt").write_text("built")
        (shop / "compose.yaml").write_text(f"""name: shop
services:
  web:
    build: .
    command: httpd -f -p 80 -h /site
    init: true
    environment: [GIVEN]
    ports: ["{port}:80"]
    volumes: ["./site:/site", "data:/data"]
    depends_on: {{job: {{condition: service_completed_successfully}}}}
  job: {{image: "busybox:1.37", command: "true"}}
volumes: {{data: {{}}}}
""")

        def box(*args, code=0):
            p = subprocess.run([BOX, *args], cwd=shop, env={**self.env, "GIVEN": "a b", "KEPT_BACK": "x"}, capture_output=True, timeout=180)
            self.assertEqual(p.returncode, code, p.stdout[-2000:] + p.stderr)
            return p.stdout.decode()

        def up():
            return {s["service"]: s["result"] for s in json.loads(box("up", "--json"))["services"]}

        def page():
            for _ in range(50):
                with contextlib.suppress(OSError), urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as res:
                    return res.read().decode()
                time.sleep(.1)

        def web(script):
            return self.guest("docker", "exec", "shop-web-1", "sh", "-c", script, name="compose-shop").decode()

        self.assertEqual(up(), {"job": "finished", "web": "started"})
        self.assertEqual(page(), "one")
        self.assertEqual(web("cat /app.txt; echo $GIVEN$KEPT_BACK; grep -c host.docker.internal /etc/hosts"), "builta b\n1\n")
        # The Mac's changes arrive in the container that runs, and its own files stay.
        web("echo mine >/site/own; echo saved >/data/file")
        (shop / "site/index.html").write_text("two!")
        self.assertEqual(up(), {"job": "finished", "web": "already running"})
        self.assertEqual((page(), web("cat /site/own")), ("two!", "mine\n"))
        self.assertIn("shop-web-1", box("ps"))
        box("wait", "shop-web-1", "--port", "80", "--timeout", "5s")

        box("down")
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        self.assertIn(b"compose-shop  stopped", self.machine("list"))
        self.assertEqual(up()["web"], "started")
        self.assertEqual(web("cat /data/file"), "saved\n")
        box("down", "--volumes")
        self.assertEqual(up()["web"], "started")
        self.assertEqual(web("ls /data"), "")
        box("down")

    def sandbox(self, *args, code=0, data=None):
        p = subprocess.run([BOX, "sandbox", *args], input=data, env=self.env, capture_output=True, timeout=180)
        self.assertEqual(p.returncode, code, p.stdout[-2000:] + p.stderr)
        return (p.stdout or p.stderr).decode()

    def test_sandbox(self):
        """A sandbox has the files, variables and memory it was given, and ends by itself."""
        work = self.home / "work"
        (work / "sub dir").mkdir(parents=True)
        (work / "sub dir/file").write_text("one")
        box = self.sandbox
        given = ("--mount", str(work), "--mount", f"{work}/sub dir:/ro:ro", "--env", "WORD=it's here", "--memory", "1.5G")
        self.assertEqual(box("run", *given, "--", "sh", "-c", 'pwd; id -u; echo $WORD; cat "sub dir/file"; echo >new'), "/workspace\n0\nit's here\none")
        self.assertFalse((work / "new").exists())
        self.assertIn("Read-only", box("run", *given, "--", "sh", "-c", "echo >/ro/file 2>&1 || true; touch /ro/x", code=1))
        box("run", "--memory", "64M", "--", "true", code=2)
        self.assertIn('"not a sandbox"', box("run", "--json", "--", "echo", "not a sandbox").replace("\\n", ""))

        name = box("create", *given, "--ttl", "1h").strip()
        box("write", name, "/workspace/made/it", data=b"text")
        self.assertEqual(box("read", name, "/workspace/made/it"), "text")
        self.assertEqual(box("exec", name, "--env", "MORE=1", "--", "echo $WORD $MORE; pwd"), "it's here 1\n/workspace\n")
        self.assertEqual(box("exec", name, "--workdir", "/etc", "--", "pwd"), "/etc\n")
        # Whatever a command that ran out of time has started ends with it.
        box("exec", name, "--timeout", "1s", "--", "setsid sleep 777 & sleep 778", code=124)
        self.assertEqual(box("exec", name, "--", "pgrep -x -a sleep || true").count("77"), 0)

        self.assertEqual(box("snapshot", name, "saved").strip(), "saved")
        box("snapshot", name, "saved", code=2)
        self.assertEqual(box("run", "--image", "saved", "--", "cat", "/workspace/made/it"), "text")
        box("rm", "saved", code=1)
        box("rm", name)
        self.assertEqual(self.machine("list").split()[:2], [b"saved", b"stopped"])

        short = box("create", "--ttl", "4s").strip()
        for _ in range(100):
            if f"{short}  stopped".encode() in self.machine("list"):
                break
            time.sleep(.1)
        else:
            self.fail("the sandbox runs on after its time")
        # boxcrane gives it ten more seconds before it deletes the disk.
        time.sleep(11)
        box("list")
        self.assertNotIn(short.encode(), self.machine("list"))

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs Docker Hub")
    def test_sandbox_image(self):
        """With --image, commands run in that image and nowhere else."""
        (self.home / "work").mkdir()
        (self.home / "work/file").write_text("one")
        box = self.sandbox
        name = box("create", "--image", "busybox:1.37", "--mount", f"{self.home}/work", "--env", "WORD=a b").strip()
        self.assertEqual(box("exec", name, "--", 'echo $WORD; pwd; cat file; test -e /etc/os-release || echo busybox'), "a b\n/workspace\nonebusybox\n")
        self.assertIn("busybox:1.37", box("list"))
        box("write", name, "/made/it", data=b"text")
        box("exec", name, "--timeout", "1s", "--", "setsid sleep 777 & sleep 778", code=124)
        self.assertNotIn("sleep 77", box("exec", name, "--", "ps"))
        # A server in there is where `bx forward` looks for it.
        box("exec", name, "--", "httpd -p 8000 -h /workspace")
        self.assertEqual(self.guest("wget", "-qO-", "http://127.0.0.1:8000/file", name=name), b"one")
        box("snapshot", name, "saved")
        # A snapshot holds the whole disk, as that of a plain sandbox does.
        self.assertEqual(box("run", "--image", "saved", "--env", "WORD=c", "--", "sh", "-c", "cat /made/it; echo $WORD; ls /workspace"), "textc\nfile\n")
        why = box("run", "--image", "nope/does-not-exist:1", "--", "true", code=1)
        self.assertIn("does not exist" if MOBY else "the registry says 401 for nope/does-not-exist:1: authentication required", why)
        self.assertNotIn(b"sbx-", self.machine("list").replace(name.encode(), b""))
        box("rm", name)


if __name__ == "__main__":
    smoke.main()
