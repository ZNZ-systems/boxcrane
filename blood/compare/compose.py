# Runs Compose projects with both versions, on real containers, and compares what
# they print, the containers they make, and the commands they would replace.
# python3 compare/compose.py GO_BINARY BLOOD_BINARY
import json,os,re,shutil,subprocess,sys,tempfile,time,urllib.request
G,B=sys.argv[1],os.path.abspath(sys.argv[2]); ROOT=os.path.realpath(tempfile.mkdtemp(prefix="cmpcompose"))
E={**os.environ,"TAG_FROM_ENV":"alpine","PASSED":"on"}; same=bad=0
def sh(c,cwd=None,env=E): return subprocess.run(c,cwd=cwd,env=env,capture_output=True,text=True)
def norm(t): return re.sub(r"192\.168\.\d+\.\d+","ADDR",re.sub(r"20\d\d-[\d-]+T[\d:.]+Z","TIME",t))
def cmp(what,a,b):
    global same,bad
    if a==b: same+=1
    else: bad+=1; print("DIFFERENT",what,"\n  go   ",str(a)[:700],"\n  blood",str(b)[:700])
def made():
    out={}
    for c in json.loads(sh(["container","list","--all","--format","json"]).stdout):
        k=c["configuration"]; out[c["id"]]={"image":k["image"]["reference"],"labels":k.get("labels"),"ports":[(p["hostPort"],p["containerPort"],p["proto"]) for p in k["publishedPorts"]],"env":sorted(k["initProcess"]["environment"]),"cmd":[k["initProcess"]["executable"]]+k["initProcess"]["arguments"],"cpus":k["resources"]["cpus"],"mem":k["resources"]["memoryInBytes"],"mounts":sorted(str(m["destination"])+str(m.get("options")) for m in k["mounts"]),"nets":sorted(n["network"] for n in k["networks"]),"state":c["status"]["state"]}
    return out
def folder(name,files):
    d=os.path.join(ROOT,name); os.makedirs(d)
    for f,t in files.items(): os.makedirs(os.path.dirname(os.path.join(d,f)),exist_ok=True); open(os.path.join(d,f),"w").write(t)
    return d
def one(b,d,*a):
    r=sh([b,*a],cwd=d); o=norm(r.stdout)
    # Services that go down at the same time finish in any order.
    return (r.returncode,sorted(o.splitlines()) if a[0]=="down" and "--json" not in a else o,norm(r.stderr))
SHOP={"compose.yaml":"""
x-common: &common
  environment: {SHARED: yes, LEVEL: "${LEVEL:-info}"}
  labels: [team=shop]
services:
  web:
    image: nginx:${TAG_FROM_ENV}
    ports: ["18097:80", {target: 81, published: 18098, protocol: udp}]
    depends_on: {db: {condition: service_healthy}, seed: {condition: service_completed_successfully}}
    volumes: ["./site:/usr/share/nginx/html:ro", "cache:/cache", "/anon"]
    mem_limit: 512m
    cpus: 1.5
  db:
    <<: *common
    image: alpine
    command: sh -c "sleep 1; touch /tmp/ready; exec sleep 900"
    environment: [ "A=x y", PASSED, "D=${FROM_DOTENV}" ]
    env_file: [vars.env, {path: missing.env, required: false}]
    healthcheck: {test: ["CMD", "test", "-f", "/tmp/ready"], interval: 5s, retries: 3}
    extra_hosts: ["mac:host-gateway", "fixed=10.1.2.3"]
    restart: always
  seed:
    <<: *common
    image: alpine
    command: ["sh", "-c", "echo seeding && getent hosts db"]
    depends_on: [db]
  extra: {image: alpine, profiles: [debug], command: sleep 900}
volumes: {cache: {}}
networks: {default: {}}
""","site/index.html":"hello from the shop\n",".env":"FROM_DOTENV='quoted value'\n","vars.env":"FROM_FILE=1\n"}
def life(b):
    d=folder("shop",SHOP); log=[]
    def step(what,*a): t=time.time(); r=one(b,d,*a); log.append((what,r)); return time.time()-t
    T={"up":step("up","up")}; log.append(("made",made()))
    try: page=urllib.request.urlopen("http://127.0.0.1:18097",timeout=5).read().decode()
    except Exception as e: page=repr(e)
    log.append(("page",page)); log.append(("names",sh(["container","exec","shop-web","getent","hosts","db"]).stdout.split()[1:])); log.append(("hosts",norm(sh(["container","exec","shop-db","cat","/etc/hosts"]).stdout)))
    T["up again"]=step("up again","up"); step("up json","up","--json")
    open(d+"/vars.env","w").write("FROM_FILE=2\n"); step("up after a change","up"); log.append(("changed",[e for e in made()["shop-db"]["env"] if "FILE" in e])); log.append(("still finds db",sh(["container","exec","shop-web","sh","-c","ping -c1 -W2 db >/dev/null && echo yes"]).stdout))
    step("down one","down","web"); log.append(("left",sorted(made()))); step("up one","up","db"); step("profile","up","extra","--json"); T["down"]=step("down","down"); log.append(("volumes",sorted(l.split()[0] for l in sh(["container","volume","list"]).stdout.splitlines()[1:] if l.startswith("shop")))); step("down volumes","down","--volumes","--json")
    log.append(("nothing left",(sorted(made()),[l for l in sh(["container","volume","list"]).stdout.splitlines() if l.startswith("shop")],[l for l in sh(["container","network","list"]).stdout.splitlines() if l.startswith("shop")]))); shutil.rmtree(d); return log,T
(a,ta),(b,tb)=life(G),life(B)
for (w,x),(_,y) in zip(a,b): cmp("shop: "+w,x,y)
print("seconds  go",{k:round(v,2) for k,v in ta.items()}," blood",{k:round(v,2) for k,v in tb.items()})
# switching between the versions must not replace anything
d=folder("swap",{"compose.yaml":"services:\n  a: {image: alpine, command: sleep 900, environment: {X: 'ä \"q\"', Y: null}, env_file: e, working_dir: /tmp, user: '1000', init: true, read_only: true, tmpfs: /t, cap_add: [NET_ADMIN], dns: 1.1.1.1, shm_size: 64mb, entrypoint: [/bin/busybox], volumes: [data:/d]}\n","e":"Z=1\n"})
one(G,d,"up"); cmp("made by go, up by blood",(0,"a: already running\n",""),one(B,d,"up")); one(B,d,"down"); one(B,d,"up"); cmp("made by blood, up by go",(0,"a: already running\n",""),one(G,d,"up")); one(G,d,"down","--volumes")
# somebody else's container, a failing build, a failing migration, an unhealthy service
sh(["container","run","-d","--name","mine-a","alpine","sleep","900"]); d=folder("mine",{"compose.yaml":"services: {a: {image: alpine}}"}); [cmp("theirs "+v,one(G,d,v),one(B,d,v)) for v in ("up","down")]; cmp("theirs is still there",True,"mine-a" in made()); sh(["container","delete","-f","mine-a"])
d=folder("migrate",{"compose.yaml":"services:\n  m: {image: alpine, command: sh -c 'echo no table; exit 3'}\n  w: {image: alpine, depends_on: {m: {condition: service_completed_successfully}}}\n"}); cmp("migration",one(G,d,"up"),one(B,d,"up")); one(G,d,"down")
d=folder("sick",{"compose.yaml":"services:\n  s: {image: alpine, command: sleep 900, healthcheck: {test: 'echo not yet; exit 1', interval: 100ms, timeout: 1s, retries: 1}}\n  w: {image: alpine, depends_on: {s: {condition: service_healthy}}}\n"})
a=one(G,d,"up"); one(G,d,"down"); cmp("unhealthy",a,one(B,d,"up")); one(B,d,"down")
# mistakes, without starting anything
for i,t in enumerate(["services: {a: {}}","services: [a]","services: {a: {image: x, depends_on: [b]}}","services: {a: {image: x, ports: ['1-3:4-5']}}","services: {a: {image: x, ports: [x]}}","services: {a: {image: x, volumes: [v:/v]}}\nvolumes: {w: {}}","services: {a: {image: x, networks: [n]}}\nnetworks: {m: {}}","services: {a: {image: '${NOPE:?set it}'}}","services: {a: {image: '${NOPE'}}","services: {a: {image: x, cpus: many}}","services: {'../a': {image: x}}","services: {a: {image: x, healthcheck: {test: x, retries: y}}}","services: {a: {image: x, container_name: 'b c'}}","name: '***'\nservices: {a: {image: x}}"]):
    d=folder(f"bad{i}",{"compose.yaml":t+"\n"}); cmp("mistake "+t,one(G,d,"up"),one(B,d,"up")); 
d=folder("none",{}); cmp("no file",one(G,d,"up"),one(B,d,"up")); d=folder("svc",{"docker-compose.yml":"services: {a: {image: alpine}}"}); cmp("no service",one(G,d,"up","zzz","--json"),one(B,d,"up","zzz","--json"))
for v in ("up","down"): cmp(v+" --help",one(G,d,v,"--help"),one(B,d,v,"--help"))
print("same",same,"different",bad,"| containers left",sorted(made())); shutil.rmtree(ROOT)
