// Measures the costs on this Mac that no sandbox can avoid. Medians.
//   clang -O2 -framework Hypervisor floor.c -o floor
//   codesign -s - -f --entitlements ../../engine/host/engine.entitlements floor
//   ./floor [PAUSE_SECONDS]
#include <Hypervisor/Hypervisor.h>
#include <fcntl.h>
#include <libproc.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/clonefile.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;
static double now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e3; }
static double pause_s;
static int cmp(const void *a, const void *b) { double x = *(double *)a, y = *(double *)b; return x < y ? -1 : x > y; }
#define N 15
static int n = N;
#define MEASURE(name, setup, body, after) do { \
    double v[N]; \
    for (int i = -1; i < n; i++) { setup; if (pause_s) usleep(pause_s * 1e6); double t0 = now(); body; if (i >= 0) v[i] = now() - t0; after; } \
    qsort(v, n, sizeof v[0], cmp); printf("%-40s %10.1f us\n", name, v[n / 2]); fflush(stdout); } while (0)

// A chain of dependent additions: one cycle each.
static void spin(long n) { __asm__ volatile("1: subs %0, %0, #1\n b.ne 1b" : "+r"(n)); }
static uint64_t cycles(void) { struct rusage_info_v4 r; proc_pid_rusage(getpid(), RUSAGE_INFO_V4, (rusage_info_t *)&r); return r.ri_cycles; }

static void spawn(char *prog) { pid_t pid; int st; char *args[] = {prog, 0}; posix_spawn(&pid, prog, 0, 0, args, environ); waitpid(pid, &st, 0); }

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "exit")) return 0;
    pause_s = argc > 1 ? atof(argv[1]) : 0;
    if (pause_s) n = 7;

    MEASURE("spawn /usr/bin/true", , spawn("/usr/bin/true"), );
    { pid_t pid; int st; char *args[] = {argv[0], "exit", 0};
      MEASURE("spawn this program (Hypervisor linked)", , posix_spawn(&pid, argv[0], 0, 0, args, environ); waitpid(pid, &st, 0), ); }

    uint64_t c0, c1; double ghz[N]; int k = 0;
    MEASURE("2,000,000 dependent additions", c0 = cycles(), spin(2000000), c1 = cycles(); if (i >= 0) ghz[k++] = (c1 - c0) / v[i] / 1e3);
    qsort(ghz, n, sizeof ghz[0], cmp); printf("%-40s %10.2f GHz\n", "clock during those additions", ghz[n / 2]);

    MEASURE("hv_vm_create", , hv_vm_create(0), hv_vm_destroy());
    MEASURE("hv_vm_destroy", hv_vm_create(0), hv_vm_destroy(), );
    hv_gic_config_t g = hv_gic_config_create();
    hv_gic_config_set_distributor_base(g, 0x10000000); hv_gic_config_set_redistributor_base(g, 0x10010000);
    hv_vcpu_t cpu; hv_vcpu_exit_t *ex;
    MEASURE("VM with GIC and one vCPU", , hv_vm_create(0); if (hv_gic_create(g) || hv_vcpu_create(&cpu, &ex, 0)) { fprintf(stderr, "no GIC\n"); return 1; }, hv_vcpu_destroy(cpu); hv_vm_destroy());

    hv_vm_create(0);
    size_t size = 64 << 20; uint32_t *mem = mmap(0, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    mem[0] = 0xd4000002; mem[1] = 0x17ffffff; // hvc #0; b .
    hv_vm_map(mem, 0x40000000, size, HV_MEMORY_READ | HV_MEMORY_WRITE | HV_MEMORY_EXEC);
    MEASURE("hv_vcpu_create", , hv_vcpu_create(&cpu, &ex, 0), hv_vcpu_destroy(cpu));
    hv_vcpu_create(&cpu, &ex, 0);
    hv_vcpu_set_reg(cpu, HV_REG_PC, 0x40000000); hv_vcpu_set_reg(cpu, HV_REG_CPSR, 0x3c5);
    hv_vcpu_run(cpu);
    MEASURE("1000 vCPU exits and entries", , for (int j = 0; j < 1000; j++) hv_vcpu_run(cpu), );
    hv_vcpu_destroy(cpu); hv_vm_destroy();

    int s[2]; socketpair(AF_UNIX, SOCK_STREAM, 0, s); char c = 0;
    if (!fork()) { close(s[0]); while (read(s[1], &c, 1) == 1) write(s[1], &c, 1); _exit(0); }
    close(s[1]);
    MEASURE("unix socket round trip", , write(s[0], &c, 1); read(s[0], &c, 1), );
    MEASURE("1000 unix socket round trips", , for (int j = 0; j < 1000; j++) { write(s[0], &c, 1); read(s[0], &c, 1); }, );
    close(s[0]);

    char path[] = "/tmp/floorXXXXXX"; int fd = mkstemp(path); char copy[64]; snprintf(copy, 64, "%s.c", path);
    size_t big = 256 << 20; char *a = malloc(big), *b = malloc(big); memset(a, 1, big); memset(b, 2, big);
    double t = now(); memcpy(b, a, big); __asm__ volatile("" : : "r"(b) : "memory");
    printf("%-40s %10.1f GB/s\n", "memcpy, one core", big / (now() - t) / 1e3);
    t = now(); char *fresh = mmap(0, big, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    for (size_t o = 0; o < big; o += 16384) fresh[o] = 1;
    printf("%-40s %10.2f us\n", "first touch of a 16 KiB page", (now() - t) / (big / 16384));
    t = now(); write(fd, b, big); printf("%-40s %10.1f GB/s\n", "write to page cache", big / (now() - t) / 1e3);
    t = now(); fcntl(fd, F_FULLFSYNC); printf("%-40s %10.1f GB/s\n", "flush 256 MiB to the SSD", big / (now() - t) / 1e3);
    MEASURE("clonefile 256 MiB", , clonefile(path, copy, 0), unlink(copy));
    MEASURE("unlink a written clone", clonefile(path, copy, 0); { int f = open(copy, O_RDWR); pwrite(f, a, 4096, 0); close(f); }, unlink(copy), );
    MEASURE("F_BARRIERFSYNC", pwrite(fd, a, 4096, 0), fcntl(fd, F_BARRIERFSYNC), );
    MEASURE("F_FULLFSYNC", pwrite(fd, a, 4096, 0), fcntl(fd, F_FULLFSYNC), );
    unlink(path);
    return 0;
}
