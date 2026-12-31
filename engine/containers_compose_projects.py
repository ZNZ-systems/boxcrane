"""The projects of containers_compose_test.py: such as people have them, and whether they behave as with Docker."""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
import urllib.request

import containers_test as base

MOBY = os.environ.get("ENGINE") == "moby"
ALPINE, PYTHON, REDIS, POSTGRES, NGINX = "alpine:3.21", "python:3.13-alpine", "redis:8-alpine", "postgres:17-alpine", "nginx:1.29-alpine"
# A server that says who it is, counts visits in Redis, and shows what a job has left.
API = """import http.server, os, socket
def redis(*words):
    with socket.create_connection(("cache", 6379), 5) as s:
        s.sendall(b"*%d\\r\\n" % len(words) + b"".join(b"$%d\\r\\n%s\\r\\n" % (len(w), w.encode()) for w in words)); return s.recv(999).decode().strip()
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        out = {"/health": lambda: "fine", "/count": lambda: redis("INCR", "visits"), "/schema": lambda: open("/shared/schema").read(), "/who": socket.gethostname}.get(self.path, lambda: os.environ.get("GREETING", "?"))().encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    def log_message(self, *a): print("asked for", self.path, flush=True)
http.server.ThreadingHTTPServer(("", 8000), Handler).serve_forever()
"""
SHOP = f"""name: shop
x-check: &check {{interval: 500ms, timeout: 5s, retries: 30}}
services:
  proxy:
    image: {NGINX}
    ports: ["${{PORT}}:80"]
    configs: [{{source: site, target: /etc/nginx/conf.d/default.conf}}]
    depends_on: {{api: {{condition: service_healthy}}}}
    healthcheck: {{<<: *check, test: ["CMD", "wget", "-qO-", "http://127.0.0.1/health"]}}
  api:
    image: {PYTHON}
    command: [python, -c, "${{API}}"]
    environment: {{GREETING: "good day"}}
    volumes: ["shared:/shared:ro"]
    healthcheck: {{<<: *check, test: "wget -qO- http://127.0.0.1:8000/health | grep -q fine"}}
    depends_on:
      cache: {{condition: service_healthy}}
      migrate: {{condition: service_completed_successfully}}
    init: true
  migrate:
    image: {POSTGRES}
    environment: {{PGPASSWORD_FILE: /run/secrets/password}}
    secrets: [password]
    volumes: ["shared:/shared"]
    command: ["sh", "-ec", "export PGPASSWORD=$$(cat /run/secrets/password); psql -h db -U postgres -c 'create table if not exists goods (id int)'; psql -h db -U postgres -Atc \\"select tablename from pg_tables where schemaname = 'public'\\" > /shared/schema"]
    depends_on: {{db: {{condition: service_healthy}}}}
  db:
    image: {POSTGRES}
    environment: {{POSTGRES_PASSWORD_FILE: /run/secrets/password}}
    secrets: [password]
    volumes: ["db:/var/lib/postgresql/data"]
    shm_size: 128m
    healthcheck: {{<<: *check, test: ["CMD-SHELL", "pg_isready -U postgres -h 127.0.0.1"]}}
  cache:
    image: {REDIS}
    command: redis-server --save "" --appendonly no
    tmpfs: ["/data:size=16m"]
    ulimits: {{nofile: {{soft: 20000, hard: 40000}}}}
    healthcheck: {{<<: *check, test: ["CMD", "redis-cli", "ping"]}}
volumes: {{db: {{}}, shared: {{}}}}
secrets: {{password: {{environment: DB_PASSWORD}}}}
configs:
  site:
    content: |
      server {{ listen 80; location / {{ proxy_pass http://api:8000; }} }}
"""


class Projects:
    def get(self, url, port, mac):
        """Asks a published port, from where the client was."""
        if mac:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}{url}", timeout=10).read().decode()
        return self.guest(f"curl -sf --max-time 10 http://127.0.0.1:{port}{url}")

    def port(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            return s.getsockname()[1]

    def names(self, project, *args):
        return sorted(self.docker("ps", *args, "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Names}}").split())

    def test_a_shop(self):
        """A proxy, an API, a job for the tables, a database and a cache: each waits for the one it needs."""
        d = self.project(SHOP)
        for mac in self.both_ways():
            env = {"PORT": str(self.port()), "API": API, "DB_PASSWORD": "s3cret w0rd"}
            if not (mac and self.on_the_mac):
                self.write(d, {".env": "", "vars": "\n".join(f"export {k}={json.dumps(v).replace('$', chr(92) + '$')}" for k, v in env.items() if k != "API"), "api.py": API})
                text = SHOP.replace("${API}", "exec(open('/api.py').read())").replace('volumes: ["shared:/shared:ro"]', 'volumes: ["shared:/shared:ro", "./api.py:/api.py:ro"]')
                self.write(d, {"compose.yaml": text})
                env.pop("API")
            up = lambda *a: self.compose(d, *a, mac=mac, env=env)
            up("up", "-d", "--wait", "--wait-timeout", "90")
            self.assertEqual(self.get("/", env["PORT"], mac), "good day")
            self.assertEqual(self.get("/schema", env["PORT"], mac), "goods\n")
            self.assertEqual([self.get("/count", env["PORT"], mac) for _ in range(3)], [":1", ":2", ":3"])
            shown = {x["Service"]: (x["State"], x["Health"], x["ExitCode"]) for x in map(json.loads, up("ps", "-a", "--format", "json").splitlines())}
            self.assertEqual(shown, {**dict.fromkeys(["proxy", "api", "db", "cache"], ("running", "healthy", 0)), "migrate": ("exited", "", 0)})
            self.assertEqual(self.docker("exec", "shop-cache-1", "sh", "-c", "ulimit -Sn; ulimit -Hn"), "20000\n40000\n")
            self.assertEqual(self.docker("exec", "shop-cache-1", "sh", "-c", "df -k /data | tail -1").split()[1], "16384")
            # Nothing has changed, so nothing begins anew, but for the job.
            before = {n: self.shown(n)["State"]["StartedAt"] for n in self.names("shop")}
            up("up", "-d", "--wait", "--wait-timeout", "60")
            self.assertEqual({n: self.shown(n)["State"]["StartedAt"] for n in self.names("shop")}, before)
            self.assertIn("asked for /schema", up("logs", "api"))
            up("down", "-t", "2")
            self.assertEqual(self.names("shop", "-a"), [])
            self.assertEqual(self.docker("volume", "ls", "-q", "--filter", "label=com.docker.compose.project=shop").split(), ["shop_db", "shop_shared"])
            # The data is still there.
            up("up", "-d", "--wait", "db")
            self.assertEqual(self.docker("exec", "shop-db-1", "psql", "-U", "postgres", "-Atc", "select count(*) from goods").strip(), "0")
            up("down", "-v", "-t", "2")
            self.assertEqual(self.docker("volume", "ls", "-q", "--filter", "label=com.docker.compose.project=shop"), "")

    def test_what_a_service_waits_for(self):
        """One that is not well, or a job that fails, holds up those that need it, and Compose says why."""
        d = self.project(f"""name: waits
services:
  sick: {{image: "{ALPINE}", command: sleep 999, init: true, healthcheck: {{test: "exit 1", interval: 200ms, retries: 2}}}}
  after-sick: {{image: "{ALPINE}", command: "true", depends_on: {{sick: {{condition: service_healthy}}}}}}
  fails: {{image: "{ALPINE}", command: "sh -c 'exit 3'"}}
  after-fails: {{image: "{ALPINE}", command: "true", depends_on: {{fails: {{condition: service_completed_successfully}}}}}}
  late: {{image: "{ALPINE}", command: "sh -c 'sleep 1; touch /ok; sleep 999'", init: true, healthcheck: {{test: test -e /ok, interval: 100ms, retries: 99}}}}
  job: {{image: "{ALPINE}", command: "sh -c 'sleep .5; echo done'", depends_on: {{late: {{condition: service_healthy}}}}}}
  last: {{image: "{ALPINE}", command: "echo here", depends_on: {{job: {{condition: service_completed_successfully}}, late: {{condition: service_started}}}}}}
  gone: {{image: "{ALPINE}", command: "true", depends_on: {{fails: {{condition: service_completed_successfully, required: false}}}}}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0: self.compose(d, *a, mac=mac, code=code)
            self.assertRegex(up("up", "-d", "after-sick", code=1), "waits-sick-1 is unhealthy")
            self.assertRegex(up("up", "-d", "after-fails", code=1), "didn't complete successfully: exit 3")
            up("up", "-d", "last")
            at = lambda n, k: self.shown(f"waits-{n}-1")["State"][k]
            self.assertLess(at("job", "FinishedAt"), at("last", "StartedAt"))
            self.assertLess(at("late", "StartedAt"), at("job", "StartedAt"))
            self.assertEqual(at("late", "Health")["Status"], "healthy")
            up("up", "-d", "gone")
            self.assertRegex(up("up", "-d", "--wait", "sick", code=1), "waits-sick-1 is unhealthy")
            up("down", "-t", "0")

    def test_networks_of_a_project(self):
        """Names only lead to those who share a network, one name can stand for several, and addresses can be chosen."""
        d = self.project(f"""name: nets
x-idle: &idle {{image: "{ALPINE}", command: sleep 999, init: true}}
services:
  web: {{<<: *idle, networks: {{front: {{aliases: [www, site.example]}}}}}}
  api: {{<<: *idle, networks: {{front: {{aliases: [shared]}}, back: {{aliases: [shared, api.internal], ipv4_address: 10.77.3.9, priority: 100}}}}}}
  db: {{<<: *idle, hostname: thedb, domainname: example.org, networks: {{back: {{aliases: [shared], mac_address: "02:42:0a:4d:03:63"}}}}, links: ["api:service"]}}
  other: {{<<: *idle, networks: [default]}}
  gate: {{<<: *idle, networks: {{default: {{}}, front: {{gw_priority: 5}}, outside: {{}}}}}}
networks:
  outside: {{external: true, name: from-elsewhere}}
  front: {{}}
  back: {{internal: true, labels: {{kind: hidden}}, ipam: {{config: [{{subnet: 10.77.3.0/24, gateway: 10.77.3.1, ip_range: 10.77.3.128/25}}]}}}}
  default: {{name: nets-usual}}
""")
        find = lambda who, name: sorted(re.findall(r"^Address: +([\d.]+)$", self.run_docker("exec", f"nets-{who}-1", "nslookup", "-type=a", name).stdout.decode().split("\n\n", 1)[-1], re.M))
        self.addCleanup(self.run_docker, "network", "rm", "from-elsewhere")
        self.assertIn("from-elsewhere", self.compose(d, "up", "-d", code=1))
        self.docker("network", "create", "from-elsewhere")
        for mac in self.both_ways():
            up = lambda *a, code=0: self.compose(d, *a, mac=mac, code=code)
            up("up", "-d")
            gate = self.shown("nets-gate-1")["NetworkSettings"]["Networks"]
            self.assertEqual(sorted(gate), ["from-elsewhere", "nets-usual", "nets_front"])
            self.assertIn(f"default via {gate['nets_front']['Gateway']} ", self.docker("exec", "nets-gate-1", "ip", "route"))
            nets = {n: self.shown(f"nets-{n}-1")["NetworkSettings"]["Networks"] for n in ("web", "api", "db", "other")}
            self.assertEqual({n: sorted(x) for n, x in nets.items()}, {"web": ["nets_front"], "api": ["nets_back", "nets_front"], "db": ["nets_back"], "other": ["nets-usual"]})
            api = nets["api"]
            self.assertEqual(api["nets_back"]["IPAddress"], "10.77.3.9")
            self.assertEqual(api["nets_back"]["IPAMConfig"]["IPv4Address"], "10.77.3.9")
            self.assertLessEqual({"nets-api-1", "api", "shared", "api.internal"}, set(api["nets_back"]["DNSNames"]))
            self.assertLessEqual({"nets-api-1", "api", "shared", "api.internal"}, set(api["nets_back"]["Aliases"]))
            self.assertEqual(nets["db"]["nets_back"]["MacAddress"], "02:42:0a:4d:03:63")
            self.assertGreaterEqual(int(nets["db"]["nets_back"]["IPAddress"].split(".")[-1]), 128)
            for net in api.values():
                self.assertTrue(net["NetworkID"] and net["EndpointID"] and net["MacAddress"], net)
            front, back = api["nets_front"]["IPAddress"], "10.77.3.9"
            self.assertEqual((find("web", "api"), find("db", "api"), find("db", "service"), find("db", "api.internal")), ([front], [back], [back], [back]))
            self.assertEqual((find("api", "www"), find("api", "site.example"), find("api", "web")), ([nets["web"]["nets_front"]["IPAddress"]],) * 3)
            self.assertEqual((find("web", "db"), find("other", "web"), find("web", "service"), find("web", "api.internal")), ([], [], [], []))
            self.assertEqual(find("web", "shared"), [front])
            self.assertEqual(find("db", "shared"), sorted([back, nets["db"]["nets_back"]["IPAddress"]]))
            self.docker("exec", "nets-web-1", "ping", "-c1", "-W2", front)
            self.docker("exec", "nets-web-1", "ping", "-c1", "-W1", nets["db"]["nets_back"]["IPAddress"], code=1)
            self.docker("exec", "nets-other-1", "ping", "-c1", "-W1", front, code=1)
            self.assertEqual(self.docker("exec", "nets-db-1", "hostname", "-f").strip(), "thedb.example.org")
            shown = json.loads(self.docker("network", "inspect", "nets_back"))[0]
            self.assertEqual((shown["Internal"], shown["Labels"]["kind"], shown["IPAM"]["Config"], len(shown["Containers"])), (True, "hidden", [{"Subnet": "10.77.3.0/24", "IPRange": "10.77.3.128/25", "Gateway": "10.77.3.1"}], 2))
            # A container that runs gets another network, with a name there, and loses it.
            self.docker("network", "connect", "--alias", "guest", "nets_front", "nets-other-1")
            self.assertEqual(len(find("web", "guest")), 1)
            self.docker("network", "disconnect", "nets_front", "nets-other-1")
            self.assertEqual(find("web", "guest"), [])
            self.assertNotIn("Started", up("up", "-d"))
            up("down", "-t", "0")
            self.assertEqual(self.docker("network", "ls", "-q", "--filter", "label=com.docker.compose.project=nets"), "")
            self.assertEqual(self.docker("network", "ls", "--filter", "name=^from-elsewhere$", "--format", "{{.Name}}"), "from-elsewhere\n")

    def test_a_project_that_is_built(self):
        """`up --build` with a stage, arguments and a check from the Dockerfile. What has changed is built and begins anew."""
        d = self.project({"compose.yaml": """name: made
services:
  app:
    build: {context: ./app, target: run, args: {WHO: "${WHO:-world}"}, labels: {made: here}}
    pull_policy: build
    init: true
  asks:
    build:
      context: .
      dockerfile_inline: |
        FROM alpine:3.21
        COPY note /note
        CMD ["sh", "-c", "wget -qO- http://app:8000/hello; cat /note"]
    depends_on: {app: {condition: service_healthy}}
""", "note": "note one\n", "app/Dockerfile": f"""FROM {ALPINE} AS made
ARG WHO
RUN --mount=type=cache,target=/c mkdir -p /site && echo "hello $WHO" > /site/hello
FROM {PYTHON} AS run
WORKDIR /site
COPY --from=made /site .
EXPOSE 8000
HEALTHCHECK --interval=200ms --retries=50 CMD wget -qO- http://127.0.0.1:8000/hello
CMD ["python", "-m", "http.server", "8000"]
FROM scratch
"""})
        for mac in self.both_ways():
            up = lambda *a, code=0, **env: self.compose(d, *a, mac=mac, code=code, env=env)
            self.write(d, {"note": "note one\n"})
            said = up("up", "--build", "--exit-code-from", "asks", "-t", "0")
            self.assertIn("hello world", said)
            self.assertIn("note one", said)
            first = self.shown("made-app-1")
            self.assertEqual(first["Config"]["Labels"]["made"], "here")
            self.write(d, {"note": "note two\n"})
            up("up", "--build", "-d")
            self.wait_for(lambda: "note two" in up("logs", "asks"))
            # Docker gives the same files a new number with each build.
            if not MOBY:
                self.assertEqual(self.shown("made-app-1")["Id"], first["Id"])
            up("up", "--build", "-d", "app", WHO="moon")
            self.assertNotEqual(self.shown("made-app-1")["Id"], first["Id"])
            self.assertIn("hello moon", self.docker("exec", "made-app-1", "cat", "/site/hello"))
            self.assertIn("made-app", up("images"))
            up("down", "-t", "0", "--rmi", "local")
            self.assertEqual(self.docker("images", "-q", "--filter", "label=com.docker.compose.project=made"), "")

    def test_where_a_project_keeps_things(self):
        """Volumes, folders, files and memory, and what `down -v` takes away."""
        d = self.project({"compose.yaml": f"""name: keeps
services:
  one:
    image: {ALPINE}
    command: sleep 999
    init: true
    read_only: true
    volumes:
      - data:/data
      - ./site:/site:ro
      - type: bind
        source: ./site/index.html
        target: /index
        read_only: true
      - type: volume
        source: outside
        target: /out
        volume: {{nocopy: true}}
      - /nameless
    tmpfs: [/run, "/tmp:mode=755,uid=1000"]
  four: {{image: "{ALPINE}", command: sleep 999, init: true, volumes: ["folder:/f"]}}
  three: {{image: "{ALPINE}", command: sleep 999, init: true, volumes: [{{type: tmpfs, target: /mem, tmpfs: {{size: 8388608, mode: 0o1770}}}}]}}
  two: {{image: "{ALPINE}", command: sleep 999, init: true, volumes_from: [one]}}
volumes:
  data: {{labels: {{kind: kept}}}}
  outside: {{external: true, name: from-elsewhere}}
  folder: {{driver: local, driver_opts: {{type: none, o: bind, device: "${{HERE}}/site"}}}}
""", "site/index.html": "one\n"})
        self.addCleanup(self.run_docker, "volume", "rm", "from-elsewhere")
        up = lambda *a, code=0: self.compose(d, *a, code=code, env={"HERE": str(d)})
        self.assertRegex(up("up", "-d", code=1), "from-elsewhere")
        self.docker("volume", "create", "from-elsewhere")
        up("up", "-d")
        self.docker("exec", "keeps-one-1", "sh", "-ec", "echo kept > /data/f; echo x > /out/f; echo z > /nameless/f; ! touch /site/g; ! touch /g; [ \"$(stat -c '%a %u' /tmp)\" = '755 1000' ]; [ $(cat /index) = one ]")
        self.docker("exec", "keeps-three-1", "sh", "-ec", "[ $(stat -c %a /mem) = 1770 ]; [ $(df -k /mem | tail -1 | awk '{print $2}') = 8192 ]; echo y > /mem/f")
        self.docker("exec", "keeps-two-1", "sh", "-ec", "[ $(cat /data/f) = kept ]; [ $(cat /nameless/f) = z ]; [ $(cat /index) = one ]")
        self.assertEqual(self.docker("run", "--rm", "--volumes-from", "keeps-one-1:ro", ALPINE, "sh", "-c", "cat /data/f; touch /data/g 2>&1 | grep -c Read-only"), "kept\n1\n")
        self.docker("exec", "keeps-four-1", "sh", "-ec", "[ $(cat /f/index.html) = one ]; echo new > /f/made")
        self.assertEqual(self.guest(f"cat {d}/site/made"), "new\n")
        self.assertEqual(json.loads(self.docker("volume", "inspect", "keeps_folder"))[0]["Options"], {"type": "none", "o": "bind", "device": f"{d}/site"})
        # A volume that is empty stays so: what another image has at that place is no reason to fill it.
        self.addCleanup(self.run_docker, "rm", "-fv", "keeps-empty")
        self.docker("run", "-d", "--name", "keeps-empty", "--mount", "type=volume,target=/etc/apk,volume-nocopy", ALPINE, "sleep", "999")
        for how in ("", ":ro"):
            self.assertEqual(self.docker("run", "--rm", "--volumes-from", f"keeps-empty{how}", ALPINE, "ls", "-A", "/etc/apk"), "")
        self.assertEqual(self.docker("exec", "keeps-empty", "ls", "-A", "/etc/apk"), "")
        kinds = {m["Destination"]: (m["Type"], m["RW"]) for m in self.shown("keeps-one-1")["Mounts"]}
        self.assertEqual({k: kinds[k] for k in ("/data", "/site", "/index", "/out", "/nameless")}, {"/data": ("volume", True), "/site": ("bind", False), "/index": ("bind", False), "/out": ("volume", True), "/nameless": ("volume", True)})
        self.assertEqual([(m["Type"], m["Destination"], m["RW"]) for m in self.shown("keeps-three-1")["Mounts"]], [("tmpfs", "/mem", True)])

        def nameless():
            return next(m["Name"] for m in self.shown("keeps-one-1")["Mounts"] if m["Destination"] == "/nameless")

        first = nameless()
        self.addCleanup(self.run_docker, "volume", "rm", first)
        volume = json.loads(self.docker("volume", "inspect", "keeps_data"))[0]
        self.assertEqual((volume["Labels"]["kind"], volume["Labels"]["com.docker.compose.volume"]), ("kept", "data"))
        # A new container has the same volumes, also the one without a name.
        old = self.shown("keeps-one-1")["Id"]
        up("up", "-d", "--force-recreate", "-t", "0")
        self.assertNotEqual(self.shown("keeps-one-1")["Id"], old)
        self.docker("exec", "keeps-one-1", "sh", "-ec", "[ $(cat /data/f) = kept ]; [ $(cat /nameless/f) = z ]")
        self.assertEqual(self.docker("ps", "-q", "--filter", "volume=keeps_data").count("\n"), 2)
        up("down", "-t", "0")
        self.assertEqual(self.docker("volume", "ls", "-q", "--filter", "name=keeps").split(), ["keeps_data", "keeps_folder"])
        up("up", "-d")
        self.assertEqual(self.docker("exec", "keeps-one-1", "cat", "/data/f"), "kept\n")
        # `down` without -v has left the one from before, and only the one of now goes with -v.
        second = nameless()
        self.assertNotEqual(second, first)
        up("down", "-v", "-t", "0")
        left = self.docker("volume", "ls", "-q").split()
        self.assertIn("from-elsewhere", left)
        self.assertNotIn("keeps_data", left)
        # The folder of a volume that is one is somebody's, and stays.
        self.assertEqual(self.guest(f"cat {d}/site/made"), "new\n")
        self.assertNotIn(second, left)
        self.assertIn(first, left)

    def test_many_of_a_kind(self):
        """Replicas with limits, more and fewer of them, and one name for all."""
        d = self.project(f"""name: many
services:
  worker:
    image: {ALPINE}
    command: sleep 999
    init: true
    deploy: {{replicas: 3, resources: {{limits: {{cpus: "0.5", memory: 64M, pids: 40}}, reservations: {{memory: 16M}}}}, restart_policy: {{condition: on-failure, max_attempts: 2}}}}
  asks: {{image: "{ALPINE}", command: sleep 999, init: true, scale: 1}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0: self.compose(d, *a, mac=mac, code=code)
            up("up", "-d")
            workers = lambda: [n for n in self.names("many") if "worker" in n]
            self.assertEqual(workers(), [f"many-worker-{i}" for i in (1, 2, 3)])
            host = self.shown("many-worker-2")["HostConfig"]
            self.assertEqual((host["NanoCpus"], host["Memory"], host["PidsLimit"], host["MemoryReservation"], host["RestartPolicy"]), (500_000_000, 67_108_864, 40, 16_777_216, {"Name": "on-failure", "MaximumRetryCount": 2}))
            many = lambda: len(set(re.findall(r"^Address: +([\d.]+)$", self.docker("exec", "many-asks-1", "nslookup", "-type=a", "worker").split("\n\n", 1)[-1], re.M)))
            self.assertEqual(many(), 3)
            kept = self.shown("many-worker-1")["Id"]
            up("up", "-d", "--scale", "worker=6")
            self.assertEqual((len(workers()), many(), self.shown("many-worker-1")["Id"]), (6, 6, kept))
            up("scale", "worker=1")
            self.assertEqual((workers(), many()), (["many-worker-1"], 1))
            up("down", "-t", "0")

    def test_profiles(self):
        d = self.project(f"""name: parts
services:
  always: {{image: "{ALPINE}", command: sleep 999, init: true}}
  debug: {{image: "{ALPINE}", command: sleep 999, init: true, profiles: [debug, all], depends_on: [always]}}
  tools: {{image: "{ALPINE}", command: echo tools here, profiles: [tools]}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0, **env: self.compose(d, *a, mac=mac, code=code, env=env)
            up("up", "-d")
            self.assertEqual(self.names("parts"), ["parts-always-1"])
            up("--profile", "debug", "up", "-d")
            self.assertEqual(self.names("parts"), ["parts-always-1", "parts-debug-1"])
            up("--profile", "debug", "down", "-t", "0")
            up("up", "-d", COMPOSE_PROFILES="all")
            self.assertEqual(self.names("parts"), ["parts-always-1", "parts-debug-1"])
            self.assertIn("tools here", up("run", "--rm", "tools"))
            up("--profile", "*", "down", "-t", "0")
            self.assertEqual(self.names("parts", "-a"), [])

    def test_networks_that_are_shared(self):
        """One service in the network of another one, one without any, and one in that of the workspace."""
        d = self.project(f"""name: side
services:
  main: {{image: "{PYTHON}", command: python -m http.server 8000 -b 127.0.0.1, init: true, hostname: boss, healthcheck: {{test: "wget -qO- http://127.0.0.1:8000", interval: 200ms, retries: 50}}}}
  sidecar: {{image: "{ALPINE}", command: "sh -c 'wget -qO- http://127.0.0.1:8000 >/dev/null && hostname; sleep 999'", init: true, network_mode: "service:main", depends_on: {{main: {{condition: service_healthy}}}}}}
  alone: {{image: "{ALPINE}", command: ls /sys/class/net, network_mode: none}}
  host: {{image: "{ALPINE}", command: hostname, network_mode: host}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0: self.compose(d, *a, mac=mac, code=code)
            up("up", "-d")
            main = self.shown("side-main-1")
            self.assertEqual(self.shown("side-sidecar-1")["HostConfig"]["NetworkMode"], f"container:{main['Id']}")
            self.wait_for(lambda: "boss" in up("logs", "sidecar"))
            self.assertRegex(up("logs", "alone"), r"\| lo\n$")
            self.assertIn(self.guest("hostname").strip(), up("logs", "host"))
            self.assertEqual({n: sorted(self.shown(f"side-{n}-1")["NetworkSettings"]["Networks"]) for n in ("sidecar", "alone", "host")}, {"sidecar": [], "alone": ["none"], "host": ["host"]})
            # With the one whose network it is, the other one has to begin anew.
            up("up", "-d", "--force-recreate", "-t", "0", "main", "sidecar")
            self.assertEqual(self.shown("side-sidecar-1")["HostConfig"]["NetworkMode"], f"container:{self.shown('side-main-1')['Id']}")
            up("down", "-t", "0")

    def test_the_days_of_a_project(self):
        """Changes, orphans, logs that are followed, commands, copies and restarts."""
        text = """name: days
services:
  web:
    image: IMAGE
    command: ["sh", "-c", "trap 'echo ends; exit 0' TERM; i=0; while :; do echo line $$((i+=1)); sleep .2 & wait $$!; done"]
    environment: ["A=${A:-1}"]
    labels: {what: web}
    stop_grace_period: 5s
    ports: ["127.0.0.1::9000"]
  OTHER: {image: IMAGE, command: sleep 999, init: true}
""".replace("IMAGE", ALPINE)
        d = self.project(text.replace("OTHER", "old"))
        for mac in self.both_ways():
            up = lambda *a, code=0, **more: self.compose(d, *a, mac=mac, code=code, **more)
            self.write(d, {"compose.yaml": text.replace("OTHER", "old")})
            up("up", "-d")
            web = self.shown("days-web-1")["Id"]
            follows = self.begin(d, "logs", "-f", "--no-log-prefix", "--tail", "2", "web", mac=mac)
            seen = self.said_until(follows, lambda out: out.count(b"\n") >= 8).splitlines()[:8]
            self.assertEqual([int(x.split()[1]) for x in seen], list(range(int(seen[0].split()[1]), int(seen[0].split()[1]) + 8)))
            self.assertEqual(up("exec", "-T", "web", "sh", "-c", "echo $A; cat; exit 7", code=7, data=b"given\n", split=True), "1\ngiven\n")
            self.assertEqual(up("exec", "-T", "-e", "B=2", "-w", "/tmp", "-u", "1000", "web", "sh", "-c", "echo $B; pwd; id -u", split=True), "2\n/tmp\n1000\n")
            self.assertEqual(up("run", "--rm", "-T", "web", "echo", "once", split=True).split()[-1], "once")
            self.assertEqual(self.names("days", "-a"), ["days-old-1", "days-web-1"])
            up("run", "--rm", "-T", "web", "sh", "-c", "exit 9", code=9)
            up("cp", str(d / "compose.yaml"), "web:/tmp/copied")
            self.assertEqual(self.docker("exec", "days-web-1", "cat", "/tmp/copied"), (d / "compose.yaml").read_text())
            up("restart", "-t", "1", "web")
            self.assertEqual(self.shown("days-web-1")["Id"], web)
            self.assertIn("ends", up("logs", "web"))
            self.assertRegex(up("top", "web"), r"(?m)^web .*sleep \.2$")
            self.assertRegex(up("port", "web", "9000"), r"127\.0\.0\.1:\d+\n")
            self.assertRegex(up("stats", "--no-stream"), r"(?s)days-(web|old)-1.*days-(web|old)-1")
            self.assertRegex(up("ps", "--status", "running", "--services"), r"(?s)old.*web|web.*old")
            up("pause", "web")
            self.assertIn("Paused", up("ps", "web"))
            up("unpause", "web")
            up("stop", "web")
            follows.wait(20)
            self.assertEqual([json.loads(x)["ExitCode"] for x in up("ps", "-a", "--format", "json", "web", split=True).splitlines()], [0])
            up("start", "web")
            waits = self.begin(d, "wait", "old", mac=mac)
            # It has to be there before the end, and says nothing about that.
            time.sleep(1)
            self.assertIsNone(waits.poll())
            up("kill", "-s", "KILL", "old")
            self.assertEqual((waits.wait(20), waits.stdout.read().decode().split()[-1]), (137, "137"))
            self.assertEqual(self.wait_for(lambda: self.shown("days-old-1")["State"]["ExitCode"]), 137)
            # Another variable makes another container, and what is no longer in the file is an orphan.
            self.write(d, {"compose.yaml": text.replace("OTHER", "new")})
            said = up("up", "-d", env={"A": "2"})
            self.assertIn("orphan", said)
            self.assertNotEqual(self.shown("days-web-1")["Id"], web)
            self.assertEqual(self.names("days", "-a"), ["days-new-1", "days-old-1", "days-web-1"])
            up("up", "-d", "--remove-orphans", env={"A": "2"})
            self.assertEqual(self.names("days", "-a"), ["days-new-1", "days-web-1"])
            self.assertIn("days", up("ls"))
            up("rm", "-sf", "new")
            self.assertEqual(self.names("days", "-a"), ["days-web-1"])
            up("down", "-t", "5")
            self.assertEqual(self.docker("network", "ls", "-q", "--filter", "name=days_default"), "")

    def test_a_project_in_the_foreground(self):
        """Without -d, Compose shows what all print, and ends with the first one or with Ctrl-C."""
        d = self.project(f"""name: front
services:
  server: {{image: "{ALPINE}", command: "sh -c 'echo serving; trap \\"echo bye; exit 0\\" TERM; while :; do sleep .1; done'"}}
  tests: {{image: "{ALPINE}", command: "sh -c 'sleep 1; echo tested; exit $${{CODE}}'", environment: [CODE], depends_on: [server]}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0, **env: self.compose(d, *a, mac=mac, code=code, env=env)
            said = up("up", "--exit-code-from", "tests", code=5, CODE="5")
            for word in ("serving", "tested", "bye", "tests-1 exited with code 5"):
                self.assertIn(word, said)
            said = up("up", "--abort-on-container-exit", code=0, CODE="0")
            self.assertIn("Aborting on container exit", said)
            self.assertEqual(self.names("front"), [])
            up("up", "--abort-on-container-failure", code=4, CODE="4")
            if mac:
                p = self.begin(d, "up", mac=mac, env={"CODE": "0"})
                self.said_until(p, lambda out: b"tested" in out)
                self.assertEqual(self.names("front"), ["front-server-1"])
                p.send_signal(signal.SIGINT)
                p.communicate(timeout=20)
                self.assertEqual(self.names("front"), [])
            up("down")

    def test_what_a_project_is_told(self):
        """Variables, files with them, secrets, configurations and names of other machines."""
        d = self.project({"compose.yaml": f"""name: told
services:
  all:
    image: {ALPINE}
    command: sleep 999
    init: true
    env_file: [one.env, {{path: missing.env, required: false}}]
    environment: {{B: from-compose, GIVEN: }}
    secrets: [file-secret, {{source: own-secret, target: /etc/own, uid: "1000", gid: "1000", mode: 0400}}]
    configs: [{{source: text, target: /etc/text, mode: 0444}}, {{source: from-file, target: /etc/file}}]
    extra_hosts: ["host.docker.internal:host-gateway", "db.example=10.1.2.3", "six=::1"]
    dns: [1.1.1.1]
    dns_search: [example.com]
    dns_opt: ["ndots:2"]
    cap_add: [NET_ADMIN]
    cap_drop: [MKNOD]
    security_opt: ["no-new-privileges:true"]
    sysctls: {{net.core.somaxconn: 999, net.ipv4.tcp_syncookies: 0}}
    ulimits: {{nproc: 500, nofile: {{soft: 1000, hard: 2000}}, core: 0}}
    user: "1000:1000"
    group_add: ["5000"]
    working_dir: /tmp
    stop_signal: SIGINT
    oom_score_adj: 300
    cpuset: "0,1"
    logging: {{driver: json-file, options: {{max-size: 1m, max-file: "2"}}}}
    annotations: {{a.b: c}}
    platform: linux/arm64
    entrypoint: ["/bin/sh", "-c", 'exec "$$@"', "sh"]
    labels: ["with.equals=a=b", empty]
    attach: false
secrets:
  file-secret: {{file: ./secret}}
  own-secret: {{environment: SECRET}}
configs:
  text: {{content: "GIVEN is ${{GIVEN}}\\n"}}
  from-file: {{file: ./conf}}
""", "one.env": "A=from-file\nB=from-file\nQ=\"a b\"\n", "secret": "psst\n", "conf": "conf\n"})
        up = lambda *a, code=0: self.compose(d, *a, code=code, env={"GIVEN": "g i", "SECRET": "very"})
        up("up", "-d")
        look = lambda script: self.docker("exec", "told-all-1", "sh", "-c", script)
        self.assertEqual(look("echo $A $B $Q $GIVEN; cat /run/secrets/file-secret /etc/text /etc/file /etc/own; echo; pwd; id"), "from-file from-compose a b g i\npsst\nGIVEN is g i\nconf\nvery\n/tmp\nuid=1000 gid=1000 groups=1000,5000\n")
        self.assertEqual(look("stat -c '%a %u %g' /etc/own /etc/text"), "400 1000 1000\n444 0 0\n")
        hosts = look("cat /etc/hosts")
        self.assertRegex(hosts, r"(?m)^[\d.]+\s+host\.docker\.internal\b")
        self.assertRegex(hosts, r"(?m)^10\.1\.2\.3\s+db\.example$")
        self.assertRegex(hosts, r"(?m)^::1\s+six$")
        names = look("cat /etc/resolv.conf")
        for line in (r"nameserver 127\.0\.0\.11", r"search example\.com", r"options .*\bndots:2\b.*"):
            self.assertRegex(names, f"(?m)^{line}$")
        self.assertEqual(look("cat /proc/sys/net/core/somaxconn /proc/sys/net/ipv4/tcp_syncookies; ulimit -Sn; ulimit -Hn; ulimit -u; ulimit -c; cat /proc/self/oom_score_adj; grep Cpus_allowed_list /proc/self/status | cut -f2; nproc"), "999\n0\n1000\n2000\n500\n0\n300\n0-1\n2\n")
        shown = self.shown("told-all-1")
        self.assertEqual((shown["Config"]["Labels"]["with.equals"], shown["Config"]["Labels"]["empty"], shown["Config"]["StopSignal"]), ("a=b", "", "SIGINT"))
        self.assertIn("host.docker.internal:host-gateway", shown["HostConfig"]["ExtraHosts"])
        self.assertNotIn("Recreate", up("up", "-d"))
        up("down", "-t", "0")

    def test_old_ways(self):
        """What files from before networks had names still use."""
        d = self.project(f"""name: older
services:
  db: {{image: "{ALPINE}", command: sleep 999, init: true, container_name: the-db, expose: ["5432"]}}
  app: {{image: "{ALPINE}", command: sleep 999, init: true, links: ["db:database", db], external_links: ["the-db:far"], mem_limit: 64m, memswap_limit: 128m, cpus: 1.5, cpu_shares: 512, pids_limit: 99, mem_reservation: 32m, restart: unless-stopped, tty: true, stdin_open: true}}
""")
        for mac in self.both_ways():
            up = lambda *a, code=0: self.compose(d, *a, mac=mac, code=code)
            up("up", "-d")
            for name in ("db", "database", "the-db", "far"):
                self.docker("exec", "older-app-1", "ping", "-c1", "-W2", name)
            self.docker("exec", "the-db", "ping", "-c1", "-W1", "database", code=1)
            self.assertNotIn("Recreate", up("up", "-d"))
            up("down", "-t", "0")

    def box(self, d, *args, code=0, **env):
        """`boxcrane` itself, on a project on the Mac."""
        p = subprocess.run([base.BOX, *args], cwd=d, env={**self.env, **env}, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, code, (args, (p.stdout + p.stderr).decode()[-2500:]))
        return p.stdout.decode()

    def test_boxcrane_up(self):
        """`boxcrane up`, `ps`, `wait` and `down`: the project has a workspace of its own, and its ports are for this Mac alone."""
        port, more, names, six, pair, span = (self.port() for _ in range(6))
        d = self.home / "a mart"
        text = f"""name: mart
services:
  web:
    image: {PYTHON}
    command: python /srv/api.py
    volumes: ["./srv:/srv:ro"]
    environment: [GREETING, HIDDEN=x]
    ports: ["{port}:8000", "0.0.0.0:{more}:8000", "{names}:53/udp", "88:8000", "127.0.0.1:{pair}:8000", "[::1]:{pair}:8000"]
    healthcheck: {{test: "wget -qO- http://127.0.0.1:8000/health", interval: 200ms, retries: 50}}
    depends_on: {{db: {{condition: service_healthy}}, job: {{condition: service_completed_successfully}}}}
    init: true
  db: {{image: {REDIS}, volumes: ["data:/data"], healthcheck: {{test: redis-cli ping, interval: 200ms, retries: 50}}}}
  job: {{image: {ALPINE}, command: "sh -c 'ping -c1 db && echo made'", depends_on: {{db: {{condition: service_healthy}}}}}}
  six: {{image: {PYTHON}, command: python -m http.server 8000, init: true, ports: ["[::1]:{six}:8000"]}}
  span: {{image: {PYTHON}, command: python -m http.server 8000, init: true, profiles: [span], ports: ["127.0.0.1:{span}-{span + 5}:8000", "[::1]:{span}:8000"]}}
  extra: {{image: {ALPINE}, command: sleep 999, profiles: [extra]}}
volumes: {{data: {{}}}}
"""
        (d / "srv").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, d, True)
        (d / "compose.yaml").write_text(text)
        (d / "srv/api.py").write_text(API)
        # Its images come from the workspace of the tests, so that this needs no network.
        machine = lambda *a, **kw: subprocess.run([base.BOX, "machine", *a], env=self.env, check=True, capture_output=True, timeout=120, **kw).stdout
        images = machine("exec", base.NAME, "--", "sudo", "docker", "save", ALPINE, PYTHON, REDIS)
        self.addCleanup(subprocess.run, [base.BOX, "machine", "rm", "compose-mart", "--yes"], env=self.env, capture_output=True)
        self.addCleanup(subprocess.run, [base.BOX, "machine", "stop", "compose-mart"], env=self.env, capture_output=True)
        # Whose it is, as `up` notes it down. A new workspace would lose that.
        machine("start", "compose-mart", "--docker")
        machine("stop", "compose-mart")
        (self.home / "Library/Application Support/boxcrane/machines/compose-mart/compose.json").write_text(json.dumps({"project": "mart", "ports": []}))
        machine("start", "compose-mart", "--docker")
        machine("exec", "compose-mart", "--", "sudo", "docker", "load", input=images)
        inside = lambda *a: machine("exec", "compose-mart", "--", "docker", *a).decode()

        up = lambda *a, **env: {x["service"]: x["result"] for x in json.loads(self.box(d, "up", "--json", *a, **env))["services"]}
        out = json.loads(self.box(d, "up", "--json", GREETING="hello there"))
        self.assertEqual({x["service"]: x["result"] for x in out["services"]}, {"web": "started", "db": "started", "six": "started", "job": "finished"})
        notes = " ".join(out["warnings"])
        self.assertIn("macOS reserves ports below 1024", notes)
        self.assertEqual("/udp is open in compose-mart only" in notes, MOBY, notes)
        self.box(d, "wait", "mart-web-1", "--http", "/health", "--timeout", "9s")
        for p in (port, more, pair):
            self.assertEqual(self.get("/", p, True), "hello there")
        # One that is only named with IPv6 is where all others are, and where `wait` looks.
        self.box(d, "wait", "mart-six-1", "--port", "8000", "--timeout", "9s")
        self.box(d, "wait", "mart-six-1", "--http", "/", "--timeout", "9s")
        self.assertIn("Directory listing", self.get("/", six, True))
        # Not for others in the network of this Mac.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            mine = s.getsockname()[0]
        if not mine.startswith("127."):
            for p in (port, more):
                with self.assertRaises(ConnectionRefusedError):
                    socket.create_connection((mine, p), timeout=2)
        self.wait_for(lambda: json.loads(inside("inspect", "mart-web-1"))[0]["State"]["Health"]["Status"] == "healthy")
        shown = self.box(d, "ps")
        for name in ("mart-web-1", "mart-db-1"):
            self.assertIn(name, shown)
        self.box(d, "wait", "mart-web-1", "--port", "8000", "--timeout", "5s")
        self.box(d, "wait", "mart-web-1", "--http", "/health", "--timeout", "5s")
        self.box(d, "wait", "mart-job-1", "--for", "stopped", "--timeout", "5s")
        self.assertIn("made", self.box(d, "logs", "mart-job-1"))
        self.assertRegex(inside("exec", "mart-web-1", "grep", "host.docker.internal", "/etc/hosts") if not self.no_network("compose-mart") else "1.2.3.4\thost.docker.internal", r"^[\d.]+\s+host\.docker\.internal")

        if not MOBY:
            # Somebody in the workspace has a port at one of two addresses. One key of it moves on, and the other one stays.
            taken = "import socket, time; s = socket.create_server(('127.0.0.1', %d)); print('mine', flush=True); time.sleep(99)" % span
            other = subprocess.Popen([base.BOX, "machine", "exec", "compose-mart", "--", "python3", "-c", taken], env=self.env, stdout=subprocess.PIPE)
            self.addCleanup(other.stdout.close)
            self.addCleanup(other.wait)
            self.addCleanup(other.kill)
            self.said_until(other, lambda out: b"mine" in out)
            self.assertEqual(up("span", COMPOSE_PROFILES="span")["span"], "started")
            shown = json.loads(inside("inspect", "mart-span-1"))[0]["NetworkSettings"]["Ports"]["8000/tcp"]
            ports = {x["HostIp"]: int(x["HostPort"]) for x in shown}
            self.assertEqual(ports["::1"], span)
            self.assertIn(ports["127.0.0.1"], range(span + 1, span + 6))
            self.box(d, "wait", "mart-span-1", "--port", "8000", "--timeout", "9s")
            self.box(d, "wait", "mart-span-1", "--http", "/", "--timeout", "9s")
            for p in ports.values():
                self.assertIn("Directory listing", self.get("/", p, True))
            self.box(d, "down", "span")
            for p in ports.values():
                with self.assertRaises(ConnectionRefusedError):
                    socket.create_connection(("127.0.0.1", p), timeout=2)
            # The same with datagrams: the address is free for the next container as soon as nothing is on its way any more.
            inside("network", "create", "--subnet", "10.79.1.0/24", "fixed")
            run = ("run", "-d", "--name", "told", "--network", "fixed", "--ip", "10.79.1.5", "-p", f"127.0.0.1:{span}:53/udp", "-p", f"[::1]:{span}:53/udp", ALPINE, "sleep", "99")
            for _ in range(3):
                inside(*run)
                began = time.time()
                inside("rm", "-f", "told")
            inside(*run)
            self.assertLess(time.time() - began, 3)
            inside("rm", "-f", "told")
            # Also if it only leaves for another network, and its ports go along.
            inside("network", "create", "--subnet", "10.79.2.0/24", "beside")
            for _ in range(4):
                inside(*run)
                inside("network", "connect", "beside", "told")
                inside("network", "disconnect", "fixed", "told")
                began = time.time()
                inside("run", "--rm", "--network", "fixed", "--ip", "10.79.1.5", ALPINE, "true")
                self.assertLess(time.time() - began, 3)
                inside("rm", "-f", "told")
            inside("network", "rm", "fixed", "beside")

        # Again, then with something changed, then a part of it.
        self.assertEqual(up(GREETING="hello there"), {"web": "already running", "db": "already running", "six": "already running", "job": "finished"})
        self.assertEqual(up(GREETING="changed")["web"], "recreated")
        self.box(d, "wait", "mart-web-1", "--http", "/health", "--timeout", "9s")
        self.assertEqual(self.get("/", port, True), "changed")
        inside("exec", "mart-db-1", "redis-cli", "set", "a", "kept")
        inside("exec", "mart-db-1", "redis-cli", "save")
        self.box(d, "down", "web")
        with self.assertRaises(OSError):
            self.get("/", port, True)
        self.assertNotIn("mart-web-1", self.box(d, "ps"))
        self.assertEqual(up("web", GREETING="part")["web"], "started")
        self.box(d, "wait", "mart-web-1", "--http", "/health", "--timeout", "9s")
        self.assertEqual(self.get("/", port, True), "part")

        self.box(d, "down")
        with self.assertRaises(OSError):
            self.get("/", port, True)
        self.assertIn(b"compose-mart  stopped", machine("list"))
        self.assertEqual(up(GREETING="x")["db"], "started")
        self.assertEqual(inside("exec", "mart-db-1", "redis-cli", "get", "a").strip(), "kept")
        self.box(d, "down", "--volumes")
        self.assertEqual(up(GREETING="x")["db"], "started")
        self.assertEqual(inside("exec", "mart-db-1", "redis-cli", "get", "a").strip(), "")
        self.box(d, "down", "--volumes")

    def no_network(self, name):
        """Whether the workspace has no way to the Mac's network, as in the lab. Then `up` cannot know the address of the Mac."""
        return subprocess.run([base.BOX, "machine", "exec", name, "--", "ip", "-4", "route", "show", "default"], env=self.env, capture_output=True).stdout.strip() == b""
