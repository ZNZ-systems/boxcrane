/* One stream of data through a forwarded port or a pipe, every byte checked.
 *
 *   stream serve [ADDRESS:]PORT          the far end, on 127.0.0.1 unless told otherwise
 *   stream get HOST:PORT BYTES [PID...]  the server sends, we receive ("down")
 *   stream put HOST:PORT BYTES [PID...]  we send, the server receives ("up")
 *   stream echo HOST:PORT COUNT          round trips of 64 bytes on one connection
 *   stream gen BYTES | ... | stream sink BYTES    the same data through pipes
 *   stream cpu [PID...]                  CPU seconds so far: whole machine, then each process
 *
 * The clock runs from before the request until the last byte has arrived AND has been
 * compared, so the check is inside the timed part. For "up" the server compares and its
 * answer stops the clock. Prints one JSON line.
 *
 * Data: a pseudo-random block whose length is a prime number, repeated. Lost, repeated,
 * moved or changed bytes do not match any more. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <libproc.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#endif

#define BLOCK 1048573u /* prime */
#define IO (256u << 10)
#define NONE UINT64_MAX

static unsigned char *block;
static unsigned char in[IO];

static void die(const char *what) { fprintf(stderr, "stream: %s: %s\n", what, strerror(errno)); exit(1); }

static void make_block(void) {
    uint64_t x = 0x9e3779b97f4a7c15u;
    if (!(block = malloc(BLOCK + IO))) die("memory");
    for (size_t i = 0; i < BLOCK; i++) { x ^= x << 13; x ^= x >> 7; x ^= x << 17; block[i] = (unsigned char)(x >> 32); }
    memcpy(block + BLOCK, block, IO);
}

/* Whole buffers at a time, which the compiler turns into vector code. */
static int same(const unsigned char *a, const unsigned char *b, size_t n) {
    uint64_t d = 0; size_t i = 0;
    for (; i + 8 <= n; i += 8) { uint64_t x, y; memcpy(&x, a + i, 8); memcpy(&y, b + i, 8); d |= x ^ y; }
    for (; i < n; i++) d |= a[i] ^ b[i];
    return d == 0;
}

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }

/* Sends n bytes of the data. */
static int fill(int fd, uint64_t n) {
    for (uint64_t at = 0; at < n;) {
        size_t want = n - at < IO ? n - at : IO; ssize_t k = write(fd, block + at % BLOCK, want);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        at += k;
    }
    return 0;
}

/* Receives n bytes. Answers where the first wrong one was, or NONE. Fewer bytes are an error. */
static int drain(int fd, uint64_t n, uint64_t *wrong) {
    *wrong = NONE;
    for (uint64_t at = 0; at < n;) {
        ssize_t k = read(fd, in, n - at < IO ? n - at : IO);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        if (*wrong == NONE && !same(in, block + at % BLOCK, k)) *wrong = at;
        at += k;
    }
    return 0;
}

static int all(int fd, void *p, size_t n, int out) {
    for (size_t at = 0; at < n;) {
        ssize_t k = out ? write(fd, (char *)p + at, n - at) : read(fd, (char *)p + at, n - at);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        at += k;
    }
    return 0;
}

/* What the client asks for: G, P or E, and a number of bytes. */
struct request { uint64_t kind, bytes; };

static void nodelay(int fd) { int one = 1; setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one); }

static struct sockaddr_in address(const char *text) {
    char host[256] = "127.0.0.1"; const char *colon = strrchr(text, ':'), *port = colon ? colon + 1 : text;
    if (colon) snprintf(host, sizeof host, "%.*s", (int)(colon - text), text);
    struct addrinfo hint = { .ai_family = AF_INET, .ai_socktype = SOCK_STREAM }, *found;
    if (getaddrinfo(host, port, &hint, &found)) { fprintf(stderr, "stream: cannot find %s\n", text); exit(1); }
    struct sockaddr_in a = *(struct sockaddr_in *)found->ai_addr; freeaddrinfo(found); return a;
}

static void answer(int fd) {
    struct request q; nodelay(fd);
    while (all(fd, &q, sizeof q, 0) == 0) {
        if (q.kind == 'G') { if (fill(fd, q.bytes)) return; }
        else if (q.kind == 'P') { uint64_t wrong; if (drain(fd, q.bytes, &wrong) || all(fd, &wrong, sizeof wrong, 1)) return; }
        else if (q.kind == 'E' && q.bytes <= IO) { while (all(fd, in, q.bytes, 0) == 0 && all(fd, in, q.bytes, 1) == 0) {} return; }
        else return;
    }
}

static int serve(const char *where) {
    struct sockaddr_in a = address(where); int one = 1, s = socket(AF_INET, SOCK_STREAM, 0);
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one); signal(SIGCHLD, SIG_IGN);
    if (bind(s, (struct sockaddr *)&a, sizeof a) || listen(s, 128)) die(where);
    puts("ready"); fflush(stdout);
    for (;;) {
        int c = accept(s, 0, 0);
        if (c < 0) continue;
        if (fork() == 0) { close(s); answer(c); _exit(0); }
        close(c);
    }
}

static int dial(const char *where) {
    struct sockaddr_in a = address(where); int s = socket(AF_INET, SOCK_STREAM, 0);
    if (connect(s, (struct sockaddr *)&a, sizeof a)) die(where);
    nodelay(s); return s;
}

/* CPU seconds of one process, or of the whole machine for pid 0. -1 if unknown. Inside
 * containers and VMs on Linux, /proc shows what that kernel sees. */
static double cpu(int pid) {
#ifdef __APPLE__
    if (pid == 0) {
        /* Per core, because macOS answers host_statistics only ten times a second. */
        natural_t cores; processor_cpu_load_info_t l; mach_msg_type_number_t n; double sum = 0;
        if (host_processor_info(mach_host_self(), PROCESSOR_CPU_LOAD_INFO, &cores, (processor_info_array_t *)&l, &n)) return -1;
        for (natural_t i = 0; i < cores; i++) sum += (double)l[i].cpu_ticks[CPU_STATE_USER] + l[i].cpu_ticks[CPU_STATE_SYSTEM] + l[i].cpu_ticks[CPU_STATE_NICE];
        vm_deallocate(mach_task_self(), (vm_address_t)l, n * sizeof(integer_t)); return sum / sysconf(_SC_CLK_TCK);
    }
    struct rusage_info_v2 u; mach_timebase_info_data_t b; mach_timebase_info(&b);
    if (proc_pid_rusage(pid, RUSAGE_INFO_V2, (rusage_info_t *)&u)) return -1;
    return (double)(u.ri_user_time + u.ri_system_time) * b.numer / b.denom / 1e9;
#else
    char path[64], text[4096]; snprintf(path, sizeof path, pid ? "/proc/%d/stat" : "/proc/stat", pid);
    FILE *f = fopen(path, "r"); if (!f) return -1;
    size_t n = fread(text, 1, sizeof text - 1, f); fclose(f); text[n] = 0;
    double hz = sysconf(_SC_CLK_TCK); unsigned long long v[8];
    if (pid == 0) { if (sscanf(text, "cpu %llu %llu %llu %llu %llu %llu %llu %llu", v, v + 1, v + 2, v + 3, v + 4, v + 5, v + 6, v + 7) != 8) return -1; return (v[0] + v[1] + v[2] + v[5] + v[6] + v[7]) / hz; }
    char *end = strrchr(text, ')'); if (!end || sscanf(end + 2, "%*c %*d %*d %*d %*d %*d %*u %*u %*u %*u %*u %llu %llu", v, v + 1) != 2) return -1;
    return (v[0] + v[1]) / hz;
#endif
}

static double own_cpu(void) { struct rusage u; getrusage(RUSAGE_SELF, &u); return u.ru_utime.tv_sec + u.ru_stime.tv_sec + (u.ru_utime.tv_usec + u.ru_stime.tv_usec) / 1e6; }

static int transfer(int get, const char *where, uint64_t n, int pids, char **pid) {
    double before[16], machine; uint64_t wrong = NONE; int s = dial(where); struct request q = { get ? 'G' : 'P', n };
    if (pids > 16) pids = 16;
    for (int i = 0; i < pids; i++) before[i] = cpu(atoi(pid[i]));
    machine = cpu(0); double own = own_cpu(), t = now();
    if (all(s, &q, sizeof q, 1)) die("request");
    if (get ? drain(s, n, &wrong) : (fill(s, n) || all(s, &wrong, sizeof wrong, 0))) die("the stream ended early");
    t = now() - t; own = own_cpu() - own; machine = cpu(0) - machine;
    printf("{\"bytes\":%llu,\"seconds\":%.6f,\"MBps\":%.1f,\"intact\":%s,\"cpu_machine\":%.3f,\"cpu_client\":%.3f,\"cpu\":[", (unsigned long long)n, t, n / 1e6 / t, wrong == NONE ? "true" : "false", machine, own);
    for (int i = 0; i < pids; i++) printf("%s%.3f", i ? "," : "", cpu(atoi(pid[i])) - before[i]);
    puts("]}"); return wrong != NONE;
}

static int order(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return (x > y) - (x < y); }

static int echo(const char *where, int count) {
    int s = dial(where); struct request q = { 'E', 64 }; double *t = malloc(count * sizeof *t);
    if (all(s, &q, sizeof q, 1)) die("request");
    for (int i = 0; i < count; i++) {
        double a = now();
        if (all(s, block + i, 64, 1) || all(s, in, 64, 0)) die("echo");
        t[i] = (now() - a) * 1e6;
        if (!same(in, block + i, 64)) { fprintf(stderr, "stream: the echo differs\n"); return 1; }
    }
    qsort(t, count, sizeof *t, order);
    printf("{\"count\":%d,\"p50_us\":%.1f,\"p95_us\":%.1f,\"max_us\":%.1f}\n", count, t[count / 2], t[count * 95 / 100], t[count - 1]); return 0;
}

int main(int argc, char **argv) {
    const char *what = argc > 1 ? argv[1] : ""; uint64_t n = argc > 2 ? strtoull(argv[argc > 3 ? 3 : 2], 0, 10) : 0;
    signal(SIGPIPE, SIG_IGN); make_block();
    if (!strcmp(what, "cpu")) { printf("%.3f", cpu(0)); for (int i = 2; i < argc; i++) printf(" %.3f", cpu(atoi(argv[i]))); puts(""); return 0; }
    if (!strcmp(what, "serve") && argc == 3) return serve(argv[2]);
    if (!strcmp(what, "gen") && argc == 3) { if (fill(1, n)) die("gen"); return 0; }
    if (!strcmp(what, "sink") && argc == 3) {
        uint64_t wrong; if (drain(0, n, &wrong)) die("the stream ended early");
        int intact = wrong == NONE && read(0, in, 1) == 0; printf("{\"bytes\":%llu,\"intact\":%s}\n", (unsigned long long)n, intact ? "true" : "false"); return !intact;
    }
    if ((!strcmp(what, "get") || !strcmp(what, "put")) && argc >= 4) return transfer(what[0] == 'g', argv[2], n, argc - 4, argv + 4);
    if (!strcmp(what, "echo") && argc == 4 && n) return echo(argv[2], (int)n);
    fprintf(stderr, "usage: see the start of stream.c\n"); return 2;
}
