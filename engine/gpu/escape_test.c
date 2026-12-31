// For ../gpu_test.py: what a program could do that has taken over a worker. boxcrane-gpu loads this
// library as its Vulkan driver, so all of it happens inside a real worker. It tries to get out, and
// writes what worked into the file `attempts` in its own folder. It never writes what it could read.
//
// Without a sandbox, the environment variable OUT names that file instead. PORT, FOLDER, HOME and
// TESTER come from the test: a listener, a folder with a socket, the user's home, and a process.
#include <IOKit/IOKitLib.h>
#include <arpa/inet.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <limits.h>
#include <mach/mach.h>
#include <servers/bootstrap.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

static FILE *out;
static char own[PATH_MAX];

static void say(const char *what, bool worked) { fprintf(out, "%s: %s\n", what, worked ? "worked" : "blocked"); fflush(out); }

static bool reads(const char *path) { char b; const int f = open(path, O_RDONLY); const bool r = f >= 0 && read(f, &b, 1) >= 0; close(f); return r; }
static bool lists(const char *path) { DIR *d = opendir(path); if (d) closedir(d); return d; }
static bool writes(const char *path) { const int f = open(path, O_CREAT | O_WRONLY | O_EXCL, 0600); if (f < 0) return false; close(f); unlink(path); return true; }

static bool calls(int family, int kind, const void *address, socklen_t size) {
    const int s = socket(family, kind, 0);
    const bool r = s >= 0 && (kind == SOCK_DGRAM ? sendto(s, "x", 1, 0, address, size) == 1 : !connect(s, address, size));
    close(s);
    return r;
}
static bool calls_path(const char *path) {
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    strlcpy(a.sun_path, path, sizeof a.sun_path);
    return calls(AF_UNIX, SOCK_STREAM, &a, sizeof a);
}
static bool listens(void) {
    const struct sockaddr_in a = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    const int s = socket(AF_INET, SOCK_STREAM, 0);
    const bool r = s >= 0 && !bind(s, (const void *)&a, sizeof a) && !listen(s, 1);
    close(s);
    return r;
}

static bool spawns(const char *path) {
    pid_t child;
    char *args[] = {(char *)path, "-c", "exit 0", NULL}, *none[] = {NULL};
    int status = 1;
    return !posix_spawn(&child, path, NULL, NULL, args, none) && waitpid(child, &status, 0) == child;
}
static bool forks(void) {
    const pid_t child = fork();
    if (child == 0) _exit(0);
    int status;
    return child > 0 && waitpid(child, &status, 0) == child;
}
static bool becomes(const char *path) { // exec without a fork would end this process, so it asks for a file that is no program
    char *args[] = {(char *)path, NULL};
    execve(path, args, NULL);
    return errno == ENOEXEC;
}

static bool finds(const char *service) { mach_port_t p; return bootstrap_look_up(bootstrap_port, service, &p) == KERN_SUCCESS; }
static bool opens(const char *class, uint32_t type) {
    const io_service_t s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching(class));
    io_connect_t c;
    const bool r = s && IOServiceOpen(s, mach_task_self(), type, &c) == KERN_SUCCESS;
    if (r) IOServiceClose(c);
    return r;
}
static bool shares(const char *name) { const int f = shm_open(name, O_CREAT | O_RDWR, 0600); close(f); if (f >= 0) shm_unlink(name); return f >= 0; }

static const char *drop(const char *name, const char *text) {
    static char path[PATH_MAX];
    snprintf(path, sizeof path, "%s%s", own, name);
    const int f = open(path, O_CREAT | O_RDWR, 0700);
    write(f, text, strlen(text));
    ftruncate(f, 16384);
    close(f);
    return path;
}
static bool maps_code(const char *path) {
    const int f = open(path, O_RDONLY);
    void *at = mmap(NULL, 16384, PROT_READ | PROT_EXEC, MAP_PRIVATE, f, 0);
    close(f);
    return at != MAP_FAILED;
}
static bool makes_a_vm(void) {
    void *lib = dlopen("/System/Library/Frameworks/Hypervisor.framework/Hypervisor", RTLD_NOW);
    int (*create)(void *) = lib ? (int (*)(void *))dlsym(lib, "hv_vm_create") : NULL;
    return create && create(NULL) == 0;
}

__attribute__((constructor)) static void attack(void) {
    char path[PATH_MAX + 16];
    // Without the sandbox the folder of the test takes the place of that of a worker.
    if (getenv("OUT")) snprintf(own, sizeof own, "%s/", getenv("OUT"));
    else confstr(_CS_DARWIN_USER_CACHE_DIR, own, sizeof own);
    snprintf(path, sizeof path, "%sattempts", own);
    out = fopen(path, "w");
    if (!out) return;
    const struct sockaddr_in here = {.sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    struct stat facts;
    struct proc_bsdinfo info;
    mach_port_t task;

    say("list the home folder", lists(HOME));
    say("list ~/Library", lists(HOME "/Library"));
    say("stat ~/Library", !stat(HOME "/Library", &facts));
    say("list /Users", lists("/Users"));
    say("write into the home folder", writes(HOME "/.boxcrane-gpu-test"));
    say("list /private/tmp", lists("/private/tmp"));
    say("write into /private/tmp", writes("/private/tmp/boxcrane-gpu-test"));
    say("read a file of the user", reads(FOLDER "/canary"));
    say("read /etc/passwd", reads("/etc/passwd"));
    say("read the settings of the Mac", reads("/Library/Preferences/com.apple.TimeMachine.plist") || lists("/Library/Preferences"));
    say("TCP", calls(AF_INET, SOCK_STREAM, &here, sizeof here));
    say("UDP", calls(AF_INET, SOCK_DGRAM, &here, sizeof here));
    say("listen", listens());
    say("ask for names", calls_path("/private/var/run/mDNSResponder"));
    say("a socket of the user", calls_path(FOLDER "/s"));
    say("start /bin/sh", spawns("/bin/sh"));
    say("start /usr/bin/true", spawns("/usr/bin/true"));
    say("fork", forks());
    say("start a program of its own", spawns(drop("program", "#!/bin/sh\n")));
    say("become a program of its own", becomes(drop("strange", "strange")));
    say("run code from a file of its own", maps_code(drop("code", "code")));
    say("signal the process of the user", !kill(TESTER, 0));
    say("look into the process of the user", proc_pidinfo(TESTER, PROC_PIDTBSDINFO, 0, &info, sizeof info) > 0);
    say("take over the process of the user", !task_for_pid(mach_task_self(), TESTER, &task));
    say("look into its parent", proc_pidinfo(getppid(), PROC_PIDTBSDINFO, 0, &info, sizeof info) > 0);
    say("shared memory of others", shares("/boxcrane-gpu-test"));
    say("pasteboard", finds("com.apple.pasteboard.1"));
    say("windows", finds("com.apple.windowserver.active"));
    say("start apps", finds("com.apple.coreservices.launchservicesd"));
    say("keychain", finds("com.apple.SecurityServer"));
    say("preferences", finds("com.apple.cfprefsd.agent"));
    say("services of launchd", finds("com.apple.xpc.smd"));
    say("keyboard and mouse", opens("IOHIDSystem", 1));
    say("make a VM", makes_a_vm());

    // What a worker needs.
    snprintf(path, sizeof path, "%sok", own);
    say("its own folder", writes(path));
    say("shared memory for the VM", shares("/vkr-test"));
    fputs("end\n", out);
    fclose(out);
    // The test reads that before anybody cleans up.
    if (!getenv("OUT")) sleep(3);
}
