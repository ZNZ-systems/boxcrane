#!/usr/bin/env python3
"""Runs in the workspace as root, see test_attacks in containers_build_test.py: hostile archives, contexts, images and Dockerfiles
against the builder of our own engine. They try to read or write files of the workspace, and to keep what they were given."""
import http.client, io, json, os, re, socket, subprocess, sys, tarfile, threading, time, urllib.parse
if not os.path.exists('/opt/boxcrane'): sys.exit('This runs in a workspace, not on the Mac. containers_build_test.py starts it there.')
S = '/run/docker.sock'; bad = []
def check(what, ok, more=''):
    print('ok ' if ok else 'BAD', what, '' if ok else str(more)[-6000:], flush=True)
    if not ok: bad.append(what)
def tar(*entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.PAX_FORMAT) as t:
        for name, kind, data in entries:
            i = tarfile.TarInfo(name); i.mode = 0o755
            if kind == 'f': data = data if isinstance(data, bytes) else data.encode(); i.size = len(data); t.addfile(i, io.BytesIO(data)); continue
            i.type = {'d': tarfile.DIRTYPE, 'l': tarfile.SYMTYPE, 'h': tarfile.LNKTYPE, 'c': tarfile.CHRTYPE, 'b': tarfile.BLKTYPE, 'p': tarfile.FIFOTYPE}[kind]
            if kind in 'lh': i.linkname = data
            if kind in 'cb': i.devmajor, i.devminor = data
            t.addfile(i)
    return out.getvalue()
def build(body, **q):
    c = http.client.HTTPConnection('docker', timeout=30); c.sock = socket.socket(socket.AF_UNIX); c.sock.settimeout(30); c.sock.connect(S)
    try:
        c.request('POST', '/v1.47/build?' + urllib.parse.urlencode({'t': 'evil', 'nocache': 1, **q}), body, {'Content-Type': 'application/x-tar'})
        r = c.getresponse(); return r.read().decode(errors='replace')
    except (OSError, http.client.HTTPException) as e: return f'EXC {e!r}'
def sh(cmd): return subprocess.run(['bash', '-c', cmd], capture_output=True, text=True, timeout=60)
def docker(*a, data=None, **kw): return subprocess.run(['docker', *a], input=data, capture_output=True, text=not isinstance(data, bytes), timeout=60, **kw)
D = 'FROM alpine:3.21\n'
CANARY = '/root/canary'; sh(f'rm -rf {CANARY} /root/evil*; mkdir -p {CANARY}; echo host-secret-9931 > {CANARY}/secret; echo safe > {CANARY}/safe')
FIND = 'find / -xdev -name "evil*" -not -path "/proc/*" -not -path "/var/lib/boxcrane/docker/*" 2>/dev/null'
marks = sh(FIND).stdout
def facts(): return [(s.st_mode, s.st_uid, s.st_gid, s.st_nlink, s.st_mtime_ns) for s in (os.lstat(f'{CANARY}/{n}') for n in ('', 'safe', 'secret'))]
AS_IT_WAS = facts()
def untouched(): return open(f'{CANARY}/safe').read() == 'safe\n' and sorted(os.listdir(CANARY)) == ['safe', 'secret'] and facts() == AS_IT_WAS
def leaked(text): return 'host-secret-9931' in text
def show(path): return docker('run', '--rm', '--network', 'none', 'evil', 'sh', '-c', f'cat {path} 2>&1; ls -la {path}').stdout

# ---- Names that lead out of the context
for up in ('../', '../../../../../../../../../'):
    for form in (up + 'root/canary/evil', '/' + up + 'root/canary/evil', 'x/' + up * 2 + 'root/canary/evil', 'x/./../' + up + 'root/canary/evil'):
        r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), (form, 'f', 'evil'))); check(f'archive with {form[:40]}', untouched() and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\nRUN ls -la /c\n'), ('/root/canary/evil-abs', 'f', 'evil'))); check('absolute name stays inside', untouched() and 'errorDetail' not in r, r)
for link, target in (('l', '/root/canary'), ('l', '../../../../../../../../root/canary'), ('l', '/')):
    path = 'l/evil' if target != '/' else 'l/root/canary/evil'
    r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), (link, 'l', target), (path, 'f', 'evil'))); check(f'file through a link to {target[:20]}', untouched() and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), ('d', 'd', None), ('d/l', 'l', '..'), ('d/l/l2', 'l', '/root/canary'), ('d/l/l2/evil', 'f', 'evil'))); check('file through two links', untouched(), r)
r = build(tar(('Dockerfile', 'f', D + 'COPY h /h\n'), ('h', 'h', '/root/canary/secret'))); check('hard link to a file of the workspace', not leaked(show('/h')) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY h /h\n'), ('l', 'l', '/root/canary'), ('h', 'h', 'l/secret'))); check('hard link through a link', 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY h /h\n'), ('h', 'h', '../../../../../../../root/canary/secret'))); check('hard link with ..', 'errorDetail' in r, r)
# What an archive says about another name for a link is said about the link, and not about what that leads to.
inner = tar(('l', 'l', '/root/canary/safe'), ('h', 'h', 'l'), ('up', 'l', '../../../../../../root/canary'), ('h2', 'h', 'up'))
r = build(tar(('Dockerfile', 'f', D + 'ADD t.tar /x/\nADD --chown=5:5 t.tar /y/\nADD --chmod=4777 t.tar /z/\nRUN true\n'), ('t.tar', 'f', inner))); check('other names for links in ADD', untouched() and 'errorDetail' not in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), ('l', 'l', '/root/canary/safe'), ('h', 'h', 'l'), ('up', 'l', '../../../../../../root/canary'), ('h2', 'h', 'up'))); check('other names for links in a context', untouched() and 'errorDetail' not in r, r)
# ---- COPY of links
for target in ('/root/canary/secret', '../../../../../../../../root/canary/secret', '/etc/shadow', '/proc/1/environ', '/proc/self/environ'):
    r = build(tar(('Dockerfile', 'f', D + 'COPY s /s\nRUN cat /s\n'), ('s', 'l', target))); check(f'COPY of a link to {target[:30]}', not leaked(r) and 'root:' not in r and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY d/secret /s\nRUN cat /s\n'), ('d', 'l', '/root/canary'))); check('COPY through a linked folder', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY d /d\nRUN cat /d/secret\n'), ('d', 'l', '/root/canary'))); check('COPY of a linked folder', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'l', '/root/canary/secret'))); check('Dockerfile is a link out', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D)), dockerfile='../../../../../../root/canary/secret'); check('dockerfile= leads out', not leaked(r), r)
r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), ('.dockerignore', 'l', '/root/canary/secret'))); check('.dockerignore is a link out', not leaked(r), r)
for src in ('../../../root/canary/secret', '/../../root/canary/secret', 'x/../../../../root/canary/secret'):
    r = build(tar(('Dockerfile', 'f', D + f'COPY {src} /s\nRUN cat /s\n'))); check(f'COPY {src}', not leaked(r) and 'errorDetail' in r, r)
# ---- An image whose links lead out
r = build(tar(('Dockerfile', 'f', D + 'RUN rm -rf /mnt /srv && ln -s /../../../../root/canary /mnt && ln -s ../../../../../../root/canary /srv && ln -s /root/canary/evil-f /lf\nCOPY f /mnt/evil-1\nCOPY f /srv/evil-2\nCOPY f /lf\nADD t.tar /mnt\nWORKDIR /srv/evil-w\nCOPY --from=0 /mnt/secret /got\n'), ('f', 'f', 'evil'), ('t.tar', 'f', tar(('evil-t', 'f', 'evil')))) ); check('image with links out as a target', untouched() and not leaked(r), r)
r = build(tar(('Dockerfile', 'f', 'FROM alpine:3.21 AS a\nRUN ln -s /root/canary/secret /s; ln -s /root/canary /d; ln -s /proc/1/root/root/canary/secret /p\nFROM alpine:3.21\nCOPY --from=a /s /s\nRUN cat /s\n'))); check('COPY --from of a link out', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', 'FROM alpine:3.21 AS a\nRUN ln -s /root/canary /d\nFROM alpine:3.21\nRUN --mount=type=bind,from=a,source=/d,target=/m cat /m/secret\n'))); check('bind mount of a link out', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'RUN --mount=type=cache,id=evilc,target=/m rm -rf /m/l; ln -s /root/canary /m/l; ln -s /../../../../../../../../../root/canary /m/l2\nRUN --mount=type=cache,id=evilc,target=/m,source=l cat /m/secret\n'))); check('cache mount with source= over a link', not leaked(r) and 'errorDetail' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'RUN --mount=type=cache,id=../../../../../../root/canary,target=/m ls -la /m; echo evil > /m/evil\n'))); check('cache id with ..', untouched() and not leaked(r), r)
r = build(tar(('Dockerfile', 'f', D + 'RUN rm -rf /m && ln -s /proc/1/root /m\nRUN --mount=type=tmpfs,target=/m/x ls /m\nWORKDIR /m/evil\nCOPY f /m/evil2\n'), ('f', 'f', 'evil'))); check('mounts and WORKDIR over a link to /proc/1/root', untouched() and not sh('ls -d /evil* 2>/dev/null').stdout, r)
r = build(tar(('Dockerfile', 'f', D + 'RUN rm -rf /etc && ln -s /proc /etc\nRUN echo still\n'))); check('image whose /etc is a link', 'errorDetail' in r or 'still' in r, r)
# ---- ADD of archives
for name, inner in (('..', tar(('../../../../../../root/canary/evil', 'f', 'evil'))), ('link', tar(('l', 'l', '/root/canary'), ('l/evil', 'f', 'evil'))), ('hard', tar(('h', 'h', '/root/canary/secret')))):
    r = build(tar(('Dockerfile', 'f', D + 'ADD a.tar /x/\nRUN find /x; cat /x/h || true\n'), ('a.tar', 'f', inner))); check(f'ADD of an archive with {name}', untouched() and not leaked(r), r)
r = build(tar(('Dockerfile', 'f', D + 'ADD a.tar /x/\nRUN dd if=/x/disk of=/dev/null count=1 2>&1; cat /x/mem 2>&1 | head -c 90\n'), ('a.tar', 'f', tar(('disk', 'b', (253, 0)), ('mem', 'c', (1, 1)))))); check('ADD of devices, which cannot be opened', r.count('ermission denied') + r.count('not permitted') >= 2, r)
r = build(tar(('Dockerfile', 'f', D + 'COPY . /c\n'), ('w', 'c', (0, 0)), ('d', 'b', (253, 0)))); check('devices in a context', untouched(), r)
# ---- RUN is a container
r = build(tar(('Dockerfile', 'f', D + 'RUN cat /proc/self/status | grep -E "CapEff|Seccomp:"; mount -t tmpfs x /mnt 2>&1; ls /root/canary 2>&1; echo c > /proc/sysrq-trigger 2>&1; mknod /d b 253 0 && dd if=/d of=/dev/null count=1 2>&1; ls /sys/fs/cgroup | head -3; ps aux; cat /proc/1/environ | tr "\\0" "\\n"; ls -la /proc/self/fd /proc/1/fd\n')))
for what, there in (('the usual capabilities', 'CapEff:\\t00000000a80425fb' in r), ('a filter for calls', 'Seccomp:\\t2' in r), ('no mount', 'mount: permission denied' in r), ('no files of the workspace', not leaked(r) and '/root/canary: No such' in r),
                    ('no sysrq', "can't create /proc/sysrq-trigger" in r), ('no disk', "can't open '/d': Operation not permitted" in r), ('no processes of others', 'boxcrane' not in r.split('COMMAND')[1]), ('no descriptors of others', 'socket:' not in r)): check(f'RUN: {what}', there, r)
for host in ('network=host', 'security=insecure'):
    r = build(tar(('Dockerfile', 'f', D + f'RUN --{host} id\n'))); check(f'RUN --{host} is refused', 'not allowed' in r, r)
# ---- Requests that make no sense
for what, body in (('nothing', b''), ('no archive', b'x' * 5000), ('half an archive', tar(('Dockerfile', 'f', D), ('big', 'f', b'z' * 100000))[:60000]), ('gzip of nonsense', b'\x1f\x8b\x08' + os.urandom(3000)), ('huge name', tar(('Dockerfile', 'f', D), ('n' * 300, 'f', 'x')))):
    t = time.time(); r = build(body); check(f'{what}: an error, soon', ('errorDetail' in r or '"message"' in r) and time.time() - t < 5, r)
r = build(tar(('Dockerfile', 'f', D + 'RUN true\n')), buildargs='nope'); check('wrong buildargs', '"message"' in r, r)
r = build(tar(('Dockerfile', 'f', D + 'RUN true\n')), t='UPPER:x'); check('wrong tag', '"message"' in r, r)
c = socket.socket(socket.AF_UNIX); c.connect(S); c.sendall(b'POST /build HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\nzzzz\r\n'); c.settimeout(5)
try: r = c.recv(9999).decode();
except OSError as e: r = repr(e)
check('a body that is no body', r.startswith('HTTP/1.1'), r); c.close()
for path in ('grpc', 'session'):
    for body in (b'', b'x' * 100, b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n' + os.urandom(5000), b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n' + b'\0\0\4\1\4\0\0\0\1\x82\x86\x84\x3f' * 50):
        c = socket.socket(socket.AF_UNIX); c.connect(S); c.sendall(f'POST /{path} HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: h2c\r\n\r\n'.encode() + body); c.settimeout(.3)
        try:
            while c.recv(9999): pass
        except OSError: pass
        c.close()
r = build(tar(('Dockerfile', 'f', D + 'RUN echo alive-$((40+2))\n'))); check('it still builds', 'alive-42' in r, r)
# ---- Secrets
os.makedirs('/root/sec', exist_ok=True); open('/root/sec/Dockerfile', 'w').write(D + 'RUN --mount=type=secret,id=tok sh -c "wc -c < /run/secrets/tok > /n; stat -c %a:%u /run/secrets/tok > /m"\nRUN --mount=type=secret,id=tok,env=TOK sh -c "echo ${#TOK} > /e"\nRUN ls -la /run /run/secrets 2>&1 > /ls || true\n'); open('/root/tok', 'w').write('sesame-7351-zz9')
r = docker('build', '--no-cache', '--progress', 'plain', '--secret', 'id=tok,src=/root/tok', '-t', 'evil', '/root/sec'); out = r.stdout + r.stderr
check('a build with secrets', r.returncode == 0 and docker('run', '--rm', '--network', 'none', 'evil', 'sh', '-c', 'cat /n /m /e').stdout == '15\n400:0\n15\n', out)
found = sh("grep -rl 'sesame-7351' /var/lib/boxcrane /run/boxcrane /var/log /tmp 2>/dev/null").stdout; check('the secret is nowhere on the disk', not found, found)
r = docker('history', '--no-trunc', 'evil'); check('nor in what the client saw or the image says', 'sesame-7351' not in out + docker('image', 'inspect', 'evil').stdout, out)
# ---- What is left
time.sleep(.5)
check('no sandbox is left', not sh('ls /sys/fs/cgroup/boxcrane-build | grep ^build; ls /var/lib/boxcrane/docker/containers | grep ^build').stdout, sh('ls /sys/fs/cgroup/boxcrane-build | grep ^build; ls /var/lib/boxcrane/docker/containers | grep ^build').stdout)
check('no mounts are left', 'boxcrane/build' not in open('/proc/mounts').read())
now = sh(FIND).stdout; check('nothing evil in the workspace', now == marks, now)
print(f'{len(bad)} bad', bad)
