# Drives both MCP servers with the same messages, on real containers, and compares
# the answers. Also cancels a call and closes the input in the middle of one.
# python3 compare/mcp.py GO_BINARY BLOOD_BINARY
import json,subprocess,sys,re,time,os
G,B=sys.argv[1],sys.argv[2]
class S:
    def __init__(s,cmd,args=[]): s.p=subprocess.Popen([cmd,"mcp"]+args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env={**os.environ,"BOXCRANE_NO_ACTIVITY":"1"})
    def send(s,m): s.p.stdin.write((m if isinstance(m,str) else json.dumps(m))+"\n"); s.p.stdin.flush()
    def read(s): l=s.p.stdout.readline(); return json.loads(l) if l else None
    def ask(s,m): s.send(m); return s.read()
    def call(s,name,args,id=5): return s.ask({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}})
def norm(x):
    t=json.dumps(x,sort_keys=True)
    t=re.sub(r'\\*"(elapsedMs|startedMs|durationMs|cpuPercent|memoryBytes|processCount|diskBytes|diskFreeableBytes)\\*": ?[\d.]+',r'\1',t); t=re.sub(r'20\d\d-[\d-]+T[\d:]+Z','TIME',t); t=re.sub(r'sbx-[a-z]+-[a-z]+(-\d+)?','SBX',t); t=re.sub(r'192\.168\.64\.\d+','ADDR',t); t=re.sub(r'\d{8}-\d{6}','STAMP',t); return re.sub(r'"version": "[^"]*"','V',t)
def content(m):  # the text part is the same JSON in another key order
    try:
        for c in m["result"]["content"]: c["text"]=json.loads(c["text"])
    except Exception: pass
    return m
same=bad=0
def cmp(what,a,b):
    global same,bad
    a,b=content(a),content(b)
    if norm(a)==norm(b): same+=1
    else: bad+=1; print("DIFFERENT",what,"\n  go   ",norm(a)[:420],"\n  blood",norm(b)[:420])
init=lambda v,n="agent-x":{"jsonrpc":"2.0","id":"a","method":"initialize","params":{"protocolVersion":v,"capabilities":{},"clientInfo":{"name":n,"version":"1"}}}
for args in ([],["--read-only"],["--sandbox-only"]):
    g,b=S(G,args),S(B,args); cmp("tools "+str(args),g.ask({"jsonrpc":"2.0","id":1,"method":"tools/list"}),b.ask({"jsonrpc":"2.0","id":1,"method":"tools/list"}))
    if args: cmp("hidden tool",g.call("container_control",{"name":"x","action":"stop"}),b.call("container_control",{"name":"x","action":"stop"}))
    [x.p.stdin.close() or x.p.wait(5) for x in (g,b)]
subprocess.run(["container","run","-d","--name","cmpweb","-p","18090:80","nginx:alpine"],capture_output=True)
g,b=S(G),S(B)
for v in ("2025-06-18","2024-11-05","2025-03-26","9999"): cmp("init "+v,g.ask(init(v)),b.ask(init(v)))
for m in ('{oops','[]','{"jsonrpc":"2.0","id":1,"method":"nope"}','{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"nope"}}','{"jsonrpc":"2.0","id":1}','{"jsonrpc":"2.0","id":"x\\"y","method":"ping"}','{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"sandbox_list"}}'): cmp(m,g.ask(m),b.ask(m))
for m in ('','{"jsonrpc":"2.0","method":"notifications/initialized"}','{"jsonrpc":"2.0","id":4,"result":{}}'): g.send(m); b.send(m)
T=[("fleet_status",{}),("container_logs",{"name":"cmpweb","tail":2}),("container_logs",{"name":"cmpweb","nope":1}),("container_logs",{"name":5}),("container_diagnose",{"name":"cmpweb"}),("container_diagnose",{}),("container_wait",{"name":"cmpweb","port":80}),("container_wait",{"name":"cmpweb","http":"/x"}),("container_wait",{"name":"cmpweb","log":"zzz","timeoutSeconds":1}),("container_control",{"name":"cmpweb","action":"jump"}),("container_control",{"name":"cmpweb","action":"start"}),
 ("sandbox_run",{"script":"echo hi; exit 2"}),("sandbox_run",{"command":["cat"],"stdin":"päth\n\"q\""}),("sandbox_run",{}),("sandbox_run",{"script":"a","command":["b"]}),("sandbox_run",{"script":"true","mounts":[os.path.expanduser("~")]}),("sandbox_exec",{"sandbox":"cmpweb","script":"ls"}),("sandbox_delete",{"sandbox":"cmpweb"}),("sandbox_delete",{"sandbox":"nope"}),("sandbox_list",{"x":1})]
for n,a in T: cmp(n+" "+json.dumps(a),g.call(n,a),b.call(n,a))
def life(s,tag):
    out=[]; r=s.call("sandbox_create",{"name":"life-"+tag,"purpose":"t","ttlMinutes":5}); out.append(r)
    for n,a in [("sandbox_write_file",{"path":"/a b/ü.txt","content":"x\n"*3+"end"}),("sandbox_read_file",{"path":"/a b/ü.txt"}),("sandbox_read_file",{"path":"/a b/ü.txt","maxBytes":3}),("sandbox_exec",{"script":"yes | head -c 200000; exit 5"}),("sandbox_exec",{"script":"echo a; sleep 30","timeoutSeconds":1}),("sandbox_snapshot",{"image":"cmpsnap:"+tag}),("sandbox_snapshot",{"image":"cmpsnap:"+tag})]: out.append(s.call(n,{"sandbox":"life-"+tag,**a}))
    ps=subprocess.run(["container","exec","life-"+tag,"sh","-c","ls /proc/*/cmdline | wc -l; cat /proc/*/cmdline | tr '\\0' ' ' | grep -c 'sleep 30'"],capture_output=True,text=True).stdout.split(); out.append({"left":ps[1]}); out.append(s.call("sandbox_list",{})); out.append(s.call("sandbox_delete",{"sandbox":"life-"+tag})); return json.loads(json.dumps(out).replace("life-"+tag,"life").replace("cmpsnap:"+tag,"cmpsnap"))
for i,(x,y) in enumerate(zip(life(g,"go"),life(b,"bl"))): cmp("life %d"%i,x,y)
# a slow call must not hold up others, cancelling stops it, and nothing answers it
for s,tag in ((g,"go"),(b,"blood")):
    s.call("sandbox_create",{"name":"slow-"+tag[:2]}); s.send({"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"sandbox_exec","arguments":{"sandbox":"slow-"+tag[:2],"script":"sleep 77"}}}); time.sleep(.4)
    t=time.time(); first=s.ask({"jsonrpc":"2.0","id":8,"method":"ping"})["id"]; ping=(time.time()-t)*1000
    s.send({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":7}}); time.sleep(1.2)
    n=subprocess.run(["container","exec","slow-"+tag[:2],"sh","-c","cat /proc/*/cmdline | tr '\\0' ' ' | grep -c 'sleep 77'"],capture_output=True,text=True).stdout.strip()
    # end of input in the middle of a one-off sandbox: it must still be deleted
    s.send({"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"sandbox_run","arguments":{"script":"sleep 60"}}}); time.sleep(1.2); s.p.stdin.close(); t=time.time(); rest=s.p.stdout.read(); s.p.wait(20)
    print(tag,"ping during slow call",round(ping,1),"ms, first answer",first,", processes left after cancel (this grep counts itself):",n,", ended",round(time.time()-t,2),"s after input closed, late answers:",repr(rest),"exit",s.p.returncode)
left=subprocess.run("container list -a -q; container image list | grep cmpsnap",shell=True,capture_output=True,text=True).stdout.split("\n")
print("same",same,"different",bad,"| left:",[l for l in left if l])
subprocess.run("container delete -f cmpweb slow-go slow-bl; container image delete cmpsnap:go cmpsnap:bl",shell=True,capture_output=True)
