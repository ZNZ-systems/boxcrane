"""One container life over the Docker API, timed the way `kiri bench` does it: create, ask to be told
about the removal, start `true`, wait until it is removed. Also one exec. No docker command involved.
Prints a JSON list of milliseconds. Runs on the Mac, or inside a Linux VM next to its dockerd.

    python3 api.py run  SOCKET NETWORK RUNS PAUSE_SECONDS
    python3 api.py exec SOCKET CONTAINER RUNS PAUSE_SECONDS
"""
import json
import socket
import sys
import time

IMAGE, WARMUP = 'alpine:3.21', 5


def send(path, method, url, body=None):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(30)
    s.connect(path)
    data = json.dumps(body).encode() if body is not None else b''
    s.sendall(f'{method} /v1.44{url} HTTP/1.1\r\nHost: docker\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n'.encode() + data)
    f = s.makefile('rb')
    status = int(f.readline().split()[1])
    length, chunked = None, False
    while True:
        line = f.readline().strip().lower()
        if not line:
            return s, f, status, length, chunked
        key, value = line.split(b':', 1)
        if key == b'content-length':
            length = int(value)
        chunked = chunked or b'chunked' in value


def finish(s, f, status, length, chunked, want):
    out = b''
    if chunked:
        while True:
            n = int(f.readline().strip() or b'0', 16)
            if not n:
                break
            out += f.read(n)
            f.readline()
    elif length is not None:
        out = f.read(length)
    elif status != 204:
        out = f.read()
    f.close()
    s.close()
    if status not in want:
        sys.exit(f'HTTP {status}: {out[:300]!r}')
    return out


def call(path, method, url, body=None, want=(200, 201, 204)):
    return finish(*send(path, method, url, body), want)


def run(path, network):
    t = time.perf_counter()
    c = json.loads(call(path, 'POST', '/containers/create', {'Image': IMAGE, 'Cmd': ['true'], 'HostConfig': {'AutoRemove': True, 'NetworkMode': network}}))['Id']
    wait = send(path, 'POST', f'/containers/{c}/wait?condition=removed')
    call(path, 'POST', f'/containers/{c}/start')
    code = json.loads(finish(*wait, (200,)))['StatusCode']
    t = time.perf_counter() - t
    if code:
        sys.exit(f'the container ended with {code}')
    return t * 1000


def execute(path, container):
    t = time.perf_counter()
    e = json.loads(call(path, 'POST', f'/containers/{container}/exec', {'Cmd': ['true'], 'AttachStdout': True}))['Id']
    call(path, 'POST', f'/exec/{e}/start', {'Detach': False})
    t = time.perf_counter() - t
    if json.loads(call(path, 'GET', f'/exec/{e}/json'))['ExitCode'] != 0:
        sys.exit('exec failed')
    return t * 1000


if __name__ == '__main__':
    what, path, target, runs, pause = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), float(sys.argv[5])
    rows = []
    for i in range(WARMUP + runs):
        time.sleep(pause)
        v = (run if what == 'run' else execute)(path, target)
        if i >= WARMUP:
            rows.append(round(v, 3))
    print(json.dumps(rows))
