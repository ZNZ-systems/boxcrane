"""Runs commands in the MicroVM. POST /exec has 4 bytes of length, that much JSON, then standard input.
The answer is frames of one byte (0 alive, 1 stdout, 2 stderr, 3 exit code), 4 bytes of length, and data."""
import http.server, json, os, pwd, queue, signal, struct, subprocess, threading, time


class Runner(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def log_message(self, *_): pass

    def do_GET(self): self.plain(b'ok')

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        if self.path != '/exec':
            self.rfile.read(size)
            if self.path.endswith('/validate'): warm()
            return self.plain(b'ok')
        head = struct.unpack('>I', self.rfile.read(4))[0]
        call, left = json.loads(self.rfile.read(head)), size - 4 - head
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        user = pwd.getpwnam(call.get('user') or 'agent')
        env = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': user.pw_dir,
               'USER': user.pw_name, 'LANG': 'C.UTF-8'}
        try:
            p = subprocess.Popen(call['argv'], cwd=call.get('cwd') or user.pw_dir, env=env, start_new_session=True,
                                 stdin=subprocess.PIPE if left else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 user=user.pw_uid, group=user.pw_gid, extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))
        except OSError as e:
            self.rfile.read(left)
            self.frame(2, f'{e}\n'.encode())
            self.frame(3, b'127')
            return self.wfile.write(b'0\r\n\r\n')
        out = queue.Queue(64)

        def pump(kind, pipe):
            while data := pipe.read1(65536): out.put((kind, data))
            out.put((kind, b''))

        def feed():
            rest = left
            try:
                while rest and (data := self.rfile.read(min(rest, 65536))):
                    rest -= len(data)
                    p.stdin.write(data)
                p.stdin.close()
            except BrokenPipeError:
                self.rfile.read(rest)

        threads = [threading.Thread(target=pump, args=a, daemon=True) for a in ((1, p.stdout), (2, p.stderr))]
        if left: threads.append(threading.Thread(target=feed, daemon=True))
        for t in threads: t.start()
        try:
            open_pipes = 2
            while open_pipes:
                try: kind, data = out.get(timeout=5)
                except queue.Empty: kind, data = 0, b''
                if kind and not data: open_pipes -= 1
                else: self.frame(kind, data)
            self.frame(3, str(p.wait()).encode())
            self.wfile.write(b'0\r\n\r\n')
        except OSError:
            os.killpg(p.pid, signal.SIGTERM)
            self.close_connection = True

    def frame(self, kind, data):
        self.wfile.write(b'%x\r\n' % (5 + len(data)) + struct.pack('>BI', kind, len(data)) + data + b'\r\n')

    def plain(self, body):
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def warm():
    """Lambda notes which parts of the snapshot this reads, and has them at hand when a MicroVM starts."""
    for tool in (['git', '--version'], ['bash', '-c', 'tar --version'], ['node', '--version'], ['docker', 'info']):
        subprocess.run(tool, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, user='agent', group='agent', extra_groups=['docker'])


def docker():
    """Docker is part of the snapshot, so it runs already when a MicroVM starts."""
    subprocess.Popen(['dockerd'], stdin=subprocess.DEVNULL, stdout=open('/var/log/dockerd.log', 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    end = time.monotonic() + 60
    while subprocess.run(['docker', 'info'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        if time.monotonic() > end: raise TimeoutError('dockerd')
        time.sleep(.1)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128


docker()
Server(('0.0.0.0', 8080), Runner).serve_forever()
