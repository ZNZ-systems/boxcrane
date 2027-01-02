// write(2) that gives up waiting, so that a full pipe cannot hold up a deadline.
//
// The flags of the descriptor stay as they are, because other processes may share them.
// Instead a second thread sends the writing one a signal that ends the wait.
#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

// Ignored without a handler, so that a late one does no harm.
#define NUDGE SIGURG
// The signal can come just before write(2) begins. Then the next one ends the wait.
#define AGAIN_MS 5

struct guard {
    pthread_mutex_t lock;
    pthread_t watcher, writer;
    int writing;
    int stop[2];
    struct sigaction before;
    int bell;
    int tick_ms;
    uint64_t deadline; // 0 for none
};

static uint64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

static void nudged(int sig) { (void)sig; }

static void *watch(void *arg) {
    struct guard *g = arg;
    struct pollfd p[2] = {{g->stop[0], POLLIN, 0}, {g->bell, POLLIN, 0}};
    int over = 0;
    for (;;) {
        int ms = over ? AGAIN_MS : g->tick_ms > 0 ? g->tick_ms : -1;
        if (!over && g->deadline) {
            uint64_t now = now_ms();
            uint64_t left = g->deadline > now ? g->deadline - now : 0;
            if (left > INT_MAX) left = INT_MAX;
            if (ms < 0 || (int)left < ms) ms = (int)left;
        }
        int n = poll(p, 2, ms);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || p[0].revents) return NULL;
        if (p[1].revents || (g->deadline && now_ms() >= g->deadline)) {
            over = 1;
            p[1].fd = -1;
        }
        pthread_mutex_lock(&g->lock);
        if (g->writing) pthread_kill(g->writer, NUDGE);
        pthread_mutex_unlock(&g->lock);
    }
}

// Writes through this guard give up after `limit_ms` (0: never), once `bell` can be read
// (-1: none), and every `tick_ms` (0: never). Answers 0 if there is no thread for that.
// One guard at a time in a process.
uint64_t boxcrane_guard_begin(uint64_t limit_ms, int bell, int tick_ms) {
    struct guard *g = calloc(1, sizeof *g);
    if (!g) return 0;
    if (pthread_mutex_init(&g->lock, NULL) != 0) {
        free(g);
        return 0;
    }
    // A closed pipe is an error for the caller and not the end of this process.
    signal(SIGPIPE, SIG_IGN);
    g->bell = bell;
    g->tick_ms = tick_ms;
    // A little later, so that whoever asked finds the time over too.
    if (limit_ms && limit_ms < UINT64_MAX / 2) g->deadline = now_ms() + limit_ms + 2;
    struct sigaction act;
    memset(&act, 0, sizeof act);
    act.sa_handler = nudged; // without SA_RESTART
    sigemptyset(&act.sa_mask);
    if (pipe(g->stop) == 0) {
        fcntl(g->stop[0], F_SETFD, FD_CLOEXEC);
        fcntl(g->stop[1], F_SETFD, FD_CLOEXEC);
        if (sigaction(NUDGE, &act, &g->before) == 0) {
            if (pthread_create(&g->watcher, NULL, watch, g) == 0) return (uint64_t)(uintptr_t)g;
            sigaction(NUDGE, &g->before, NULL);
        }
        close(g->stop[0]);
        close(g->stop[1]);
    }
    pthread_mutex_destroy(&g->lock);
    free(g);
    return 0;
}

static void writing(struct guard *g, int on) {
    pthread_mutex_lock(&g->lock);
    g->writer = pthread_self();
    g->writing = on;
    pthread_mutex_unlock(&g->lock);
}

// write(2), answering -errno on failure and -EINTR when it gave up waiting.
int64_t boxcrane_guard_write(uint64_t guard, int fd, const void *buf, size_t len) {
    struct guard *g = (struct guard *)(uintptr_t)guard;
    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, NUDGE);
    pthread_sigmask(SIG_UNBLOCK, &set, NULL);
    writing(g, 1);
    ssize_t n = write(fd, buf, len);
    int err = errno;
    writing(g, 0);
    return n < 0 ? -(int64_t)err : (int64_t)n;
}

void boxcrane_guard_end(uint64_t guard) {
    struct guard *g = (struct guard *)(uintptr_t)guard;
    // A byte, so that this also works should a child have inherited the pipe.
    while (write(g->stop[1], "", 1) < 0 && errno == EINTR) {}
    pthread_join(g->watcher, NULL);
    sigaction(NUDGE, &g->before, NULL);
    close(g->stop[0]);
    close(g->stop[1]);
    pthread_mutex_destroy(&g->lock);
    free(g);
}

// Puts `len` bytes, fewer than a pipe holds, into a new pipe whose reading end is descriptor 3 and
// stays open across exec. 0, or -1.
int boxcrane_guard_hand(const unsigned char *data, size_t len) {
    int p[2];
    if (len > 8192 || pipe(p) != 0) return -1;
    ssize_t n = len ? write(p[1], data, len) : 0;
    close(p[1]);
    if (n != (ssize_t)len) { close(p[0]); return -1; }
    if (p[0] != 3) {
        if (dup2(p[0], 3) < 0) { close(p[0]); return -1; }
        close(p[0]);
    }
    return fcntl(3, F_SETFD, 0);
}
