"""Tests of VMs with a GPU (--gpu), in real Linux on a real Mac. Needs engine/gpu/build.sh.

  python3 engine/gpu_test.py [TEST...]
  TEST_NET=1   also what needs a network: vulkaninfo from Alpine's and Ubuntu's packages
  ROUNDS=N     how often the GPU computes and the guest checks, 40000 without it
"""
import contextlib
import ctypes
import fcntl
import hashlib
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import smoke
import machine_test  # not its class, or that would run here too

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
PACK = OUT / "gpu"
BOX = smoke.BOX
HEADERS = "7dc0dbcf1d49dd3d7da3761c251c6097dfbaac475321a4a8a99269d3d5abecdc"
CACHES = Path(os.confstr(65538) if sys.version_info >= (3, 13) else subprocess.check_output(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], text=True).strip())


def headers():
    """The folder with Vulkan's headers, for the test programs."""
    folder, archive = OUT / "cache/vulkan-headers-1.4.357", OUT / "cache/vulkan-headers-1.4.357.tar.gz"
    if not folder.is_dir():
        subprocess.run(["/usr/bin/curl", "-fsSL", "-o", archive, "https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/tags/v1.4.357.tar.gz"], check=True)
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == HEADERS, "another archive than expected"
        new = Path(tempfile.mkdtemp(dir=OUT / "cache"))
        subprocess.run(["/usr/bin/tar", "xzf", archive, "-C", new, "--strip-components", "1"], check=True)
        new.rename(folder)
    return folder / "include"


def for_alpine(folder):
    """guest_test.c for musl. It loads the driver itself, so it cannot be static. The linker wants to see
    a libc.so, and makes one from the libc.a of build.sh."""
    lib, clang = HERE / "musl/usr/lib/aarch64-linux-musl", subprocess.check_output(["/usr/bin/clang", "-print-resource-dir"], text=True).strip()
    linker = next(p for p in ("/opt/homebrew/bin/ld.lld", "/usr/local/bin/ld.lld") if os.path.exists(p))
    subprocess.run(["/usr/bin/clang", "--target=aarch64-linux-musl", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-mno-outline-atomics", "-nostdinc", "-isystem", clang + "/include",
                    "-isystem", HERE / "musl/usr/include", "-I", headers(), "-c", "-o", folder / "t.o", HERE / "gpu/guest_test.c"], check=True)
    subprocess.run([linker, "-shared", "-soname", "libc.musl-aarch64.so.1", "-o", folder / "libc.so", "--whole-archive", lib / "libc.a", "--no-whole-archive", lib / "libgcc.a"], check=True)
    subprocess.run([linker, "-pie", "-s", "-dynamic-linker", "/lib/ld-musl-aarch64.so.1", "-o", folder / "t", lib / "Scrt1.o", lib / "crti.o", folder / "t.o", folder / "libc.so", lib / "libgcc.a", lib / "crtn.o"], check=True)
    return (folder / "t").read_bytes()


def workers(pid):
    """The processes that work for the GPU of a VM, oldest first."""
    rows = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True).stdout.splitlines()
    return sorted(int(row.split()[0]) for row in rows if int(row.split()[1]) == pid and row.endswith("boxcrane-gpu"))


def footprint(pid):
    """In MiB, as Activity Monitor has it."""
    info = (ctypes.c_uint64 * 37)()
    return info[9] >> 20 if ctypes.CDLL(None).proc_pid_rusage(pid, 4, info) == 0 else 0


def left_behind():
    """The folders of workers whose VM has ended: boxcrane-gpu-PID-NUMBER. Other tests can run beside this one."""
    alive = set(subprocess.run(["/bin/ps", "-axo", "pid="], capture_output=True, text=True).stdout.split())
    return {p.name for p in CACHES.glob("boxcrane-gpu-*") if p.name.split("-")[2] not in alive}


class Session:
    """A throwaway Alpine VM with a GPU, the test program in /tmp/t, and a shell line that uses it. With `keep`
    the line can wait for go_on() by reading its input to the end."""

    def __init__(self, test, line, *options, keep=False):
        self.test, self.said, self.lines = test, "", threading.Condition()
        self.proc = test.start("--gpu", "-i", *options, "--", "sh", "-c", f"head -c {len(test.program_bytes)} > /tmp/t; chmod +x /tmp/t; " + line,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.errors = b""
        self.readers = [threading.Thread(target=read, daemon=True) for read in (self.read, self.read_errors)]
        for reader in self.readers:
            reader.start()
        self.proc.stdin.write(test.program_bytes)
        self.proc.stdin.flush()
        if not keep:
            self.go_on()

    def go_on(self):
        self.proc.stdin.close()

    def read(self):
        with contextlib.suppress(ValueError, OSError):
            for line in self.proc.stdout:
                with self.lines:
                    self.said += line.decode(errors="replace")
                    self.lines.notify_all()
        with self.lines:
            self.lines.notify_all()

    def read_errors(self):
        with contextlib.suppress(ValueError, OSError):
            for line in self.proc.stderr:
                self.errors += line

    def until(self, pattern, limit=20):
        """Waits until the output has it, and answers the match."""
        end = time.monotonic() + limit
        with self.lines:
            while not (found := re.search(pattern, self.said, re.M)):
                if not self.lines.wait(end - time.monotonic()) or time.monotonic() > end:
                    self.test.fail(f"no {pattern!r} in {limit} s\n{self.said[-3000:]}\n{self.errors.decode()}")
        return found

    def end(self, limit=60):
        code = self.proc.wait(timeout=limit)
        for reader in self.readers:
            reader.join(timeout=10)
            self.test.assertFalse(reader.is_alive(), "somebody still has the output of the VM")
        return code


@unittest.skipUnless(smoke.MACOS >= 27 and not smoke.APPLE, "only Boxcrane's own VM has a GPU")
@unittest.skipUnless((PACK / "ramdisk-gpu").exists(), "run engine/gpu/build.sh")
class Gpu(smoke.Case):
    setUpHome, vm, start = smoke.Linux.setUp, smoke.Linux.vm, smoke.Linux.start

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            cls.program_bytes = for_alpine(Path(folder))

    def setUp(self):
        self.setUpHome()
        self.before = left_behind()
        self.addCleanup(self.nothing_is_left)

    def nothing_is_left(self):
        """Neither of a worker that was ended nor of one whose VM has ended."""
        end = time.monotonic() + 5
        while (left := left_behind() - self.before) and time.monotonic() < end:
            time.sleep(.05)
        self.assertEqual(left, set(), "a worker has left its folder behind")

    def test_info(self):
        s = Session(self, "/tmp/t info; ls -l /dev/dri/renderD128 | cut -c1; uname -r; env | grep ^VK_ | sort; echo x 2>/dev/null > /dev/boxcrane-gpu/glibc.so || echo protected")
        self.assertEqual(s.end(), 0, s.errors)
        self.assertRegex(s.said, r"deviceName = Virtio-GPU Venus \(Apple M\d.*\)\ndriverName = venus\n")
        # MoltenVK computes wrong results with these, and programs only know that of MoltenVK, not of Venus.
        self.assertIn("bufferDeviceAddress = 0\n", s.said)
        paths = "/dev/boxcrane-gpu/glibc.json:/dev/boxcrane-gpu/musl.json"
        self.assertTrue(s.said.endswith(f"c\n6.18.71\nVK_DRIVER_FILES={paths}\nVK_ICD_FILENAMES={paths}\nprotected\n"), s.said)
        # The program sees the limit, not what the Mac has: 5/9 of its memory, and at most 256 GiB.
        memory = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"])) >> 20
        self.assertEqual(int(re.search(r"heap = (\d+) MiB", s.said)[1]), min(memory * 5 // 9, 256 << 10))
        self.assertEqual(s.errors, b"")

    def test_results(self):
        """Four programs at once, each with a worker of its own. Then large buffers."""
        each = int(os.environ.get("ROUNDS", 40000)) // 4
        s = Session(self, f"for i in 1 2 3 4; do /tmp/t rounds {each} & done; wait; /tmp/t rounds 300 1048576", "--cpus", "6")
        self.assertEqual(s.end(280), 0, s.errors)
        self.assertEqual(re.findall(r"^(\d+) rounds of (\d+) values, (\d+) wrong", s.said, re.M), [(str(each), "1024", "0")] * 4 + [("300", "1048576", "0")], s.said)
        print("\n" + s.said, end="", file=sys.stderr)

    def test_without_a_gpu_nothing_is_there(self):
        p = self.start("-i", "--", "sh", "-c", "ls -d /dev/dri /dev/boxcrane-gpu; env | grep VK_; zcat /proc/config.gz 2>/dev/null | grep DRM=; echo ready; cat", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        self.assertEqual(subprocess.run(["/usr/bin/pgrep", "-P", str(p.pid)], capture_output=True).stdout, b"")
        loaded = subprocess.run(["/usr/bin/vmmap", str(p.pid)], capture_output=True, text=True).stdout
        # Apple's frameworks bring a lot, and Metal is among it. All else is what always was there.
        code = set(re.findall(r"^__TEXT .* (/\S+)$", loaded, re.M))
        self.assertGreater(len(code), 50)
        self.assertEqual({path.rsplit("/", 1)[1] for path in code if not path.startswith(("/System/", "/usr/lib/"))}, {"boxcrane-vm", "libboxcrane.dylib"})
        self.assertNotIn(str(PACK), loaded)
        p.stdin.close()
        self.assertEqual(p.wait(timeout=10), 0)

    def test_worker_dies(self):
        """The program that loses its worker ends at once and never sees a wrong result. Others go on."""
        s = Session(self, "(/tmp/t work; echo first $?) & sleep .5; /tmp/t work second: & "
                          "cat >/dev/null; killall t; /tmp/t rounds 100; echo done", keep=True)
        s.until(r"^500 rounds, 0 wrong$")
        s.until(r"^second:300 rounds")
        first, second = workers(s.proc.pid)
        killed = time.monotonic()
        os.kill(first, signal.SIGKILL)
        self.assertEqual(s.until(r"^first (\d+)$", 5)[1], "135", "not ended by SIGBUS")
        self.assertLess(time.monotonic() - killed, 1)
        # However fast the other one is, it has to get somewhere after that.
        seen = s.said.count("\nsecond:")
        while s.said.count("\nsecond:") < seen + 20:
            self.assertLess(time.monotonic() - killed, 20, "the other program stood still")
            time.sleep(.02)
        s.go_on()
        s.until(r"^done$", 20)
        self.assertEqual(s.end(), 0)
        self.assertEqual(set(re.findall(r", (\d+) wrong", s.said)), {"0"}, s.said)
        self.assertRegex(s.errors, rb"^boxcrane-vm: GPU: t has lost the GPU: its process has ended\nBus error\n")

    def test_endless_shader(self):
        """macOS lets it run for ever, so we end it after 30 s. Another program goes on meanwhile."""
        s = Session(self, "/tmp/t work other: & /tmp/t endless; echo endless $?; killall t; /tmp/t rounds 100; echo done")
        s.until("^begins$")
        begin = time.monotonic()
        self.assertEqual(s.until(r"^endless (\d+)$", 40)[1], "135", "not ended by SIGBUS")
        self.assertAlmostEqual(time.monotonic() - begin, 30, delta=2)
        self.assertNotIn("it came back", s.said)
        s.until("^done$")
        self.assertEqual(s.end(), 0)
        self.assertEqual(set(re.findall(r", (\d+) wrong", s.said)), {"0"}, s.said)
        self.assertGreater(len(re.findall("^other:", s.said, re.M)), 100, "the other program stood still")
        self.assertIn(b"boxcrane-vm: GPU: t has lost the GPU: the GPU has worked for 30 s without finishing anything\n", s.errors)

    def test_endless_shader_that_nobody_waits_for(self):
        """The same for a program that asks for no fence, so that we cannot see from outside what it does."""
        s = Session(self, "/tmp/t work other: & /tmp/t endless quiet; echo endless $?; killall t; /tmp/t rounds 100; echo done")
        s.until("^begins$")
        begin = time.monotonic()
        self.assertEqual(s.until(r"^endless (\d+)$", 45)[1], "135", "not ended by SIGBUS")
        self.assertAlmostEqual(time.monotonic() - begin, 35, delta=3)
        s.until("^done$")
        self.assertEqual(s.end(), 0)
        self.assertEqual(set(re.findall(r", (\d+) wrong", s.said)), {"0"}, s.said)
        self.assertGreater(len(re.findall("^other:", s.said, re.M)), 100, "the other program stood still")
        self.assertRegex(s.errors, rb"boxcrane-vm: GPU: t has lost the GPU: its process has ended. Its process said: .*the GPU has worked for 32 s without finishing anything\n")

    def test_a_lot_of_work_that_gets_done(self):
        """Longer than an endless shader may run. But one part after the other is finished, also if nobody asks."""
        s = Session(self, "/tmp/t backlog 56; echo backlog $?; /tmp/t rounds 100")
        self.assertEqual(s.end(200), 0)
        took = re.search(r"^28 parts of \d+ after ([\d.]+) s\nall done: 1, after (\d+) s\nbacklog 0\n100 rounds of 1024 values, 0 wrong", s.said)
        self.assertTrue(took, (s.said, s.errors))
        self.assertLess(float(took[1]), 5, "the parts have not waited at once")
        self.assertGreater(int(took[2]), 40, s.said)
        self.assertEqual(s.errors, b"")

    def test_memory_limit(self):
        """One program hears of the limit from Vulkan, whether it uses the memory or not, and lives on."""
        s = Session(self, "for how in map none fill; do /tmp/t hog 100 $how; echo $how $?; done; /tmp/t rounds 100", "--gpu-memory", "1024")
        self.assertEqual(s.end(), 0)
        for how in ("map", "none", "fill"):
            self.assertRegex(s.said, rf"refused after (9|10)00 MiB: -2 VK_ERROR_OUT_OF_DEVICE_MEMORY\n{how} 0\n")
        self.assertIn("100 rounds of 1024 values, 0 wrong", s.said)
        self.assertEqual(s.errors, b"")

    def test_memory_of_all_programs(self):
        """Together they get no more than one alone, whether Linux sees the memory or only the GPU. What one had
        is there for others when it has ended, and also when only its worker has."""
        s = Session(self, "for how in fill map; do for i in 1 2 3; do /tmp/t hog 50 $how 1 >/tmp/$i & done; wait; for i in 1 2 3; do echo $how $(tail -n 1 /tmp/$i); done; done; "
                          "/tmp/t hog 50 fill 60 >/tmp/held & while ! grep -q refused /tmp/held; do sleep .1; done; "
                          "while n=$(/tmp/t hog 50 fill | tail -n 1); echo then $n; echo $n | grep -q 'after 0 '; do sleep .2; done; killall t; echo done", "--gpu-memory", "1024", "--memory", "2048")
        s.until("^then refused after 0 MiB", 60)
        os.kill(workers(s.proc.pid)[0], signal.SIGKILL)
        s.until("^done$", 30)
        self.assertEqual(s.end(), 0)
        for how in ("fill", "map"):
            got = [int(n) for n in re.findall(rf"^{how} refused after (\d+) MiB: -2 VK_ERROR_OUT_OF_DEVICE_MEMORY$", s.said, re.M)]
            self.assertEqual(len(got), 3, s.said)
            # Near the end two can be in each other's way, and then both hear that there is none.
            self.assertTrue(850 <= sum(got) <= 1024, got)
        self.assertIn("then refused after 1000 MiB: -2 VK_ERROR_OUT_OF_DEVICE_MEMORY\ndone\n", s.said)

    def test_memory_that_is_given_back_but_still_used(self):
        """What another process has mapped is still there, although the program has given it back."""
        s = Session(self, "/tmp/t hoard 50; /tmp/t rounds 100", "--gpu-memory", "1024", "--memory", "2048")
        self.assertEqual(s.end(), 0)
        self.assertRegex(s.said, r"^refused after (9[05]0|1000) MiB: -\d+\nand only for the GPU: -2\nand later: 0\n100 rounds of 1024 values, 0 wrong")

    def test_clutter(self):
        """What a program makes the process on the Mac need for itself has a limit too."""
        s = Session(self, "/tmp/t clutter; echo clutter $?; /tmp/t rounds 100", "--gpu-memory", "512")
        most, end = 0, time.monotonic() + 60
        while s.proc.poll() is None and time.monotonic() < end:
            most = max([most, *map(footprint, workers(s.proc.pid))])
            time.sleep(.02)
        self.assertEqual(s.end(), 0)
        self.assertRegex(s.said, r"clutter 135\n100 rounds of 1024 values, 0 wrong")
        self.assertRegex(s.errors, rb"t has lost the GPU: the processes for this VM took \d+ MiB of the Mac's memory, and the limit is 512 MiB")
        self.assertTrue(512 < most < 2048, most)

    def test_crowd(self):
        """There are 16 places. Who comes later is refused, and gets one when others have left."""
        s = Session(self, "/tmp/t crowd 17; for i in 1 2 3 4 5; do /tmp/t crowd 16 | tail -1; done; echo done")
        s.until("^done$", 60)
        self.assertEqual(s.end(), 0)
        self.assertEqual(re.findall(r"^open 1\d$", s.said, re.M)[6:], ["open 16"] * 6)
        self.assertNotIn("open 17", s.said)

    def test_hostile_programs(self):
        """What a program without any rights in the guest can do to the GPU ends only itself."""
        s = Session(self, "chmod 666 /dev/dri/renderD128; for what in jump 'nonsense 40' 'flood' 'kernel'; do su nobody -s /bin/sh -c \"/tmp/t $what\"; echo $what $?; done; /tmp/t rounds 100; dmesg | grep -c Oops; echo done", "--gpu-memory", "2048")
        s.until("^done$", 90)
        self.assertEqual(s.end(), 0)
        self.assertRegex(s.said, r"(?m)^wrote d65f03c0\njump 135$")
        self.assertRegex(s.said, r"(?m)^nonsense 40 0$")
        self.assertRegex(s.said, r"(?m)^flood 0$")
        self.assertRegex(s.said, r"(?m)^write: Bad address\nkernel 0$")
        self.assertIn("100 rounds of 1024 values, 0 wrong", s.said)
        self.assertIn("\n0\ndone\n", s.said)

    def test_vm_ends_with_work_under_way(self):
        """However it ends, nothing of it stays on the Mac."""
        for how in ("power off", signal.SIGTERM, signal.SIGKILL):
            with self.subTest(how=how):
                s = Session(self, "(/tmp/t work & /tmp/t endless &) >/dev/null; sleep 2; echo ready; sleep " + ("1; poweroff -f" if how == "power off" else "60"))
                s.until("^ready$")
                mine = workers(s.proc.pid)
                self.assertEqual(len(mine), 2)
                if how != "power off":
                    s.proc.send_signal(how)
                s.proc.wait(timeout=10)
                end = time.monotonic() + 10
                while time.monotonic() < end and any(subprocess.run(["/bin/ps", "-p", str(pid)], capture_output=True).returncode == 0 for pid in mine):
                    time.sleep(.05)
                self.assertLess(time.monotonic(), end, "a worker is still there")
        # Nobody could clean up after SIGKILL. The next VM that uses the GPU does it.
        self.assertEqual(Session(self, "/tmp/t rounds 1").end(), 0)

    def test_sandbox(self):
        """A library in the place of the Vulkan driver runs inside a real worker, and tries to get out."""
        folder = Path(tempfile.mkdtemp(prefix="bxg.", dir="/private/tmp"))
        self.addCleanup(lambda: subprocess.run(["/bin/rm", "-r", folder]))
        tcp = socket.create_server(("127.0.0.1", 0))
        door = socket.socket(socket.AF_UNIX)
        door.bind(str(folder / "s"))
        door.listen()
        for s in (tcp, door):
            self.addCleanup(s.close)
        (folder / "canary").write_text("canary\n")
        (self.home / "canary").write_text("canary\n")
        library = folder / "escape.dylib"
        subprocess.run(["/usr/bin/clang", "-dynamiclib", "-O1", "-Wall", "-Werror", "-framework", "IOKit", "-o", library, HERE / "gpu/escape_test.c", f'-DPORT={tcp.getsockname()[1]}',
                        f'-DFOLDER="{folder}"', f'-DHOME="{os.path.expanduser("~" + os.environ.get("USER", ""))}"', f"-DTESTER={os.getpid()}"], check=True)

        def attempts(text):
            return dict(line.rsplit(": ", 1) for line in text.splitlines() if ": " in line)

        # Without the sandbox the attempts have to work, or they show nothing.
        (folder / "control").mkdir()
        subprocess.run([sys.executable, "-c", f"import ctypes; ctypes.CDLL({str(library)!r})"], env={"OUT": str(folder / "control")}, check=True, timeout=30)
        control = attempts((folder / "control/attempts").read_text())
        self.env["BOXCRANE_GPU_DRIVER"] = str(library)
        s = Session(self, "/tmp/t info & sleep 20")
        end, found = time.monotonic() + 15, []
        while time.monotonic() < end and not found:
            found = [p for p in CACHES.glob(f"boxcrane-gpu-{s.proc.pid}-*/attempts") if p.read_text().endswith("end\n")]
            time.sleep(.05)
        self.assertTrue(found, s.errors)
        inside = attempts(found[0].read_text())
        s.proc.terminate()
        s.proc.wait(timeout=10)
        self.assertEqual(inside.keys(), control.keys())
        self.assertEqual({k: v for k, v in inside.items() if v == "worked"}, {"its own folder": "worked", "shared memory for the VM": "worked"})
        tries = [k for k in inside if k not in ("its own folder", "shared memory for the VM")]
        self.assertGreaterEqual(len(tries), 31)
        self.assertGreaterEqual(sum(control[k] == "worked" for k in tries), 27, control)
        for s in (tcp, door):
            s.settimeout(0)
            with self.subTest("the control was the only one that arrived"):
                s.accept()[0].close()
                self.assertRaises(BlockingIOError, s.accept)
        print(f"\n{len(tries)} attempts, 0 worked in the sandbox and {sum(control[k] == 'worked' for k in tries)} without it", file=sys.stderr)

    def test_refusals(self):
        """Nobody gets a VM without a GPU who has asked for one."""
        folder = self.home / "project"
        folder.mkdir()
        for args, choice, message in (
            (("--gpu", "--share", str(folder)), None, "shared folder"), (("--gpu",), "vz", "BOXCRANE_VM=vz"),
            (("--gpu-memory", "100"), None, "--gpu-memory can be 256 to"), (("--gpu-memory", "x"), None, "--gpu-memory can be 256 to"), (("--gpu-memory", "99999999"), None, "--gpu-memory can be 256 to"),
        ):
            with self.subTest(args=args):
                env = {k: v for k, v in self.env.items() if k != "BOXCRANE_VM"} | ({"BOXCRANE_VM": choice} if choice else {})
                p = subprocess.run([BOX, "vm", *args, "--", "echo", "ran"], env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual((p.returncode, p.stdout), (125, ""), p.stderr)
                self.assertIn(message, p.stderr)
                self.assertEqual(p.stderr.count("\n"), 1)

    def test_no_fallback(self):
        """If our VM does not start, Apple's framework does not take over: it has no GPU."""
        folder = self.home / "broken"
        folder.mkdir()
        for file in ("boxcrane-vm", "libboxcrane.dylib", "kernel", "ramdisk", "alpine.img", "gpu"):
            subprocess.run(["/bin/cp", "-cR", OUT / file, folder], check=True)
        with open(folder / "gpu/kernel-gpu", "r+b") as f:
            f.seek(56)
            f.write(b"none")
        env = {k: v for k, v in self.env.items() if k != "BOXCRANE_VM"}
        p = subprocess.run([folder / "boxcrane-vm", "--vm", "--gpu", "--", "echo", "ran"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual((p.returncode, p.stdout), (125, ""))
        self.assertIn("is not an arm64 kernel", p.stderr)
        (folder / "gpu/capset").unlink()
        p = subprocess.run([folder / "boxcrane-vm", "--vm", "--gpu", "--", "echo", "ran"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual((p.returncode, p.stdout), (125, ""))
        self.assertIn("bx gpu install", p.stderr)

    def test_the_pack_stays_while_it_is_used(self):
        """`bx gpu install` removes only packs that nobody has locked, and a VM needs its own until it ends."""
        folder = self.home / "installed"
        folder.mkdir()
        for file in ("boxcrane-vm", "libboxcrane.dylib", "kernel", "ramdisk", "alpine.img"):
            subprocess.run(["/bin/cp", "-c", OUT / file, folder], check=True)
        subprocess.run(["/bin/cp", "-cR", PACK, folder / "gpu-1"], check=True)
        (folder / "gpu").symlink_to("gpu-1")
        p = subprocess.Popen([folder / "boxcrane-vm", "--vm", "--gpu", "-i", "--", "cat"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close(), p.stdin.close()))
        p.stdin.write(b"up\n")
        p.stdin.flush()
        self.assertEqual(p.stdout.readline(), b"up\n")
        pack = os.open(folder / "gpu-1", os.O_RDONLY)
        self.addCleanup(os.close, pack)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(pack, fcntl.LOCK_EX | fcntl.LOCK_NB)
        p.stdin.close()
        self.assertEqual(p.wait(timeout=10), 0)
        p.stdout.close()
        fcntl.flock(pack, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @unittest.skipUnless(os.environ.get("TEST_NET"), "set TEST_NET=1 to contact Alpine")
    def test_vulkaninfo_alpine(self):
        p = subprocess.run([BOX, "vm", "--net", "--gpu", "--", "sh", "-c", "apk add -q vulkan-tools vulkan-loader >&2 && vulkaninfo --summary"], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"deviceName +=.* Virtio-GPU Venus \(Apple M")
        self.assertRegex(p.stdout, r"driverName +=.* venus")
        self.assertNotIn("GPU1:", p.stdout, "both drivers were loaded")


@unittest.skipUnless(smoke.MACOS >= 27 and not smoke.APPLE, "only Boxcrane's own VM has a GPU")
@unittest.skipUnless((PACK / "ramdisk-gpu").exists() and (OUT / "ubuntu.img").exists(), "run engine/gpu/build.sh and engine/agents.sh")
class GpuWorkspace(smoke.Case):
    setUp, machine, guest, shutdown = (getattr(machine_test.Workspace, name) for name in ("setUp", "machine", "guest", "shutdown"))

    def test_workspace(self):
        self.machine("start", "dev", "--gpu", "--cpus", "4", "--memory", "3072")
        self.assertIn(b"3072 MiB  gpu", self.machine("list"))
        where = "/dev/boxcrane-gpu/glibc.json:/dev/boxcrane-gpu/musl.json"
        look = ["sh", "-c", "echo $VK_DRIVER_FILES $VK_ICD_FILENAMES; test -r /dev/dri/renderD128 -a -w /dev/dri/renderD128 && echo mine"]
        self.assertEqual(self.guest(*look), f"{where} {where}\nmine\n".encode())
        self.assertRegex(self.machine("ssh", "dev", data=look[2].encode()).decode(), f"{where} {where}\nmine\n$")
        # The compiler in the workspace builds the test program, for glibc this time.
        files = subprocess.run(["/usr/bin/tar", "c", "-C", HERE / "gpu", "guest_test.c", "guest_test.h", "-C", headers(), "vulkan", "vk_video"], capture_output=True, check=True, env={**os.environ, "COPYFILE_DISABLE": "1"}).stdout
        self.guest("sh", "-c", "mkdir t && tar x -C t 2>/dev/null; cc -O2 -It -o t/t t/guest_test.c -ldl", data=files)
        self.assertRegex(self.guest("t/t", "info"), rb"deviceName = Virtio-GPU Venus \(Apple M\d.*\)\ndriverName = venus\n")
        self.assertIn(b" 0 wrong", self.guest("t/t", "rounds", "5000"))
        if os.environ.get("TEST_NET"):
            self.guest("sh", "-c", "sudo apt-get -qq update && sudo apt-get install -y -qq --no-install-recommends vulkan-tools >/dev/null 2>&1", timeout=200)
            said = self.guest("vulkaninfo", "--summary").decode()
            self.assertRegex(said, r"deviceName +=.* Virtio-GPU Venus \(Apple M")
            self.assertRegex(said, r"driverName +=.* venus")
            self.assertNotIn("GPU1:", said)
        # A setting stays until somebody changes it, and nothing of it stays after that.
        self.machine("stop", "dev")
        self.machine("start", "dev")
        self.assertIn(b" 0 wrong", self.guest("t/t", "rounds", "100"))
        self.machine("stop", "dev")
        self.machine("start", "dev", "--no-gpu")
        self.assertNotIn(b"gpu", self.machine("list", "--json"))
        self.assertEqual(self.guest("sh", "-c", "echo [$VK_DRIVER_FILES$VK_ICD_FILENAMES]; ls -d /dev/dri /dev/boxcrane-gpu 2>/dev/null; grep -c boxcrane /etc/environment; true"), b"[]\n0\n")
        # What the user has written stays, and counts more than ours. So does our block if it is damaged.
        for own in ("A=1\n  export VK_DRIVER_FILES=/mine\n\nB=2\n", "A=1\n# boxcrane --gpu\nVK_DRIVER_FILES=/mine\n", f"A=1\n# boxcrane --gpu\nVK_DRIVER_FILES={where}\nB=2\n",
                    # Whole, but with something that is not from us, or no longer.
                    f"# boxcrane --gpu\nVK_DRIVER_FILES={where}\nVK_LAYER_PATH=/layers\n# end of boxcrane --gpu\n", "# boxcrane --gpu\nVK_DRIVER_FILES=/mine\n# end of boxcrane --gpu\nB=2\n",
                    f"# boxcrane --gpu\nVK_DRIVER_FILES={where}:/usr/share/vulkan/icd.d/lvp_icd.json\n# end of boxcrane --gpu\n"):
            with self.subTest(own=own):
                self.guest("sudo", "tee", "/etc/environment", data=own.encode())
                for gpu, more in (("--gpu", f"# boxcrane --gpu\nVK_ICD_FILENAMES={where}\nVN_PERF=no_async_mem_alloc\n# end of boxcrane --gpu\n"), ("--no-gpu", "")):
                    self.machine("stop", "dev")
                    self.machine("start", "dev", gpu)
                    self.assertEqual(self.guest("cat", "/etc/environment").decode(), own + more)


if __name__ == "__main__":
    smoke.main()
