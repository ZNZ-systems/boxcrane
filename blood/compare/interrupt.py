# Interrupts both versions at awkward moments and checks that nothing stays behind.
# Also tries the shell, files, endless output and the journal.
# python3 compare/interrupt.py GO_BINARY BLOOD_BINARY
import subprocess,time,os,signal,sys,pty,select,json
G,B=sys.argv[1],os.path.abspath(sys.argv[2]); E={**os.environ,"BOXCRANE_NO_ACTIVITY":"1","BOXCRANE_OWNER":"me"}
left=lambda:[l for l in subprocess.run(["container","list","-a","-q"],capture_output=True,text=True).stdout.split() if l]
def stop(what,cmd,sig,wait,group=False):
    p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,text=True,env=E,start_new_session=True); time.sleep(wait); t=time.time()
    (os.killpg if group else os.kill)(p.pid,sig); o,e=p.communicate(timeout=25); print(f"{what:44} exit {p.returncode:4} after {time.time()-t:.2f}s  left {left()}  {e.strip()[:60]!r}")
for n,b in (("go",G),("blood",B)):
    stop(n+" ctrl-c while the command runs",[b,"sandbox","run","--","sleep 60"],signal.SIGINT,1.2,True)
    stop(n+" SIGTERM while the command runs",[b,"sandbox","run","--json","--","sleep 60"],signal.SIGTERM,1.2)
    stop(n+" SIGTERM while the VM boots",[b,"sandbox","run","--","true"],signal.SIGTERM,.2)
    stop(n+" ctrl-c while the VM boots",[b,"sandbox","create"],signal.SIGINT,.25,True)
    p=subprocess.Popen([b,"mcp"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env=E); p.stdin.write('{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"sandbox_run","arguments":{"script":"sleep 60"}}}\n'); p.stdin.flush(); time.sleep(1.2); t=time.time(); p.send_signal(signal.SIGTERM); p.wait(20); print(f"{n+' mcp SIGTERM during a call':44} exit {p.returncode:4} after {time.time()-t:.2f}s  left {left()}")
def shell(b):
    pid,fd=pty.fork()
    if pid==0: os.environ.update(E); os.execvp(b,[b,"sandbox","shell","--image","debian:stable-slim"])
    out=b""; t=time.time(); sent=0
    while time.time()-t<8:
        r,_,_=select.select([fd],[],[],.1)
        if r:
            try: out+=os.read(fd,4096)
            except OSError: break
        if sent==0 and out.rstrip().endswith(b"#"): os.write(fd,b"tty; echo sum $((20+22)); sleep 50\n"); sent=1; mark=time.time()
        if sent==1 and time.time()-mark>.8: os.write(fd,b"\x03"); sent=2; mark=time.time()
        if sent==2 and time.time()-mark>.4: os.write(fd,b"echo still here; exit 6\n"); sent=3
    _,st=os.waitpid(pid,0); s=out.decode(errors="replace"); return {"tty":"/dev/pts" in s,"sum":"sum 42" in s,"survived ctrl-c":s.count("still here")>=2,"exit":os.waitstatus_to_exitcode(st),"left":left()}
print("go shell   ",shell(G)); print("blood shell",shell(B))
run=lambda *a,i=None:subprocess.run([B,*a],input=i,capture_output=True,text=True,env=E)
run("sandbox","create","--name","files"); data="line\n"*50000+"ünï"; w=run("sandbox","write","files","/x/y",i=data); r=run("sandbox","read","files","/x/y"); print("write/read 250 KB intact:",r.stdout==data,w.returncode,"| piped stdin:",run("sandbox","exec","files","--","wc -c",i=data).stdout.strip()=="%d"%len(data.encode()))
print("endless output:",(lambda o:(len(o["stdout"]),o.get("truncated"),o["exitCode"],"bytes left out" in o["stdout"]))(json.loads(run("sandbox","exec","files","--timeout","2s","--json","--","yes").stdout)))
subprocess.run([G,"sandbox","create","--name","other"],env={**E,"BOXCRANE_OWNER":"someone"},capture_output=True); print("rm --mine:",run("sandbox","rm","--mine").stdout.split(),"rm --all --json:",json.loads(run("sandbox","rm","--all","--json").stdout),"left",left())
j=subprocess.run([B,"sandbox","run","--","echo journal   test"],env={**os.environ,"HOME":"/tmp/boxcrane-compare","BOXCRANE_OWNER":"me"},capture_output=True,text=True)
f="/tmp/boxcrane-compare/Library/Application Support/boxcrane/activity.jsonl"; print("journal:",open(f).read().strip().split("\n")[-1],oct(os.stat(f).st_mode&0o777)) if os.path.exists(f) else print("NO JOURNAL",j)
