"""Real Apple silicon integration tests. All VM state is under a temporary HOME."""
import concurrent.futures
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import os
import plistlib
import re
from pathlib import Path
import platform
import pty
import select
import signal
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest

BOX = Path(__file__).resolve().parent / "out" / "boxcrane"
# Who runs the VMs: BOXCRANE_VM=vz for Apple's framework, hv for our own program and nothing
# else. Without it Boxcrane chooses, as for its users: our own from macOS 27 on.
CHOICE = {name: value for name, value in os.environ.items() if name in ("BOXCRANE_VM", "BOXCRANE_DOCKER")}
MACOS = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.osproductversion"], text=True).split(".")[0])
USUAL = "hv" if MACOS >= 27 else "vz"
APPLE = CHOICE.get("BOXCRANE_VM", USUAL) == "vz"


def allocated(disk):
    return os.stat(disk).st_blocks * 512


def add_dead_blocks(disk, size):
    """Leave a stopped disk as deleted files do: free in Linux, stored on the Mac.
    Writing zeros into the widest hole changes no content."""
    seek_hole, seek_data = 3, 4  # Darwin. Python 3.9 does not name them here.
    with open(disk, "r+b") as f:
        fd, end, at, holes = f.fileno(), os.path.getsize(disk), 0, []
        while at < end:
            hole = os.lseek(fd, at, seek_hole)
            try:
                at = os.lseek(fd, hole, seek_data)
            except OSError:  # no data after this hole
                at = end
            holes.append((at - hole, hole))
        width, hole = max(holes)
        assert width >= size, "no hole is wide enough"
        start = hole + (width - size) // 2 & -4096
        for offset in range(start, start + size, 1 << 20):
            os.pwrite(fd, bytes(1 << 20), offset)
        os.fsync(fd)


def tcp_options(pid):
    """The SO_ options of a process's TCP sockets, by the port of the client."""
    lib, fds, info = ctypes.CDLL(None), (ctypes.c_int32 * 2048)(), ctypes.create_string_buffer(792)
    n = lib.proc_pidinfo(pid, 1, ctypes.c_uint64(0), fds, ctypes.sizeof(fds)) // 8  # PROC_PIDLISTFDS
    found = {}
    for fd, kind in zip(fds[0:2 * n:2], fds[1:2 * n:2]):
        if kind == 2 and lib.proc_pidfdinfo(pid, fd, 3, info, 792) == 792:  # a socket, PROC_PIDFDSOCKETINFO
            type_, _, family = struct.unpack_from("3i", info, 176)
            if (type_, family) == (socket.SOCK_STREAM, socket.AF_INET):
                found[struct.unpack_from("!H", info, 264)[0]] = struct.unpack_from("H", info, 188)[0]
    return found


def read_slowly(command, stream, **kw):
    """Runs a command whose stdout or stderr is a non-blocking pipe, as ssh and Node leave it
    behind for all who share it. Reads slowly at first and returns the exit code and all data."""
    reader, writer = os.pipe()
    fcntl.fcntl(writer, fcntl.F_SETFL, os.O_NONBLOCK)
    out = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, stream: writer}
    with subprocess.Popen(command, **out, **kw) as p, open(reader, "rb", buffering=0) as pipe:
        os.close(writer)
        time.sleep(.3)
        data = b""
        while part := pipe.read(4096):
            data += part
            if len(data) < 300000:
                time.sleep(.001)
        return p.wait(timeout=10), data


# In the environment of all that this run starts, so that end_rest() finds it.
MARK = {"TEST_RUN": str(os.getpid())}


class End:
    told = 0  # the first signal
    in_test = False


# A signal waits until these are done. In between nobody else knows what they have just made.
WHOLE = [subprocess.Popen.__init__.__code__, tempfile.TemporaryDirectory.__init__.__code__]


def told_to_end(number, frame):
    """SIGTERM and Ctrl-C interrupt a test once. They never interrupt a clean-up."""
    End.told = End.told or number
    if not End.in_test:
        return
    while frame:
        if frame.f_code in WHOLE:
            threading.Timer(.01, os.kill, (os.getpid(), number)).start()
            return
        frame = frame.f_back
    End.in_test = False
    raise KeyboardInterrupt


class Case(unittest.TestCase):
    """After SIGTERM or Ctrl-C the clean-ups of the test still run, but no further test."""

    def run(self, result=None):
        if not End.told:
            super().run(result)
        if End.told:
            result.stop()

    def _callTestMethod(self, method):
        self.env.update(MARK)
        try:
            try:
                End.in_test = True
                if End.told:
                    raise KeyboardInterrupt
                method()
            finally:
                End.in_test = False
        except KeyboardInterrupt as e:
            # unittest would skip the clean-ups. Any other exception would only end a subtest.
            raise RuntimeError(f"ended by {signal.Signals(End.told).name}") from e


def main():
    signal.signal(signal.SIGTERM, told_to_end)
    if signal.getsignal(signal.SIGINT) != signal.SIG_IGN:  # as in the background of a script
        signal.signal(signal.SIGINT, told_to_end)
    result = unittest.main(verbosity=2, exit=False).result
    sys.exit(128 + End.told if End.told else not result.wasSuccessful())


def end_rest():
    """After a signal, ends what the other clean-ups could not. If it cuts off a start, the VM goes
    on without it, and `machine stop` does not reach a Linux that still boots."""
    begin, asked = time.monotonic(), set()
    while End.told and (seconds := time.monotonic() - begin) < 10:
        rows = subprocess.run(["/bin/ps", "-Eaxww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace", start_new_session=True).stdout
        pids = [int(row.split()[0]) for row in rows.splitlines() if "TEST_RUN=" + MARK["TEST_RUN"] in row.split()]
        if not pids:
            return
        for pid in pids:
            with contextlib.suppress(OSError):
                # A VM with a network may need some seconds, or macOS keeps its interface for ever.
                if seconds > 6:
                    os.kill(pid, signal.SIGKILL)
                elif pid not in asked:
                    os.kill(pid, signal.SIGTERM)
                    asked.add(pid)
        time.sleep(.05)


HANGS = 20  # seconds. A disk image is normally there after one or two.


def hdiutil(*args, limit=5):
    """Calls hdiutil. If that hangs, it ends hdiutil's own processes, and nothing else."""
    # A signal to all of us must not end hdiutil alone. Its helpers would go on, and nobody would find them.
    with subprocess.Popen(["/usr/bin/hdiutil", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True) as p:
        try:
            out = p.communicate(timeout=limit)[0]
        except BaseException:
            # Mostly it is newfs that hangs. Without it macOS clears up by itself.
            for name in ("newfs_", ""):
                rows = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,ucomm="], capture_output=True, text=True).stdout.splitlines()
                family = [p.pid]
                for parent in family:
                    family += [int(row.split()[0]) for row in rows if int(row.split()[1]) == parent]
                for row in rows:
                    pid, _, program = row.split(None, 2)
                    if int(pid) in family and program.startswith(name):
                        with contextlib.suppress(OSError):
                            os.kill(int(pid), signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.communicate(timeout=3)
                    break
            raise
    if p.returncode and args[0] != "detach":
        raise subprocess.CalledProcessError(p.returncode, p.args)
    return out


def drop_image(image):
    """Detaches a disk image if it is there. If macOS does not let go of it, its helper has to end."""
    for last in (False, False, True):
        with contextlib.suppress(subprocess.TimeoutExpired):
            mine = [i for i in plistlib.loads(hdiutil("info", "-plist"))["images"] if os.path.realpath(i.get("image-path", "/")) == os.path.realpath(image)]
            if not mine:
                return
            if last and mine[0].get("hdid-pid"):
                with contextlib.suppress(OSError):
                    os.kill(mine[0]["hdid-pid"], signal.SIGKILL)
            for disk in {re.match(r"/dev/disk\d+", part["dev-entry"])[0] for part in mine[0]["system-entities"]}:
                hdiutil("detach", "-force", disk)
        time.sleep(.2)


@contextlib.contextmanager
def full_disk(size="2m", kind="HFS+", place=None):
    """A folder on a disk of its own, by default with room for less than 2 MB.

    Now and then macOS hangs while it makes such a disk, and then nobody on this Mac gets
    another one. So there is a time limit and a second try, and the disk always goes away."""
    with tempfile.TemporaryDirectory(dir=place) as folder:
        disk, images = folder + "/disk", (folder + "/first.dmg", folder + "/second.dmg")
        os.mkdir(disk)
        try:
            for image in images:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    hdiutil("create", "-quiet", "-size", size, "-fs", kind, "-volname", "full", image, limit=HANGS)
                    hdiutil("attach", "-quiet", "-nobrowse", "-mountpoint", disk, image, limit=HANGS)
                    break
                drop_image(image)
            else:
                raise RuntimeError("macOS hangs while it makes a disk image")
            yield disk
        finally:
            for image in images:
                drop_image(image)


def copy_disk(image, to):
    """Copies a sparse disk to another volume, without its holes."""
    seek_hole, seek_data = 3, 4  # Darwin. Python 3.9 does not name them here.
    with open(image, "rb") as a, open(to, "wb") as b:
        end, at = os.path.getsize(image), 0
        b.truncate(end)
        while at < end:
            try:
                at = os.lseek(a.fileno(), at, seek_data)
            except OSError:  # no data after this hole
                break
            hole = os.lseek(a.fileno(), at, seek_hole)
            while at < hole:
                at += os.pwrite(b.fileno(), os.pread(a.fileno(), min(hole - at, 1 << 20), at), at)


def fill_up(folder, left):
    """Fills the volume of a folder with a file that has no holes, until `left` bytes are free."""
    with open(folder + "/ballast", "ab", buffering=0) as f:
        most = 1 << 23
        while most >= 4096 and (room := os.statvfs(folder).f_bavail * os.statvfs(folder).f_frsize - left) > 0:
            try:
                f.write(os.urandom(min(room, most)))
            except OSError:  # smaller pieces may still fit
                most //= 2
        os.fsync(f.fileno())


# Inserted into our programs. The flushes named in FAIL_CALLS fail with FAIL_WITH, but only for files
# with FAIL_FILES in their path: the disks of VMs, so that nothing else is in the way.
BAD_DRIVE = r"""
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/param.h>
#include <unistd.h>
static int refuses(int fd, const char *call) {
    char path[MAXPATHLEN] = "";
    fcntl(fd, F_GETPATH, path);
    return strstr(getenv("FAIL_CALLS"), call) && strstr(path, getenv("FAIL_FILES")) ? (errno = atoi(getenv("FAIL_WITH"))) : 0;
}
static int my_fcntl(int fd, int command, ...) {
    va_list rest;
    va_start(rest, command);
    void *argument = va_arg(rest, void *);
    va_end(rest);
    if (command == F_FULLFSYNC && refuses(fd, "full")) return -1;
    if (command == F_BARRIERFSYNC && refuses(fd, "barrier")) return -1;
    return fcntl(fd, command, argument);
}
static int my_fsync(int fd) { return refuses(fd, "fsync") ? -1 : fsync(fd); }
#define REPLACE(mine, theirs) __attribute__((used, section("__DATA,__interpose"))) static struct { const void *a, *b; } i_##theirs = {(void *)mine, (void *)theirs};
REPLACE(my_fcntl, fcntl) REPLACE(my_fsync, fsync)
"""


# While the file in NO_THREADS exists, a program with this library cannot start a thread.
NO_THREADS = r"""
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <unistd.h>
static int mine(pthread_t *t, const pthread_attr_t *a, void *(*f)(void *), void *x) {
    const char *file = getenv("NO_THREADS");
    return file && access(file, F_OK) == 0 ? EAGAIN : pthread_create(t, a, f, x);
}
__attribute__((used, section("__DATA,__interpose"))) static struct { const void *now, *was; } swap = {(void *)mine, (void *)pthread_create};
"""


def bad_drive(folder, code, calls, files="root.img"):
    """The environment for a Boxcrane whose drive refuses these flushes with this error."""
    library = Path(folder, "drive.dylib")
    if not library.exists():
        subprocess.run(["/usr/bin/clang", "-dynamiclib", "-x", "c", "-", "-o", library], input=BAD_DRIVE.encode(), check=True)
    return {"DYLD_INSERT_LIBRARIES": str(library), "FAIL_WITH": str(code), "FAIL_CALLS": calls, "FAIL_FILES": files}


class MortalMac:
    """A volume for the files of a Mac, and what is left of them if macOS dies at a moment.

    The volume is in a disk image, and that image in RAM. die() empties the cache of the image's
    device, which no file system takes part in, and clones the image. So the clone holds what
    macOS had given to its drive by then, and nothing that it only had in mind."""

    def __init__(self):
        self.devices, self.deaths = [], 0
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.home, self.name = Path(self.temp.name, "home"), "mortal" + str(os.getpid())
        self.home.mkdir()
        self.ram = Path("/Volumes", self.name)

    def tool(self, *args):
        return subprocess.run(args, check=True, capture_output=True, text=True, timeout=60, start_new_session=True).stdout

    def attach(self, *args):
        self.devices.append(self.tool("/usr/bin/hdiutil", "attach", *args).split()[0])
        return self.devices[-1]

    def detach(self, device):
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", "-force", device], timeout=60)
        self.devices.remove(device)

    def __enter__(self):
        try:
            ram = self.attach("-nomount", "ram://3000000")  # 1.5 GB, but only what is written takes memory
            self.tool("/usr/sbin/diskutil", "quiet", "eraseVolume", "APFS", self.name, ram)
            hdiutil("create", "-quiet", "-size", "700m", "-fs", "APFS", "-volname", "mac", "-type", "UDIF", str(self.ram / "0.dmg"), limit=HANGS)
            self.device = self.attach("-nobrowse", "-noverify", "-mountpoint", str(self.home), str(self.ram / "0.dmg"))
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        for device in self.devices[::-1]:
            self.detach(device)
        self.temp.cleanup()

    def die(self):
        with open(self.device.replace("/dev/disk", "/dev/rdisk"), "rb", buffering=0) as f:
            fcntl.ioctl(f, 0x20006416)  # DKIOCSYNCHRONIZECACHE
        self.deaths += 1
        left = self.ram / f"{self.deaths}.dmg"
        if ctypes.CDLL(None).clonefile(bytes(self.ram / "0.dmg"), bytes(left), 0):
            raise OSError("clonefile")
        return left

    @contextlib.contextmanager
    def after(self, left):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            device = self.attach("-nobrowse", "-noverify", "-mountpoint", folder, str(left))
            try:
                yield Path(folder)
            finally:
                self.detach(device)


WHOLE.append(MortalMac.attach.__code__)


def send_buffers(pid):
    """The sizes that macOS gives the send buffers of a process's Unix stream sockets."""
    lib, fds, info = ctypes.CDLL(None), (ctypes.c_int32 * 2048)(), ctypes.create_string_buffer(792)
    n = lib.proc_pidinfo(pid, 1, ctypes.c_uint64(0), fds, ctypes.sizeof(fds)) // 8  # PROC_PIDLISTFDS
    sizes = []
    for fd, kind in zip(fds[0:2 * n:2], fds[1:2 * n:2]):
        if kind == 2 and lib.proc_pidfdinfo(pid, fd, 3, info, 792) == 792:  # a socket, PROC_PIDFDSOCKETINFO
            type_, _, family = struct.unpack_from("3i", info, 176)
            if (type_, family) == (socket.SOCK_STREAM, socket.AF_UNIX):
                sizes.append(struct.unpack_from("I", info, 236)[0])
    return sizes


class Linux(Case):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.addCleanup(end_rest)
        self.home = Path(home.name)
        # No Apple container, Docker, or other helper can be found via PATH.
        self.env = {"HOME": home.name, "PATH": "/nonexistent", **CHOICE}

    def vm(self, *args, code=0, data=None):
        p = subprocess.run([BOX, "vm", *args], input=data, capture_output=True,
                           timeout=20, env=self.env)
        self.assertEqual(p.returncode, code, p.stderr)
        return p

    def start(self, *args, **kwargs):
        proc = subprocess.Popen([BOX, "vm", *args], env=self.env, **kwargs)

        def stop():
            if proc.poll() is None:
                proc.terminate()  # see end_rest()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=3)
                proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()

        self.addCleanup(stop)
        return proc

    def engine(self, *args, box=BOX, choice=None, **kw):
        """Who runs such a VM: hv for our own program, vz for Apple's framework. The console tells."""
        env = {k: v for k, v in self.env.items() if k != "BOXCRANE_VM"} | ({"BOXCRANE_VM": choice} if choice else {})
        p = subprocess.run([box, "vm", *args, "--", "sh", "-c", "cat /proc/cmdline; exit 6"], env=env, capture_output=True, timeout=30)
        self.assertEqual((p.returncode, p.stderr), (6, b""))
        return "hv" if b"console=ttyAMA0" in p.stdout else "vz" if b"console=hvc0" in p.stdout else p.stdout

    def program(self, name):
        """Another copy of the program, to be changed."""
        folder = self.home / name
        folder.mkdir()
        for file in ("boxcrane", "boxcrane-vm", "libboxcrane.dylib", "kernel", "ramdisk", "alpine.img"):
            subprocess.run(["/bin/cp", "-c", BOX.with_name(file), folder], check=True)
        return folder

    def test_choice_of_engine(self):
        self.assertEqual(self.engine(), USUAL)
        self.assertEqual(self.engine(choice="hv"), "hv")
        self.assertEqual(self.engine(choice="vz"), "vz")
        self.assertEqual(self.engine("--name", "lab"), USUAL)
        self.assertEqual(self.engine("--name", "lab", choice="vz"), "vz")
        # Only Apple's framework can share a folder.
        project = self.home / "project"
        project.mkdir()
        self.assertEqual(self.engine("--share", project), "vz")
        p = subprocess.run([BOX, "vm", "--share", project, "--", "true"], env={**self.env, "BOXCRANE_VM": "hv"}, capture_output=True, text=True, timeout=10)
        self.assertEqual((p.returncode, p.stdout), (125, ""))
        self.assertRegex(p.stderr, "^engine: BOXCRANE_VM=hv .* --share, or unset BOXCRANE_VM\n$")
        for command in (("vm", "--", "true"), ("machine", "start", "dev")):
            p = subprocess.run([BOX, *command], env={**self.env, "BOXCRANE_VM": "apple", "BOXCRANE_NO_AUTO_INIT": "1"}, capture_output=True, text=True, timeout=10)
            self.assertEqual((p.returncode, p.stdout), (125, ""))
            self.assertRegex(p.stderr, '^engine: BOXCRANE_VM is "apple". Use vz .* or hv .*\n$')
        # None of this was an emergency.
        self.assertFalse((self.home / "Library/Application Support/boxcrane/vms/engine.log").exists())

    def test_more_memory_than_the_mac_has(self):
        ram = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"])) >> 20
        if ram >= 65536:
            self.skipTest("this Mac has all that a VM may get")
        p = self.vm("--memory", str(ram + 1024), "--", "true", code=125)
        self.assertEqual(p.stderr, b"engine: invalid VM configuration, check RAM, CPU count and boot files\n")

    @unittest.skipIf(MACOS < 27, "Apple's framework is the usual one")
    def test_fallback(self):
        # Whatever keeps our own VM from starting, the user gets one of Apple's.
        note = self.home / "Library/Application Support/boxcrane/vms/engine.log"

        def falls_back(folder, why, slow=False):
            note.unlink(missing_ok=True)
            env = {k: v for k, v in self.env.items() if k != "BOXCRANE_VM"}
            p = subprocess.run([folder / "boxcrane", "vm", "--", "cat", "/proc/cmdline"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("console=hvc0", p.stdout)
            # Nobody has to hear of it, unless it takes long every time.
            self.assertRegex(p.stderr, f"^boxcrane: .*{why}.* BOXCRANE_VM=vz .*\n$" if slow else r"\A\Z")
            self.assertRegex(note.read_text(), rf"^20\S+ boxcrane-vm: Apple's framework runs this VM, because our own could not: .*{why}.*\n$")
            # Whoever wants our own or nothing gets the reason.
            p = subprocess.run([folder / "boxcrane", "vm", "--", "true"], env={**self.env, "BOXCRANE_VM": "hv"},
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 125)
            self.assertRegex(p.stderr, f"^engine: .*{why}.*\n$")

        # A signature without the permission, as of a program that somebody built and signed as before.
        unsigned = self.program("unsigned")
        rights = self.home / "rights.plist"
        rights.write_bytes(plistlib.dumps({"com.apple.security.virtualization": True}))
        subprocess.run(["/usr/bin/codesign", "--sign", "-", "--force", "--entitlements", rights, unsigned / "boxcrane-vm"],
                       check=True, capture_output=True)
        falls_back(unsigned, "no permission to run VMs")

        # A kernel that knows our console by another name says nothing there, and works with Apple's.
        silent = self.program("silent")
        kernel = (silent / "kernel").read_bytes()
        self.assertIn(b"ttyAMA\0", kernel)
        (silent / "kernel").write_bytes(kernel.replace(b"ttyAMA\0", b"ttyXYZ\0"))
        falls_back(silent, "timed out waiting for boot", slow=True)

        # A named disk is the same one, and gets what the command writes, once.
        note.unlink()
        self.vm("--name", "lab", "--", "sh", "-c", "echo ours >>/root/n")
        subprocess.run([unsigned / "boxcrane", "vm", "--name", "lab", "--", "sh", "-c", "echo theirs >>/root/n"],
                       env={k: v for k, v in self.env.items() if k != "BOXCRANE_VM"}, check=True, timeout=30)
        self.assertTrue(note.exists())
        self.assertEqual(self.vm("--name", "lab", "--", "cat", "/root/n").stdout, b"ours\ntheirs\n")

    def test_leftover_disks_go(self):
        # A run that is killed before its VM has the disk leaves it behind. The next one removes it.
        vms = self.home / "Library/Application Support/boxcrane/vms"
        vms.mkdir(parents=True)
        gone = subprocess.Popen(["/usr/bin/true"])
        gone.wait()
        (vms / f".session-{gone.pid}").write_bytes(b"left over")
        (vms / f".session-{os.getpid()}").write_bytes(b"of a run that is not over")
        self.vm("--", "true")
        self.assertEqual([f.name for f in vms.glob(".session*")], [f".session-{os.getpid()}"])

    def test_no_second_try(self):
        # Once Linux has begun, something may have run. Then a failure is a failure.
        broken = self.program("broken")
        with open(broken / "alpine.img", "r+b") as disk:
            disk.write(bytes(1 << 20))
        p = subprocess.run([broken / "boxcrane", "vm", "--", "true"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, p.stderr), (125, "engine: the VM did not start: guest: mounting the disk\n"))
        self.assertFalse((self.home / "Library/Application Support/boxcrane/vms/engine.log").exists())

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

    def test_no_bounce_buffer(self):
        """Linux would keep up to 64 MB for devices that cannot reach all of its memory. We have none."""
        for size in ("512", "3072"):
            log = self.vm("--memory", size, "--", "dmesg").stdout
            self.assertIn(b"Memory: ", log)
            self.assertNotIn(b"software IO TLB: mapped", log)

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

    def test_named_disk_returns_dead_blocks(self):
        self.vm("--name", "lab", "--", "sh", "-c",
                "head -c 8388608 /dev/urandom >/root/keep; sha256sum /root/keep >/root/sum")
        disk = self.home / "Library/Application Support/boxcrane/vms/lab/root.img"
        add_dead_blocks(disk, 256 << 20)
        before = allocated(disk)
        # A failing command still saves the disk, so it must also shrink it.
        self.vm("--name", "lab", "--", "sh", "-c", "sha256sum -c /root/sum; exit 3", code=3)
        self.assertLess(allocated(disk), before - (200 << 20))
        self.vm("--name", "lab", "--", "sha256sum", "-c", "/root/sum")

    def test_copies_at_once(self):
        self.vm("--name", "lab", "--", "sh", "-c", "echo saved >/root/n")
        with concurrent.futures.ThreadPoolExecutor(10) as pool:
            list(pool.map(lambda i: self.vm("clone", "lab", f"copy{i}"), range(20)))
        self.assertEqual(self.vm("--name", "copy19", "--", "cat", "/root/n").stdout, b"saved\n")
        # A boot waits for a copy in progress, and a copy that was killed holds nothing.
        folder = self.home / "Library/Application Support/boxcrane/vms/lab"
        fd = os.open(folder, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        timer = threading.Timer(.5, os.close, [fd])
        timer.start()
        self.vm("--name", "lab", "--", "grep", "saved", "/root/n")
        self.assertTrue(timer.finished.is_set())

    def test_read_only(self):
        self.env.pop("BOXCRANE_VM", None)  # with hv, a shared folder is an error
        project = self.home / "two words"
        project.mkdir()
        (project / "message").write_text("Mac")
        self.vm("--share", self.home, "--", "true", code=2)
        (project / "home").symlink_to(self.home)
        self.vm("--share", project / "home", "--", "true", code=2)
        p = self.vm("--share", project, "--", "sh", "-c", "pwd; cat message; echo linux >message", code=1)
        self.assertEqual(p.stdout, b"/workspace\nMac")
        self.assertEqual((project / "message").read_text(), "Mac")

    def test_saved_files_survive_dead_host(self):
        # Most programs save by rename, or by rewriting in place, without fsync.
        p = self.start("--name", "lab", "--", "sh", "-c", """
            cd /root
            for i in $(seq 50); do echo old >moved$i; echo old >rewritten$i; done
            sync
            for i in $(seq 50); do echo new >temp; mv temp moved$i; echo new >rewritten$i; done
            sleep 0.2
            # Any other program's fsync commits the renames and the truncations.
            dd if=/dev/zero of=other bs=1 count=1 conv=fsync 2>/dev/null
            echo ready; sleep 60""", stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 10)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        p.kill()
        p.wait(timeout=5)
        # Boot the disk as the dead host left it, which is what a machine does.
        lab = self.home / "Library/Application Support/boxcrane/vms/lab"
        (lab / ".session").rename(lab / "root.img")
        for kind in ("moved", "rewritten"):
            kept = self.vm("--name", "lab", "--", "sh", "-c", f"grep -lx new /root/{kind}* | wc -l")
            self.assertEqual(int(kept.stdout), 50, f"{kind} files that kept their content")

    def test_synced_files_survive_dead_host(self):
        # Every line names its file, so text from another file shows.
        p = self.start("--name", "lab", "--", "sh", "-ec", """
            mkdir /root/w; cd /root/w
            awk 'BEGIN { for (f = 1; f <= 1500; f++) { for (i = 0; i < 500; i++) print f, "synced" >f; close(f) } }'
            sync
            ls | xargs sed -i s/synced/edited/
            sleep 0.2; echo ready; sleep 60""", stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 15)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        p.kill()
        p.wait(timeout=5)
        lab = self.home / "Library/Application Support/boxcrane/vms/lab"
        (lab / ".session").rename(lab / "root.img")
        # The edits may be lost. The synced text may not.
        lines = self.vm("--name", "lab", "--", "sh", "-c", """
            cd /root/w; awk '$1 == FILENAME && /^[0-9]+ (synced|edited)$/ { n++ } END { print n + 0 }' *""").stdout
        self.assertEqual(int(lines), 1500 * 500, "lines still in their own file")

    def test_replaced_files_are_old_or_new(self):
        # The host dies while four programs save by rename and a fifth calls fsync.
        p = self.start("--name", "lab", "--", "sh", "-c", """
            cd /root; yes old | head -c 1048576 >old; yes new | head -c 1048576 >new
            for w in 1 2 3 4; do for i in $(seq 25); do cp old saved$w.$i; done; done
            sync
            for w in 1 2 3 4; do
                while :; do for i in $(seq 25); do cp new temp$w; mv temp$w saved$w.$i; done; done &
            done
            sleep 0.5; dd if=/dev/zero of=other bs=1 count=1 conv=fsync 2>/dev/null
            echo ready; wait""", stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 15)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        p.kill()
        p.wait(timeout=5)
        lab = self.home / "Library/Application Support/boxcrane/vms/lab"
        (lab / ".session").rename(lab / "root.img")
        whole = self.vm("--name", "lab", "--", "sh", "-c", """
            cd /root; for f in saved*; do cmp -s $f old || cmp -s $f new || continue; echo $f; done | wc -l""").stdout
        self.assertEqual(int(whole), 100, "files that are whole")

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

    def pipes(self, box):
        """The send buffers of a VM's connections, after proof that it works."""
        p = subprocess.Popen([box, "vm", "-i", "--", "sh", "-c", "echo ready; cat"], env=self.env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(p.kill)
        self.assertTrue(select.select([p.stdout], [], [], 10)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        sizes = send_buffers(p.pid)
        data = bytes(range(256)) * 8192
        self.assertEqual(p.communicate(data, timeout=20), (data, b""))
        self.assertEqual(p.returncode, 0)
        return sizes

    def test_wide_pipe(self):
        if not APPLE:
            # The device for VM sockets makes these itself. A few connections get much room.
            sizes = set(self.pipes(BOX))
            self.assertTrue(sizes and min(sizes) > 131072 and max(sizes) <= 524288, sizes)
            return
        # Without libboxcrane.dylib VMs work and nobody is told, so only this notices.
        ours = 524288  # The host's own buffer for output, see buffered() in main.blood.
        self.assertEqual(set(self.pipes(BOX)) - {ours}, {262144}, "libboxcrane.dylib is not in effect")
        alone = self.home / "alone"
        alone.mkdir()
        for file in ("boxcrane", "boxcrane-vm", "kernel", "ramdisk", "alpine.img"):
            subprocess.run(["/bin/cp", "-c", BOX.with_name(file), alone], check=True)
        self.assertEqual(set(self.pipes(alone / "boxcrane")) - {ours}, {8192})
        (alone / "libboxcrane.dylib").write_bytes(b"not a library\n" * 5000)
        self.assertEqual(set(self.pipes(alone / "boxcrane")) - {ours}, {8192})

    def test_publish_asks_silent_clients(self):
        # macOS can lose the reset of a client. Without keepalive it holds a worker for ever.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       "nc -lk -p 8000 -e cat & until grep -q ':1F40 ' /proc/net/tcp*; do sleep .02; done; echo ready; wait",
                       stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"x")
            self.assertEqual(s.recv(1), b"x")
            self.assertTrue(tcp_options(p.pid)[s.getsockname()[1]] & socket.SO_KEEPALIVE)

    def test_publish_small_writes(self):
        # A server that writes each reply in two pieces must be as fast as one that writes it
        # at once. The second piece used to wait 40 ms or more for a delayed ACK in the guest.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       "echo 'while read n; do echo a; [ $n = 2 ] && echo b; done' >/tmp/s; "
                       "nc -lk -p 8000 -e /bin/sh /tmp/s & "
                       "until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; echo ready; wait",
                       stdout=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 5)[0])
        self.assertEqual(p.stdout.readline(), b"ready\n")
        took = {1: [], 2: []}
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s, s.makefile("rb") as replies:
            for i in range(40):
                pieces = i % 2 + 1
                t0 = time.monotonic()
                s.sendall(b"%d\n" % pieces)
                for piece in (b"a\n", b"b\n")[:pieces]:
                    self.assertEqual(replies.readline(), piece)
                took[pieces].append(time.monotonic() - t0)
        one, two = (statistics.median(took[n]) * 1000 for n in (1, 2))
        self.assertLess(two, one + 20, f"one write {one:.1f} ms, two writes {two:.1f} ms")

    def test_stderr_latency(self):
        p = self.start("-i", "--", "sh", "-c", "echo READY; read x; echo ERR >&2; sleep 0.8",
                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 10)[0])
        self.assertEqual(p.stdout.readline(), b"READY\n")
        # Stay silent long enough that a polling backoff would have stalled stderr.
        time.sleep(0.75)
        t0 = time.monotonic()
        p.stdin.write(b"go\n")
        p.stdin.flush()
        self.assertTrue(select.select([p.stderr], [], [], 5)[0])
        self.assertEqual(p.stderr.readline(), b"ERR\n")
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.1, f"stderr delayed by {elapsed * 1000:.1f} ms")
        p.stdin.close()
        self.assertEqual(p.wait(timeout=5), 0)

    def test_output_before_input(self):
        # cat copies with sendfile(). While that waits for a socket, Linux locks the pipe
        # it copies into, and a line printed there stays until somebody types. No luck
        # needed: the line comes only once cat waits, in sendfile (71) or read (63).
        p = self.start("-i", "--", "sh", "-c",
                       "(until grep -qE '^(71 0x1|63 0x0) ' /proc/$$/syscall; do sleep 0.01; done; echo first) & exec cat",
                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertTrue(select.select([p.stdout], [], [], 10)[0], "the output waits for input")
        self.assertEqual(p.stdout.readline(), b"first\n")
        self.assertEqual(p.communicate(b"second\n", timeout=5), (b"second\n", b""))
        self.assertEqual(p.returncode, 0)

    def test_dropped_stdout_pipe(self):
        # yes | head -n 5: closing stdout must tear down the VM promptly.
        p = self.start("--", "yes", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(5):
            self.assertTrue(select.select([p.stdout], [], [], 5)[0])
            self.assertEqual(p.stdout.readline(), b"y\n")
        p.stdout.close()
        self.assertEqual(p.wait(timeout=5), 141)
        self.assertEqual(p.stderr.read(), b"")

        # dd 200MB | head -c 1024: large binary stream must also exit promptly.
        p2 = self.start("--", "dd", "if=/dev/zero", "bs=1M", "count=200",
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        got = b""
        while len(got) < 1024:
            self.assertTrue(select.select([p2.stdout], [], [], 5)[0])
            chunk = p2.stdout.read(1024 - len(got))
            self.assertTrue(chunk)
            got += chunk
        p2.stdout.close()
        self.assertEqual(p2.wait(timeout=5), 141)

        # Named VM disk must not be overwritten with an unflushed clone on broken pipe.
        self.vm("--name", "pipecheck", "--", "sh", "-c", "echo safe >/root/n")
        p3 = self.start("--name", "pipecheck", "--", "sh", "-c", "echo dirty >/root/n; yes",
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(5):
            self.assertTrue(select.select([p3.stdout], [], [], 5)[0])
            self.assertEqual(p3.stdout.readline(), b"y\n")
        p3.stdout.close()
        self.assertEqual(p3.wait(timeout=5), 141)
        self.assertEqual(self.vm("--name", "pipecheck", "--", "cat", "/root/n").stdout, b"safe\n")
        self.vm("rm", "pipecheck", "--yes")

    def test_all_output_arrives(self):
        """Or the command fails and says why. Output must never be cut without a word."""
        lines = b"".join(b"%d\n" % i for i in range(1, 200001))
        for stream, to in (("stdout", ""), ("stderr", " >&2")):
            with self.subTest("a full pipe that does not block", stream=stream):
                code, data = read_slowly([BOX, "vm", "--", "sh", "-c", "seq 1 200000" + to], stream, stdin=subprocess.DEVNULL, env=self.env)
                self.assertEqual((code, len(data), data == lines), (0, len(lines), True))
            with self.subTest("a full disk", stream=stream), full_disk() as disk, open(disk + "/out", "wb") as f, tempfile.TemporaryFile() as rest:
                out = {"stdout": rest, "stderr": rest, stream: f}
                p = subprocess.run([BOX, "vm", "--", "sh", "-c", "head -c 5000000 /dev/zero" + to], stdin=subprocess.DEVNULL, env=self.env, timeout=20, **out)
                self.assertEqual(p.returncode, 125)
                if stream == "stdout":
                    rest.seek(0)
                    self.assertIn(b"engine: cannot write the output: No space left on device", rest.read())

    def test_disk_is_saved_whatever_happens_to_output(self):
        """The work of a command must not be lost because nobody can read what it says."""
        n = 0
        for program in (f"'{BOX}' vm", f"'{BOX}-vm' --vm"):
            for closed in ("", "2>&-", ">&-", ">&- 2>&-", "<&- >&- 2>&-"):
                with self.subTest(program=program, closed=closed):
                    n += 1
                    script = f"sh -c 'echo {n} >/root/n; echo out; echo err >&2; exit 3' {closed}"
                    for name in ("--name lab", ""):
                        p = subprocess.run(["/bin/bash", "-c", f"{program} {name} -- {script}"], stdin=subprocess.DEVNULL, capture_output=True, env=self.env, timeout=20)
                        self.assertEqual((p.returncode, p.stdout, p.stderr), (3, b"" if ">&-" in closed.replace("2>&-", "") else b"out\n", b"" if "2>&-" in closed else b"err\n"))
                    self.assertEqual(self.vm("--name", "lab", "--", "cat", "/root/n").stdout, b"%d\n" % n)
        for stream, to in (("stdout", ""), ("stderr", " >&2")):
            with self.subTest("a full disk", stream=stream), full_disk() as disk, open(disk + "/out", "wb") as f, tempfile.TemporaryFile() as rest:
                out = {"stdout": rest, "stderr": rest, stream: f}
                script = f"echo {stream} >/root/n; head -c 5000000 /dev/zero{to}; echo end >>/root/n; exit 3"
                p = subprocess.run([BOX, "vm", "--name", "lab", "--", "sh", "-c", script], stdin=subprocess.DEVNULL, env=self.env, timeout=20, **out)
                self.assertEqual(p.returncode, 125)
                self.assertEqual(self.vm("--name", "lab", "--", "cat", "/root/n").stdout, b"%s\nend\n" % stream.encode())
        self.vm("rm", "lab", "--yes")

    def test_full_mac_disk(self):
        """What does not fit on the Mac must not replace the saved disk, and the user is told."""
        write = "echo new >/root/state; dd if=/dev/urandom of=/root/big bs=1M count=200 2>/dev/null; "
        names = "mkdir /root/d; cd /root/d; seq 1000 | xargs touch; sync; sync; "
        for when, left, script in (
            ("in the middle", 80 << 20, write + "sync"),
            ("in the final sync", 80 << 20, write),
            ("for a moment", 80 << 20, write + "sync; echo full; read x; echo more >/root/more; sync"),
            # Names are in the journal. That it failed is known only until somebody asks.
            ("for a moment, and only names are lost", 0, names + "echo full; read x"),
            ("for a moment, and the kernel log is empty", 0, names + "dmesg -c >/dev/null; echo full; read x"),
            ("for a moment, and the kernel log is no text", 0, names + "printf '\\377\\n' >/dev/kmsg; echo full; read x"),
        ):
            with self.subTest(when), full_disk("500m", "APFS") as disk:
                self.env["HOME"] = disk
                saved = Path(disk, "Library/Application Support/boxcrane/vms/lab/root.img")
                saved.parent.mkdir(parents=True)
                copy_disk(BOX.with_name("alpine.img"), saved)
                self.vm("--name", "lab", "--", "sh", "-c", "echo old >/root/state")
                before = saved.stat()
                p = self.start("--name", "lab", "-i", "--", "sh", "-c", "echo up; read x; " + script, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(p.stdout.readline(), b"up\n")
                fill_up(disk, left)
                p.stdin.write(b"\n")
                p.stdin.flush()
                if "for a moment" in when:
                    self.assertEqual(p.stdout.readline(), b"full\n")
                    os.unlink(disk + "/ballast")
                error = p.communicate(b"\n", timeout=30)[1].decode()
                self.assertEqual(p.returncode, 125, error)
                self.assertIn("engine: Linux could not write everything to its disk", error)
                self.assertIn("Nothing that this run wrote was saved. What was saved before is still there", error)
                if "for a moment" not in when:
                    self.assertRegex(error, r"because this Mac's disk is full: only \d+ MB are free")
                    os.unlink(disk + "/ballast")
                after = saved.stat()
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                self.assertEqual(self.vm("--name", "lab", "--", "sh", "-c", "cat /root/state; ls /root").stdout, b"old\nstate\n")

    @unittest.skipIf(int(platform.mac_ver()[0].split(".")[0]) < 27, "macOS 27 lets a program see the memory of its VM")
    def test_publish_through_memory(self):
        self.streams_through_memory(0)

    @unittest.skipIf(int(platform.mac_ver()[0].split(".")[0]) < 27, "macOS 27 lets a program see the memory of its VM")
    def test_publish_through_memory_spares_huge_pages(self):
        # What the user sets aside for a program of their own stays free.
        self.streams_through_memory(3)

    def streams_through_memory(self, aside):
        # Long streams leave the VM socket for a huge page that Linux lends, see wire/ring.blood.
        # If that fails they stay where they are, only slower, so nothing else would notice.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        pages = "/sys/kernel/mm/hugepages/hugepages-2048kB/"
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       f"echo 'read what; [ $what = echo ] && exec cat; cat {pages}nr_hugepages {pages}nr_overcommit_hugepages {pages}free_hugepages' >/tmp/s; "
                       f"echo {aside} >{pages}nr_hugepages; "
                       "nc -lk -p 8000 -e /bin/sh /tmp/s & "
                       "until grep -q ':1F40 ' /proc/net/tcp*; do sleep .02; done; echo ready; wait",
                       stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline(), b"ready\n")

        def state(lent):
            return b"%d\n0\n%d\n" % (aside + lent, aside)

        def lent():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s, s.makefile("rb") as answer:
                s.sendall(b"pages\n")
                return answer.read()

        def echo(size, close_first):
            data = os.urandom(1 << 20) * (size >> 20) + os.urandom(size & 0xFFFFF)
            with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
                def send():
                    s.sendall(b"echo\n" + data)
                    if close_first:
                        s.shutdown(socket.SHUT_WR)
                sender = threading.Thread(target=send)
                sender.start()
                got = bytearray()
                while len(got) < size:
                    got += s.recv(1 << 20) or self.fail(f"the stream ended after {len(got)} of {size} bytes")
                sender.join()
                self.assertTrue(got == data, "the data changed on the way")
                if close_first:
                    self.assertEqual(s.recv(1), b"")

        echo(1000, True)
        # Linux must not offer such pages to anybody else, so the limit is back at 0.
        self.assertEqual(lent(), state(0))
        echo(50_000_003, True)
        self.assertEqual(lent(), state(1))
        # One stream after another uses the same page.
        echo(20_000_001, False)
        echo(20_000_001, True)
        # Two if the end of one was still under way.
        self.assertIn(lent(), (state(1), state(2)))

    def ports_server(self):
        """A VM behind a port that answers "echo" with what follows, and a number with so many bytes. Its process and the port."""
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       # No "yes | head" behind nc: there the "yes" runs on for ever and holds the connection.
                       "yes 0123456789ab | head -c 26000000 >/tmp/m; echo 'read what; [ $what = echo ] && exec cat; "
                       "while [ $what -gt 26000000 ]; do cat /tmp/m; what=$((what - 26000000)); done; head -c $what /tmp/m' >/tmp/s; "
                       "nc -lk -p 8000 -e /bin/sh /tmp/s & until grep -q ':1F40 ' /proc/net/tcp*; do sleep .02; done; echo ready; wait",
                       stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        return p, port

    def download(self, port, size, half_way=lambda: None, held=False):
        """With `held` the first half comes at 1 GB/s at most, as over a network."""
        data = bytearray(size)
        with socket.create_connection(("127.0.0.1", port), timeout=20) as s, memoryview(data) as into:
            s.sendall(b"%d\n" % size)
            got, began = 0, time.monotonic()
            while got < size:
                got += s.recv_into(into[got:got + (1 << 20)]) or self.fail(f"the stream ended after {got} of {size} bytes")
                if half_way and got >= size // 2:
                    half_way()
                    half_way = None
                elif held and half_way:
                    time.sleep(max(0, began + got / 1e9 - time.monotonic()))
            self.assertEqual(s.recv(1), b"", "more than asked for")
        self.assertTrue(data == (b"0123456789ab\n" * (size // 13 + 1))[:size], "the data changed on the way")

    @unittest.skipIf(int(platform.mac_ver()[0].split(".")[0]) < 27, "macOS 27 lets a program see the memory of its VM")
    def test_long_download_steps_ahead(self):
        """macOS keeps the relay of a long download on a fast core only if it has a higher priority than all others.
        Threads of macOS's own pool cannot get one, and only the speed would show that."""
        p, port = self.ports_server()

        def highest():
            time.sleep(.5)  # a thread that has just worked hard stands lower for a moment
            threads = subprocess.run(["ps", "-M", "-p", str(p.pid)], capture_output=True, text=True, check=True).stdout
            return max(map(int, re.findall(r" (\d+)[A-Z] +\d+:\d\d\.\d\d", threads)))

        usual = highest()
        seen = []
        self.download(port, 200_000_000, lambda: seen.append(highest()))
        self.assertEqual(seen, [usual + 2])
        self.assertEqual(highest(), usual)
        # Too short to be worth it, see SETTLED in host/slots.blood. And too slow, see FAST.
        self.download(port, 20_000_000, lambda: seen.append(highest()))
        self.download(port, 200_000_000, lambda: seen.append(highest()), held=True)
        # An upload is slower for it, so it stays where it is, also if it comes back.
        with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
            sender = threading.Thread(target=s.sendall, args=(b"echo\n" + bytes(100_000_000),))
            sender.start()
            left = 100_000_000
            while left:
                left -= len(s.recv(min(left, 1 << 20))) or self.fail("the stream ended")
            sender.join()
            seen.append(highest())
        self.assertEqual(seen, [usual + 2, usual, usual, usual])

    def test_ports_without_new_threads(self):
        """A long download gets a thread of its own. If macOS has none, it stays where it is, and short ones never need one."""
        library, stop = self.home / "threads.dylib", self.home / "no-threads"
        subprocess.run(["/usr/bin/clang", "-dynamiclib", "-x", "c", "-", "-o", library], input=NO_THREADS.encode(), check=True)
        self.env = self.env | {"DYLD_INSERT_LIBRARIES": str(library), "NO_THREADS": str(stop)}
        _, port = self.ports_server()
        self.download(port, 100_000_000)
        stop.touch()
        # More than there are places for clients, see WORKERS in wire/relay.blood.
        for _ in range(70):
            self.download(port, 100)
        self.download(port, 100_000_000)
        stop.unlink()
        self.download(port, 100_000_000)

    def test_failed_flush_is_no_success(self):
        """Nobody may read that something is saved if macOS could not write it to the drive."""
        root, good = self.home / "Library/Application Support/boxcrane/vms", dict(self.env)
        self.vm("--name", "lab", "--", "true")
        # Which flushes fail, in which files, with what, and whether then a copy, its name and a run come to a good end.
        for calls, files, code, copied, named, ran in (
            ("full", "root.img", errno.EIO, True, True, False),
            ("barrier", "root.img", errno.EIO, False, False, True),
            ("barrier", "/copy/root.img", errno.EIO, False, True, True),  # only once it has its name
            ("full barrier", "root.img", errno.ENOTSUP, True, True, True),  # the drive does not know them
            ("full barrier fsync", "root.img", errno.ENOTSUP, False, False, False),
        ):
            with self.subTest(calls=calls, files=files, error=errno.errorcode[code]):
                self.env = good | bad_drive(self.home, code, calls, files)
                for args, fine in ((("clone", "lab", "copy"), copied), (("--name", "lab", "--", "true"), ran)):
                    said = self.vm(*args, code=0 if fine else 125).stderr.decode()
                    if not fine:
                        self.assertRegex(said, "macOS could not write .*root.img to its drive: " + os.strerror(code))
                    self.assertEqual("copy is there, but may not survive a crash" in said, args[0] == "clone" and named and not fine)
                self.assertEqual((root / "copy/root.img").exists(), named)
                self.assertEqual([f.name for f in root.iterdir() if f.name.startswith(".copy-")], [])
                self.env = good
                if named:
                    self.vm("rm", "copy", "--yes")

    def test_saved_files_survive_dead_macos(self):
        """Once Linux was told that they are on the disk, and once a command has ended with 0."""
        disks = "Library/Application Support/boxcrane/vms/lab"
        look = 'seq 1 200000 | cmp - /root/seq && cat /root/state'
        with MortalMac() as mac:
            self.env["HOME"] = str(mac.home)
            (mac.home / disks).mkdir(parents=True)
            copy_disk(BOX.with_name("alpine.img"), mac.home / disks / "root.img")
            self.vm("--name", "lab", "--", "sh", "-c", "echo old >/root/state")
            with open(mac.home / disks / "root.img") as f:
                fcntl.fcntl(f, 51)  # F_FULLFSYNC, so that at least this disk is there
            p = self.start("--name", "lab", "-i", "--", "sh", "-c", "seq 1 200000 >/root/seq; echo new >/root/state; sync; echo synced; read x",
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.assertEqual(p.stdout.readline(), b"synced\n")
            running = mac.die()
            p.communicate(b"\n", timeout=20)
            self.assertEqual(p.returncode, 0)
            ended = mac.die()
            self.vm("clone", "lab", "copy")
            copied = mac.die()
            for when, name, left in (("while it runs", "lab", running), ("after it has ended", "lab", ended), ("after it was copied", "copy", copied)):
                with self.subTest(when), mac.after(left) as home:
                    if left == running:
                        os.replace(home / disks / ".session", home / disks / "root.img")
                    self.env["HOME"] = str(home)
                    self.assertIn(name.encode(), self.vm("list").stdout.split())
                    self.assertEqual(self.vm("--name", name, "--", "sh", "-c", look).stdout, b"new\n")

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
        # nc takes one caller at a time and has a short queue. When that is full, Linux drops callers,
        # who hear so a second later. So each one waits until nc has taken it. Then all send at once.
        def dial():
            s = socket.create_connection(("127.0.0.1", port), timeout=10)
            s.sendall(b"?")
            self.assertEqual(s.recv(1), b"?")
            return s

        idles = [dial() for _ in range(8)]
        try:
            actives = [dial() for _ in range(8)]

            def active_echo(i):
                data = bytes([i + 1]) * 131072
                with actives[i] as s:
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

    def shell(self, *args):
        """A shell on a new terminal, once it is ready."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        p = self.start(*args, stdin=slave, stdout=slave, stderr=slave)
        self.expect(master, b"# ")
        return p, master

    def expect(self, master, word):
        data = bytearray()
        until = time.monotonic() + 5
        while not data.endswith(word):
            self.assertTrue(select.select([master], [], [], max(0, until - time.monotonic()))[0], data[-99:])
            data += os.read(master, 1)
        return bytes(data)

    def answers(self, port):
        for _ in range(3):
            with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
                s.settimeout(2)
                self.assertEqual(s.recv(9), b"hi\n")

    def test_unread_output(self):
        # macOS serves no socket of a VM while one of them is full.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        serve = "nc -lk -p 8000 -e echo hi >/dev/null 2>&1 & until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; "
        for stream in (1, 2):
            p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                           serve + f"echo ready; seq 170000 >&{stream}; echo end >&{3 - stream}; exit 5",
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(p.stdout.readline(), b"ready\n")
            time.sleep(.5)
            self.answers(port)
            full, other = (p.stdout, p.stderr) if stream == 1 else (p.stderr, p.stdout)
            self.assertFalse(select.select([other], [], [], 0)[0], "the command did not wait for its reader")
            self.assertEqual(full.read(), "".join(f"{i}\n" for i in range(1, 170001)).encode())
            self.assertEqual(other.read(), b"end\n")
            self.assertEqual(p.wait(timeout=5), 5)

        # A paused terminal. Ctrl-C must still reach the program.
        p, master = self.shell("--publish", f"{port}:8000")
        os.write(master, serve.encode() + b"echo rea''dy; yes\n")
        self.expect(master, b"ready\r\n")
        time.sleep(.5)
        self.answers(port)
        os.write(master, b"\x03")
        time.sleep(.1)
        os.write(master, b"exit 8\n")
        self.expect(master, b"exit 8\r\n")
        self.assertEqual(p.wait(timeout=5), 8)

    def test_large_paste(self):
        # More than a terminal holds, while the program does not read but prints.
        p, master = self.shell()
        os.write(master, b"stty -echo; echo rea''dy; yes | head -c 60000; cat; exit 8\n")
        self.expect(master, b"ready\r\n")
        lines = b"".join(b"%05d %s\n" % (i, b"x" * 68) for i in range(1000))

        def paste():
            for at in range(0, len(lines), 1000):
                os.write(master, lines[at:at + 1000])
            os.write(master, b"\x04")

        threading.Thread(target=paste, daemon=True).start()
        self.expect(master, b"y\r\n00000 ")
        seen = b"00000 " + self.expect(master, b"00999 " + b"x" * 68 + b"\r\n")
        self.assertEqual(seen.replace(b"\r", b""), lines)
        self.assertEqual(p.wait(timeout=5), 8)

    @unittest.skipUnless(APPLE, "stops Apple's process, which our own VMs do not have")
    def test_late_answer(self):
        # Apple's process answers calls to the VM only after we gave up on them (15 s), as it
        # may when the Mac is overloaded. No byte of that may reach another connection.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        p = self.start("--publish", f"{port}:8000", "--", "sh", "-c",
                       "yes 0123456 | head -c 4000 > /tmp/right; nc -lk -p 8000 -e /bin/cat /tmp/right & "
                       "until grep -q ':1F40 ' /proc/net/tcp*; do sleep 0.02; done; echo ready; wait",
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        host = int(subprocess.check_output(["pgrep", "-f", f"boxcrane-vm --vm --publish {port}:8000"]).split()[0])
        services = subprocess.check_output(["launchctl", "print", f"pid/{host}"], text=True)
        # The service itself is listed too, as process 0. Signals to that hit all our tests.
        apple = int(re.search(r"([1-9]\d*)\s+-\s+com\.apple\.Virtualization\.VirtualMachine\.", services).group(1))
        right = b"0123456\n" * 500
        wrong, whole = [], []
        end = time.monotonic() + 18

        def clients():
            while time.monotonic() < end:
                got = b""
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=17) as s:
                        while chunk := s.recv(65536):
                            got += chunk
                except OSError:
                    pass
                (whole if got == right else wrong if not right.startswith(got) else []).append(got[:16])
                time.sleep(.02)

        threads = [threading.Thread(target=clients) for _ in range(40)]
        os.kill(apple, signal.SIGSTOP)
        try:
            for t in threads:
                t.start()
            time.sleep(15.6)
        finally:
            os.kill(apple, signal.SIGCONT)
        for t in threads:
            t.join()
        self.assertEqual(wrong, [])
        self.assertGreater(len(whole), 40)

    def test_unread_small_input(self):
        # Linux receives into large buffers. A small message must not hold a whole one
        # until the program reads it: these would take about 80 MB.
        p = self.start("-i", "--memory", "512", "--", "sh", "-c",
                       "kb() { sed -n 's/^MemFree: *\\([0-9]*\\).*/\\1/p' /proc/meminfo; }; a=$(kb); echo ready; "
                       "sleep 1; echo $((a - $(kb))); sha256sum", stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        data = os.urandom(240_000)
        for at in range(0, len(data), 200):
            p.stdin.write(data[at:at + 200])
            p.stdin.flush()
            time.sleep(.0001)
        self.assertLess(int(p.stdout.readline()), 16_384)
        p.stdin.close()
        self.assertEqual(p.stdout.read().split()[0].decode(), hashlib.sha256(data).hexdigest())
        self.assertEqual(p.wait(timeout=5), 0)

    def test_network_address(self):
        # Every new MAC takes one of macOS's 253 addresses for an hour.
        show = ("--net", "--memory", "256", "--", "cat", "/sys/class/net/eth0/address")
        first = self.vm(*show).stdout
        self.assertEqual(int(first[:2], 16) & 3, 2, "want a locally administered unicast MAC")
        self.assertEqual(self.vm("--name", "lab", *show).stdout, first)
        held = self.start("--net", "--memory", "256", "--", "sh", "-c",
                          "cat /sys/class/net/eth0/address; sleep 60", stdout=subprocess.PIPE)
        self.assertTrue(select.select([held.stdout], [], [], 10)[0])
        self.assertEqual(held.stdout.readline(), first)
        second = self.vm(*show).stdout
        self.assertNotEqual(second, first)
        held.kill()
        held.wait(timeout=5)
        self.assertEqual(self.vm(*show).stdout, first)

    # Out of memory in a small cgroup, which panics with panic_on_oom=2. Fast.
    PANIC = ("echo 2 >/proc/sys/vm/panic_on_oom; cd /sys/fs/cgroup; echo +memory >cgroup.subtree_control; "
             "mkdir small; echo 4M >small/memory.max; echo $$ >small/cgroup.procs; tail /dev/zero")

    def crash(self, *args):
        t0 = time.monotonic()
        p = self.vm(*args, code=125)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(p.stderr.count(b"\n"), 1, p.stderr)
        return p

    def test_guest_reboot(self):
        # Apple's framework boots the guest again and tells nobody. The host must not wait for ever.
        p = self.crash("--", "sh", "-c", "echo before; busybox reboot -f")
        self.assertEqual(p.stdout, b"before\n")
        self.assertIn(b"Linux restarted", p.stderr)
        # A power-off is not a crash.
        self.assertIn(b"the VM hung up", self.crash("--", "busybox", "poweroff", "-f").stderr)

    def test_guest_panic(self):
        self.vm("--name", "crash", "--", "sh", "-c", "echo safe >/root/n")
        p = self.crash("--name", "crash", "--", "sh", "-c", "echo dirty >/root/n; sync; " + self.PANIC)
        self.assertIn(b"Linux crashed: Out of memory", p.stderr)
        # The disk of a crashed session is thrown away, and the next one starts normally.
        self.assertEqual(self.vm("--name", "crash", "--", "cat", "/root/n").stdout, b"safe\n")
        self.vm("rm", "crash", "--yes")

    def test_console(self):
        # Nothing that a program prints on the console may look like a restart,
        # and more than a pipe holds must not stop the guest.
        p = self.vm("--", "sh", "-c", "for i in 1 2 3; do echo 'boxcrane: boot' >/dev/console; echo R >/dev/console; done; "
                    "echo 'Kernel panic - not syncing: joke' >/dev/console; "
                    "head -c 300000 /dev/zero | tr '\\0' x >/dev/console; echo 'boxcrane: boot' >/dev/console; "
                    "sleep .3; echo fine; exit 5", code=5)
        self.assertEqual((p.stdout, p.stderr), (b"fine\n", b""))

    def test_console_full(self):
        # While the console is full, the only CPU spins and cannot answer the host's
        # question whether it is new. So the host must read on. Freezing it fills the pipe.
        p = self.start("--cpus", "1", "--", "sh", "-c",
                       "echo ready; timeout 2 yes 'boxcrane: boot' >/dev/console; echo fine",
                       stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        for _ in range(30):
            p.send_signal(signal.SIGSTOP)
            time.sleep(.03)
            p.send_signal(signal.SIGCONT)
            time.sleep(.02)
        self.assertEqual(p.wait(timeout=6), 0)
        self.assertEqual(p.stdout.read(), b"fine\n")

    @unittest.skipUnless(os.environ.get("TEST_NET"), "needs a network interface of macOS")
    def test_signals_with_network(self):
        # Our own program first gives macOS its interface back, which takes a moment. It still ends by the
        # signal, and leaves alone what whoever started it wants to be ignored, as nohup does.
        def orphans():
            text = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True)
            return {b.split(":")[0] for b in re.split(r"\n(?=\S)", text) if b.startswith("vmenet") and "status: inactive" in b}

        before = orphans()
        for number, ready in ((signal.SIGTERM, True), (signal.SIGINT, True), (signal.SIGHUP, True), (signal.SIGTERM, False)):
            if APPLE and not ready:
                continue  # Then macOS keeps the interface for ever, see linger().
            p = self.start("--net", "--memory", "256", "--", "sh", "-c", "echo ready; sleep 60", stdout=subprocess.PIPE,
                           preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL) for s in (signal.SIGINT, signal.SIGHUP)])
            if ready:
                self.assertEqual(p.stdout.readline(), b"ready\n")
            else:
                time.sleep(.04)  # macOS is still making the interface.
            t0 = time.monotonic()
            p.send_signal(number)
            time.sleep(.01)
            if p.poll() is None:
                p.send_signal(number)  # An impatient user. That must not cut the way out short.
            self.assertEqual(p.wait(timeout=5), -number)
            self.assertLess(time.monotonic() - t0, 1)

        # With a terminal: while Linux starts it is the same. Later the terminal is put back first.
        for ready in (False, True):
            if APPLE and not ready:
                continue
            master, slave = pty.openpty()
            terminal = termios.tcgetattr(slave)
            p = self.start("--net", "--memory", "256", stdin=slave, stdout=slave, stderr=slave)
            if ready:
                self.expect(master, b"# ")
            else:
                time.sleep(.015)
            p.send_signal(signal.SIGTERM)
            if not APPLE:
                p.send_signal(signal.SIGTERM)
            # It puts the terminal back only once somebody has read its last words.
            end = time.monotonic() + 5
            while p.poll() is None and time.monotonic() < end:
                if select.select([master], [], [], .05)[0]:
                    os.read(master, 8192)
            self.assertIn(p.poll(), (125,) if ready else (125, -signal.SIGTERM))
            self.assertEqual(terminal, termios.tcgetattr(slave))
            os.close(master)
            os.close(slave)

        p = self.start("--net", "--memory", "256", "--", "sh", "-c", "echo ready; sleep .5; echo still here", stdout=subprocess.PIPE,
                       preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.assertEqual(p.stdout.readline(), b"ready\n")
        p.send_signal(signal.SIGHUP)
        self.assertEqual(p.stdout.read(), b"still here\n")
        self.assertEqual(p.wait(timeout=5), 0)
        # An interface of another VM can look like this for a moment too, while it comes or goes.
        for _ in range(30):
            left = orphans() - before
            if not left:
                break
            time.sleep(.1)
        self.assertEqual(left, set())

    @unittest.skipUnless(os.environ.get("TEST_NET"), "set TEST_NET=1 to contact Alpine")
    def test_packages(self):
        self.vm("--name", "dev", "--net", "--", "apk", "add", "--no-cache", "jq")
        self.assertTrue(self.vm("--name", "dev", "--", "jq", "--version").stdout.startswith(b"jq-"))


if __name__ == "__main__":
    main()
