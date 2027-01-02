// Enters a sandbox of macOS, and watches for the end of another process.
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>

// Not in a public header. Chromium and WebKit rely on it.
extern int sandbox_init_with_parameters(const char *profile, uint64_t flags, const char *const parameters[], char **error);

static int beside(char *out, const char *dir, const char *name) {
    return snprintf(out, PATH_MAX, "%s/%s", dir, name) < PATH_MAX;
}

// `dir` is the folder of the VM, `way` the socket in it that leads to the proxy.
// 0, or -1 with the reason on standard error.
int boxcrane_confine(const char *profile, const char *dir, const char *way) {
    char real[PATH_MAX], disk[PATH_MAX], out[PATH_MAX], claims[PATH_MAX + 16], above[PATH_MAX];
    if (!realpath(dir, real) || !beside(disk, real, "root.img") || !beside(out, real, way)) return -1;
    strcpy(above, real);
    for (int i = 0; i < 2; i++) {
        char *slash = strrchr(above, '/');
        if (!slash) return -1;
        *slash = 0;
    }
    snprintf(claims, sizeof claims, "%s/published", above);
    const char *const parameters[] = {"DIR", real, "DISK", disk, "WAY", out, "CLAIMS", claims, NULL};
    char *error = NULL;
    if (sandbox_init_with_parameters(profile, 0, parameters, &error) != 0) {
        fprintf(stderr, "engine: cannot confine the VM process: %s\n", error ? error : "unknown");
        return -1;
    }
    return 0;
}

// A descriptor that can be read once process `pid` has ended, or, with `owner`, once standard
// input has. -1 if the process is gone already.
int boxcrane_watch_exit(int pid, int owner) {
    int kq = kqueue();
    if (kq < 0) return -1;
    struct kevent e[2];
    EV_SET(&e[0], pid, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT, 0, NULL);
    EV_SET(&e[1], 0, EVFILT_READ, EV_ADD | EV_ONESHOT, 0, 0, NULL);
    if (kevent(kq, e, owner ? 2 : 1, NULL, 0, NULL) != 0) { close(kq); return -1; }
    return kq;
}

// ---- Calls of a guest in a VM of Apple's ----
#include <fcntl.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdbool.h>

static int apple_calls = -1, apple_seats = -1;

static bool apple_accept(id self, SEL cmd, id listener, id connection, id device) {
    (void)self; (void)cmd; (void)listener; (void)device;
    char seat;
    if (read(apple_seats, &seat, 1) != 1) return false;
    int fd = ((int (*)(id, SEL))objc_msgSend)(connection, sel_registerName("fileDescriptor"));
    // The connection closes its own descriptor when it goes.
    int mine = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    if (mine >= 0 && write(apple_calls, &mine, sizeof mine) == sizeof mine) return true;
    if (mine >= 0) close(mine);
    return false;
}

// Listens at `port` of a VZVirtioSocketDevice, on the queue of its VM. Each call arrives as a
// descriptor in the pipe `calls`, if the pipe `seats` has a byte for it.
int boxcrane_apple_listen(uint64_t device, uint32_t port, int calls, int seats) {
    apple_calls = calls;
    apple_seats = seats;
    Class kind = objc_allocateClassPair(objc_getClass("NSObject"), "BoxcraneCalls", 0);
    if (!kind) return -1;
    class_addMethod(kind, sel_registerName("listener:shouldAcceptNewConnection:fromSocketDevice:"), (IMP)apple_accept, "B@:@@@");
    Protocol *p = objc_getProtocol("VZVirtioSocketListenerDelegate");
    if (p) class_addProtocol(kind, p);
    objc_registerClassPair(kind);
    id delegate = ((id (*)(id, SEL))objc_msgSend)((id)kind, sel_registerName("new"));
    id listener = ((id (*)(id, SEL))objc_msgSend)((id)objc_getClass("VZVirtioSocketListener"), sel_registerName("new"));
    if (!delegate || !listener) return -1;
    ((void (*)(id, SEL, id))objc_msgSend)(listener, sel_registerName("setDelegate:"), delegate);
    ((void (*)(id, SEL, id, uint32_t))objc_msgSend)((id)(uintptr_t)device, sel_registerName("setSocketListener:forPort:"), listener, port);
    return 0;
}

// Gives the file `from` the name `to`, unless something has that name already. 0, 1 if `to` is
// taken, -1 otherwise.
int boxcrane_publish(const char *from, const char *to) {
    if (renamex_np(from, to, RENAME_EXCL) == 0) return 0;
    if (errno == EEXIST) return 1;
    if (errno != ENOTSUP) return -1;
    // Some file systems know only hard links for this.
    if (link(from, to) != 0) return errno == EEXIST ? 1 : -1;
    unlink(from);
    return 0;
}
