// What the egress proxy needs from macOS: TLS through Network.framework, as a stream that one
// thread reads and writes, and the networks of this Mac.
#include <Network/Network.h>
#include <Security/Security.h>
#include <arpa/inet.h>
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <net/route.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

struct tls {
    nw_connection_t conn;
    dispatch_queue_t queue;
    dispatch_semaphore_t ready, sent, gone;
    int bell[2]; // a byte for each receive that has finished
    int state;   // 1 ready, -1 failed
    int told, waiting;
    dispatch_data_t data;
    size_t at;
    int ended, failed, send_failed;
    char *host;
    SecCertificateRef root;
};

static dispatch_time_t after(int ms) { return dispatch_time(DISPATCH_TIME_NOW, (int64_t)ms * NSEC_PER_MSEC); }

void egress_tls_close(uint64_t handle);

static int fill(struct sockaddr_storage *ss, const uint8_t *ip, size_t n, uint16_t port) {
    memset(ss, 0, sizeof *ss);
    if (n == 4) {
        struct sockaddr_in *a = (struct sockaddr_in *)ss;
        a->sin_len = sizeof *a;
        a->sin_family = AF_INET;
        a->sin_port = htons(port);
        memcpy(&a->sin_addr, ip, 4);
        return 0;
    }
    if (n == 16) {
        struct sockaddr_in6 *a = (struct sockaddr_in6 *)ss;
        a->sin6_len = sizeof *a;
        a->sin6_family = AF_INET6;
        a->sin6_port = htons(port);
        memcpy(&a->sin6_addr, ip, 16);
        return 0;
    }
    return -1;
}

static void drop(struct tls *t) {
    free(t->host);
    if (t->root) CFRelease(t->root);
    if (t->bell[0] >= 0) { close(t->bell[0]); close(t->bell[1]); }
    dispatch_release(t->queue);
    dispatch_release(t->ready); dispatch_release(t->sent); dispatch_release(t->gone);
    free(t);
}

// Connects to exactly this address and checks that its certificate is one for `name`.
// `anchor`, if given, is the only authority (DER) to trust. 0 if that fails.
uint64_t egress_tls_open(const uint8_t *ip, size_t n, uint16_t port, const char *name, const uint8_t *anchor, size_t anchor_len, int ms) {
    struct sockaddr_storage ss;
    if (fill(&ss, ip, n, port)) return 0;
    struct tls *t = calloc(1, sizeof *t);
    if (!t) return 0;
    t->queue = dispatch_queue_create("boxcrane.tls", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0));
    t->ready = dispatch_semaphore_create(0);
    t->sent = dispatch_semaphore_create(0);
    t->gone = dispatch_semaphore_create(0);
    t->host = strdup(name);
    if (pipe(t->bell) != 0) { t->bell[0] = -1; drop(t); return 0; }
    fcntl(t->bell[0], F_SETFD, FD_CLOEXEC);
    fcntl(t->bell[1], F_SETFD, FD_CLOEXEC);
    if (anchor_len) {
        CFDataRef der = CFDataCreate(NULL, anchor, (CFIndex)anchor_len);
        t->root = SecCertificateCreateWithData(NULL, der);
        CFRelease(der);
        if (!t->root) { drop(t); return 0; }
    }
    nw_parameters_t params = nw_parameters_create_secure_tcp(^(nw_protocol_options_t o) {
        sec_protocol_options_t s = nw_tls_copy_sec_protocol_options(o);
        sec_protocol_options_set_tls_server_name(s, t->host);
        sec_protocol_options_set_min_tls_protocol_version(s, tls_protocol_version_TLSv12);
        sec_protocol_options_add_tls_application_protocol(s, "http/1.1");
        // The peer is an address, so the name to check is always given here.
        sec_protocol_options_set_verify_block(s, ^(sec_protocol_metadata_t m, sec_trust_t trust, sec_protocol_verify_complete_t done) {
            (void)m;
            SecTrustRef ref = sec_trust_copy_ref(trust);
            CFStringRef host = CFStringCreateWithCString(NULL, t->host, kCFStringEncodingUTF8);
            SecPolicyRef policy = SecPolicyCreateSSL(true, host);
            bool ok = SecTrustSetPolicies(ref, policy) == errSecSuccess;
            if (ok && t->root) {
                CFArrayRef only = CFArrayCreate(NULL, (const void **)&t->root, 1, &kCFTypeArrayCallBacks);
                ok = SecTrustSetAnchorCertificates(ref, only) == errSecSuccess && SecTrustSetAnchorCertificatesOnly(ref, true) == errSecSuccess;
                CFRelease(only);
            }
            ok = ok && SecTrustEvaluateWithError(ref, NULL);
            CFRelease(policy); CFRelease(host); CFRelease(ref);
            done(ok);
        }, t->queue);
        nw_release(s);
    }, ^(nw_protocol_options_t o) { nw_tcp_options_set_no_delay(o, true); });
    nw_endpoint_t ep = nw_endpoint_create_address((struct sockaddr *)&ss);
    t->conn = nw_connection_create(ep, params);
    nw_release(ep);
    nw_release(params);
    nw_connection_set_queue(t->conn, t->queue);
    nw_connection_set_state_changed_handler(t->conn, ^(nw_connection_state_t s, nw_error_t e) {
        (void)e;
        if (s == nw_connection_state_cancelled) { dispatch_semaphore_signal(t->gone); return; }
        if (t->told) return;
        if (s == nw_connection_state_ready) t->state = 1;
        else if (s == nw_connection_state_failed || s == nw_connection_state_waiting) t->state = -1;
        else return;
        t->told = 1;
        dispatch_semaphore_signal(t->ready);
    });
    nw_connection_start(t->conn);
    uint64_t h = (uint64_t)(uintptr_t)t;
    if (dispatch_semaphore_wait(t->ready, after(ms)) != 0 || t->state != 1) { egress_tls_close(h); return 0; }
    return h;
}

static void receive(struct tls *t) {
    if (t->waiting) return;
    t->waiting = 1;
    nw_connection_receive(t->conn, 1, 262144, ^(dispatch_data_t d, nw_content_context_t c, bool complete, nw_error_t e) {
        (void)c;
        if (d && dispatch_data_get_size(d) > 0) { dispatch_retain(d); t->data = d; t->at = 0; }
        if (e) t->failed = 1;
        else if (complete) t->ended = 1;
        char one = 1;
        write(t->bell[1], &one, 1);
    });
}

// Waits for the receive under way. 0: it has finished. Otherwise as egress_tls_read().
static int await(struct tls *t, int ms, int other) {
    struct pollfd p[2] = {{t->bell[0], POLLIN, 0}, {other, POLLIN, 0}};
    int n;
    do n = poll(p, 2, ms); while (n < 0 && errno == EINTR);
    if (n < 0) return -1;
    if (n == 0) return -2;
    if (!p[0].revents) return -3;
    char one;
    read(t->bell[0], &one, 1);
    t->waiting = 0;
    return 0;
}

// Bytes read, 0 at the end, -1 on failure, -2 if nothing came in `ms`, -3 if `other` became
// readable first.
int64_t egress_tls_read(uint64_t handle, uint8_t *buf, size_t len, int ms, int other) {
    struct tls *t = (struct tls *)(uintptr_t)handle;
    while (!t->data) {
        if (!t->waiting) {
            if (t->failed) return -1;
            if (t->ended) return 0;
            receive(t);
        }
        int w = await(t, ms, other);
        if (w) return w;
    }
    const void *p = NULL;
    size_t size = 0;
    dispatch_data_t map = dispatch_data_create_map(t->data, &p, &size);
    size_t n = size - t->at < len ? size - t->at : len;
    memcpy(buf, (const uint8_t *)p + t->at, n);
    dispatch_release(map);
    t->at += n;
    if (t->at == size) { dispatch_release(t->data); t->data = NULL; }
    return (int64_t)n;
}

// 1 if the connection is still usable for another request.
int egress_tls_idle(uint64_t handle) {
    struct tls *t = (struct tls *)(uintptr_t)handle;
    if (t->data || (!t->waiting && (t->failed || t->ended))) return 0;
    receive(t);
    return await(t, 0, -1) == -2;
}

int64_t egress_tls_write(uint64_t handle, const uint8_t *buf, size_t len) {
    struct tls *t = (struct tls *)(uintptr_t)handle;
    dispatch_data_t d = dispatch_data_create(buf, len, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
    nw_connection_send(t->conn, d, NW_CONNECTION_DEFAULT_MESSAGE_CONTEXT, false, ^(nw_error_t e) {
        if (e) t->send_failed = 1;
        dispatch_semaphore_signal(t->sent);
    });
    dispatch_release(d);
    if (dispatch_semaphore_wait(t->sent, after(120000)) != 0) return -1;
    return t->send_failed ? -1 : (int64_t)len;
}

void egress_tls_close(uint64_t handle) {
    struct tls *t = (struct tls *)(uintptr_t)handle;
    nw_connection_force_cancel(t->conn);
    // Once it is cancelled, no handler touches t any more. If that never comes, t stays.
    if (dispatch_semaphore_wait(t->gone, after(5000)) != 0) return;
    nw_connection_set_state_changed_handler(t->conn, NULL);
    dispatch_sync(t->queue, ^{});
    if (t->data) dispatch_release(t->data);
    nw_release(t->conn);
    drop(t);
}

static int bits_of(const uint8_t *m, int n) {
    int b = 0;
    for (int i = 0; i < n; i++) b += __builtin_popcount(m[i]);
    return b;
}

// The addresses of this Mac, 18 bytes each: length, prefix bits, address. -1 if unknown.
int64_t egress_near(uint8_t *out, size_t len) {
    struct ifaddrs *all;
    if (getifaddrs(&all) != 0) return -1;
    size_t at = 0;
    for (struct ifaddrs *i = all; i; i = i->ifa_next) {
        if (!i->ifa_addr) continue;
        int f = i->ifa_addr->sa_family;
        if (f != AF_INET && f != AF_INET6) continue;
        if (at + 18 > len) { freeifaddrs(all); return -1; }
        uint8_t *o = out + at;
        memset(o, 0, 18);
        if (f == AF_INET) {
            o[0] = 4;
            o[1] = i->ifa_netmask ? bits_of((uint8_t *)&((struct sockaddr_in *)i->ifa_netmask)->sin_addr, 4) : 32;
            memcpy(o + 2, &((struct sockaddr_in *)i->ifa_addr)->sin_addr, 4);
        } else {
            o[0] = 16;
            o[1] = i->ifa_netmask ? bits_of(((struct sockaddr_in6 *)i->ifa_netmask)->sin6_addr.s6_addr, 16) : 128;
            memcpy(o + 2, &((struct sockaddr_in6 *)i->ifa_addr)->sin6_addr, 16);
        }
        at += 18;
    }
    freeifaddrs(all);
    return (int64_t)(at / 18);
}

// A socket on which macOS reports changes of interfaces, addresses and routes. -1 if none.
int egress_changes(void) {
    int fd = socket(PF_ROUTE, SOCK_RAW, AF_UNSPEC);
    if (fd < 0) return -1;
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    fcntl(fd, F_SETFL, O_NONBLOCK);
    return fd;
}

// 1 if an interface or an address may have changed since the last call.
int egress_changed(int fd) {
    char b[2048];
    int changed = 0;
    for (;;) {
        ssize_t n = read(fd, b, sizeof b);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && errno == EAGAIN) return changed;
        if (n < 4) return 1;
        // Routes to single hosts come and go all the time. Interfaces and addresses matter.
        unsigned char kind = (unsigned char)b[3];
        if (kind == RTM_NEWADDR || kind == RTM_DELADDR || kind == RTM_IFINFO || kind == RTM_IFINFO2) changed = 1;
    }
}
