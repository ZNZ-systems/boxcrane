package ops_test

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
	"github.com/pzep1/lazycontainer/internal/ops/opstest"
)

func wantCode(t *testing.T, err error, code string) {
	t.Helper()
	if err == nil {
		t.Fatalf("expected a %s error", code)
	}
	if got := ops.AsError(err).Code; got != code {
		t.Fatalf("code = %s (%v), want %s", got, err, code)
	}
}

func TestSandboxLifecycle(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	o, cli := opstest.New()
	sandbox, err := o.CreateSandbox(ctx, ops.SandboxRequest{Mounts: []string{dir + ":ro"}, TTL: 10 * time.Minute, Offline: true, Memory: "2G", Purpose: "a\nb"})
	if err != nil {
		t.Fatal(err)
	}
	real, _ := filepath.EvalSymlinks(dir)
	call := strings.Join(cli.Called("run")[0], " ")
	for _, want := range []string{
		"--rm", "--volume " + real + ":/workspace:ro", "--workdir /workspace", "--network none", "--memory 2G",
		"dev.lazycontainer.owner=tester", "dev.lazycontainer.purpose=a b", "sleep 600 &",
	} {
		if !strings.Contains(call, want) {
			t.Errorf("run is missing %q: %s", want, call)
		}
	}
	list, err := o.Sandboxes(ctx)
	if err != nil || len(list) != 1 || list[0].Name != sandbox.Name || list[0].Sandbox.Owner != "tester" {
		t.Fatalf("sandboxes = %+v, %v", list, err)
	}
	if err := o.DeleteSandbox(ctx, sandbox.Name); err != nil {
		t.Fatal(err)
	}
	if list, _ = o.Sandboxes(ctx); len(list) != 0 {
		t.Fatalf("still there: %+v", list)
	}
}

// The promise that matters most: sandbox operations never reach a container the
// person made.
func TestSandboxOperationsRefuseOtherContainers(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New(opstest.Container("postgres", "running"))
	_, err := o.ExecSandbox(ctx, ops.ExecRequest{Name: "postgres", Command: []string{"rm", "-rf", "/"}})
	wantCode(t, err, ops.CodeNotSandbox)
	wantCode(t, o.DeleteSandbox(ctx, "postgres"), ops.CodeNotSandbox)
	wantCode(t, o.WriteFile(ctx, "postgres", "/x", strings.NewReader("x")), ops.CodeNotSandbox)
	_, _, err = o.ReadFile(ctx, "postgres", "/etc/passwd", 0)
	wantCode(t, err, ops.CodeNotSandbox)
	_, err = o.SnapshotSandbox(ctx, "postgres", "")
	wantCode(t, err, ops.CodeNotSandbox)
	if removed, err := o.DeleteSandboxes(ctx, ""); err != nil || len(removed) != 0 {
		t.Fatalf("deleted %v, %v", removed, err)
	}
	if len(cli.Calls) != 0 {
		t.Fatalf("the CLI was called: %v", cli.Calls)
	}
}

func TestSandboxRejectsDangerousAndInvalidRequests(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("no home folder")
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(home, link); err != nil {
		t.Fatal(err)
	}
	for name, req := range map[string]ops.SandboxRequest{
		"home folder":         {Mounts: []string{home}},
		"tilde":               {Mounts: []string{"~"}},
		"above home":          {Mounts: []string{filepath.Dir(home)}},
		"root":                {Mounts: []string{"/"}},
		"home behind a link":  {Mounts: []string{link}},
		"missing folder":      {Mounts: []string{"/does/not/exist"}},
		"relative guest path": {Mounts: []string{t.TempDir() + ":work"}},
		"second without path": {Mounts: []string{t.TempDir(), t.TempDir()}},
		"too long":            {TTL: 48 * time.Hour},
		"flag as name":        {Name: "--privileged"},
		"another letter case": {Mounts: []string{strings.ToLower(home)}},
		"the data volume":     {Mounts: []string{"/System/Volumes/Data" + home}},
		"bad env":             {Env: []string{"NOVALUE"}},
	} {
		if len(req.Mounts) == 1 && filepath.IsAbs(req.Mounts[0]) && name != "missing folder" {
			if _, err := os.Stat(req.Mounts[0]); err != nil {
				continue // this system has no such second name for the folder
			}
		}
		o, cli := opstest.New()
		if _, err := o.CreateSandbox(context.Background(), req); err == nil {
			t.Errorf("%s was accepted", name)
		} else if got := ops.AsError(err).Code; got != ops.CodeInvalid {
			t.Errorf("%s: code %s", name, got)
		}
		if len(cli.Called("run")) != 0 {
			t.Errorf("%s: a container was started", name)
		}
	}
}

func TestExecReportsFailuresAsResults(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	var recorded []ops.Activity
	o.Record = func(a ops.Activity) { recorded = append(recorded, a) }

	cli.OnExec = func(ctx context.Context, _ string, command []string) (ops.Output, error) {
		if slices.Contains(command, "hang") {
			<-ctx.Done()
			return ops.Output{Stdout: []byte("partial")}, ctx.Err()
		}
		return ops.Output{Stdout: []byte(strings.Repeat("é", 500) + "END"), Stderr: []byte("oops"), ExitCode: 7}, nil
	}
	result, err := o.ExecSandbox(ctx, ops.ExecRequest{Name: sandbox.Name, Script: "make\ntest", MaxOutput: 101})
	if err != nil || result.ExitCode != 7 || result.Stderr != "oops" {
		t.Fatalf("result = %+v, %v", result, err)
	}
	if !result.Truncated || !strings.HasSuffix(result.Stdout, "END") || strings.Contains(result.Stdout, "\uFFFD") {
		t.Fatalf("clipping kept the wrong part or split a character: %q", result.Stdout)
	}
	result, err = o.ExecSandbox(ctx, ops.ExecRequest{Name: sandbox.Name, Command: []string{"hang"}, Timeout: 20 * time.Millisecond})
	if err != nil || !result.TimedOut || result.ExitCode != 124 || result.Stdout != "partial" {
		t.Fatalf("timeout = %+v, %v", result, err)
	}
	if len(recorded) != 2 || recorded[0].Command != "make test" || recorded[0].ExitCode != 7 || recorded[0].Owner != "tester" {
		t.Fatalf("recorded = %+v", recorded)
	}
}

func TestRunSandboxCleansUpEvenWhenCancelled(t *testing.T) {
	o, cli := opstest.New()
	ctx, cancel := context.WithCancel(context.Background())
	cli.OnExec = func(ctx context.Context, _ string, _ []string) (ops.Output, error) {
		cancel()
		<-ctx.Done()
		return ops.Output{}, ctx.Err()
	}
	if _, err := o.RunSandbox(ctx, ops.SandboxRequest{}, ops.ExecRequest{Command: []string{"true"}}); err == nil {
		t.Fatal("expected an error after cancelling")
	}
	if list, _ := o.Sandboxes(context.Background()); len(list) != 0 {
		t.Fatalf("left behind: %+v", list)
	}
}

func TestDeleteMineLeavesOthers(t *testing.T) {
	ctx := context.Background()
	o, _ := opstest.New()
	mine, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	o.Owner = "somebody"
	theirs, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	removed, err := o.DeleteSandboxes(ctx, "tester")
	if err != nil || !slices.Equal(removed, []string{mine.Name}) {
		t.Fatalf("removed %v, %v", removed, err)
	}
	if list, _ := o.Sandboxes(ctx); len(list) != 1 || list[0].Name != theirs.Name {
		t.Fatalf("left %+v", list)
	}
}

func listening(t *testing.T, url string) containercli.Container {
	t.Helper()
	host, port, err := net.SplitHostPort(strings.TrimPrefix(url, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	number, _ := strconv.Atoi(port)
	c := opstest.Container("web", "running")
	c.Status.Networks = []containercli.Network{{Network: "default", IPv4Address: host + "/24"}}
	c.Configuration.PublishedPorts = []containercli.Port{{HostPort: 8080, ContainerPort: number, Proto: "tcp"}}
	return c
}

func TestWaitConditions(t *testing.T) {
	ctx := context.Background()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/broken" {
			w.WriteHeader(http.StatusBadGateway)
		}
	}))
	defer server.Close()
	web := listening(t, server.URL)
	o, cli := opstest.New(web, opstest.Container("done", "stopped"))
	cli.Logs["web"] = "booting\nready to accept connections\n"
	port := web.Configuration.PublishedPorts[0].ContainerPort

	for name, req := range map[string]ops.WaitRequest{
		"running by default": {Name: "web"},
		"stopped":            {Name: "done", State: "stopped"},
		"port":               {Name: "web", Port: port},
		"http":               {Name: "web", HTTP: "/health"},
		"log":                {Name: "web", Log: "ready .* connections"},
		"removed is stopped": {Name: "gone", State: "stopped"},
	} {
		if _, err := o.Wait(ctx, req); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
	_, err := o.Wait(ctx, ops.WaitRequest{Name: "web", HTTP: "/broken", Timeout: 50 * time.Millisecond})
	wantCode(t, err, ops.CodeTimeout)
	_, err = o.Wait(ctx, ops.WaitRequest{Name: "web", Port: 1, Log: "x"})
	wantCode(t, err, ops.CodeInvalid)
	_, err = o.Wait(ctx, ops.WaitRequest{Name: "nope"})
	wantCode(t, err, ops.CodeNotFound)
}

func TestDiagnose(t *testing.T) {
	ctx := context.Background()
	server := httptest.NewServer(http.NotFoundHandler())
	healthy := listening(t, server.URL)
	o, cli := opstest.New(healthy, opstest.Container("dead", "stopped"))
	cli.Logs["dead"] = "starting\nFATAL: cannot open database\n"
	cli.Logs["dead boot"] = "Out of memory: Killed process 42 (java)\n"

	report := func(name string) string {
		d, err := o.Diagnose(ctx, name)
		if err != nil {
			t.Fatal(err)
		}
		var text []string
		for _, f := range d.Findings {
			text = append(text, f.Level+" "+f.Message+" "+f.Hint)
		}
		return strings.Join(text, "\n")
	}
	if got := report("web"); !strings.Contains(got, "accepts connections") || strings.Contains(got, "problem") {
		t.Errorf("healthy container: %s", got)
	}
	server.Close()
	if got := report("web"); !strings.Contains(got, "Nothing accepts connections") || !strings.Contains(got, "0.0.0.0") {
		t.Errorf("closed port: %s", got)
	}
	got := report("dead")
	for _, want := range []string{"not running", "cannot open database", "ran out of memory"} {
		if !strings.Contains(got, want) {
			t.Errorf("dead container: missing %q in %s", want, got)
		}
	}
}

func TestErrorsAreRecognised(t *testing.T) {
	for _, tt := range [][2]string{
		{`exec: "container": executable file not found in $PATH`, ops.CodeCLIMissing},
		{"Error: get failed: container web not found", ops.CodeNotFound},
		{"Error: XPC connection error. Ensure container system service has been started", ops.CodeServicesStopped},
		{"Error: something else", ops.CodeFailed},
	} {
		if got := ops.AsError(errors.New(tt[0])); got.Code != tt[1] {
			t.Errorf("%q: %s, want %s", tt[0], got.Code, tt[1])
		}
	}
	if got := ops.AsError(errors.New("container start: exit status 1: Error: bad thing\nmore")); got.Message != "bad thing" {
		t.Errorf("message = %q", got.Message)
	}
	if ops.ExitCode(nil) != 0 || ops.ExitCode(errors.New("x")) != 1 || ops.ExitCode(context.DeadlineExceeded) != 4 {
		t.Error("exit codes changed; they are part of the contract")
	}
}

func TestEventsReportChanges(t *testing.T) {
	o, cli := opstest.New(opstest.Container("web", "running"))
	ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
	defer cancel()
	go func() {
		time.Sleep(60 * time.Millisecond)
		_, _ = cli.Command(ctx, []string{"stop", "web"})
		_, _ = cli.Command(ctx, []string{"run", "--name", "new"})
	}()
	var got []string
	if err := o.Events(ctx, 20*time.Millisecond, func(e ops.Event) { got = append(got, e.Type+" "+e.Container) }); err != nil {
		t.Fatal(err)
	}
	slices.Sort(got)
	if want := []string{"created new", "started new", "stopped web"}; !slices.Equal(got, want) {
		t.Fatalf("events = %v, want %v", got, want)
	}
}

func TestControl(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New(opstest.Container("web", "running"))
	if c, err := o.Control(ctx, "web", "restart"); err != nil || c.State != "running" || len(cli.Calls) != 2 {
		t.Fatalf("restart: %+v %v %v", c, err, cli.Calls)
	}
	if c, err := o.Control(ctx, "web", "stop"); err != nil || c.State != "stopped" {
		t.Fatalf("stop: %+v %v", c, err)
	}
	_, err := o.Control(ctx, "web", "delete")
	wantCode(t, err, ops.CodeInvalid)
}

func TestHomeIsProtectedWhateverHomeSays(t *testing.T) {
	account, err := user.Current()
	if err != nil {
		t.Skip("no user database")
	}
	for _, value := range []string{"", "/tmp"} {
		t.Setenv("HOME", value)
		o, _ := opstest.New()
		if _, err := o.CreateSandbox(context.Background(), ops.SandboxRequest{Mounts: []string{account.HomeDir}}); err == nil {
			t.Errorf("the home folder was mounted with HOME=%q", value)
		}
	}
}

func TestInterruptedCommandIsStoppedInside(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	cli.OnExec = func(ctx context.Context, _ string, _ []string) (ops.Output, error) {
		<-ctx.Done()
		return ops.Output{}, ctx.Err()
	}
	if _, err := o.ExecSandbox(ctx, ops.ExecRequest{Name: sandbox.Name, Command: []string{"x"}, Timeout: time.Millisecond}); err != nil {
		t.Fatal(err)
	}
	calls := cli.Called("exec")
	mark := calls[0][2]
	if last := calls[len(calls)-1]; len(calls) != 2 || last[len(last)-1] != mark || !strings.HasPrefix(mark, "LAZYCONTAINER_RUN=") {
		t.Fatalf("nothing was stopped: %q", calls)
	}
}

func TestEndlessOutputStaysSmall(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	real := o.Exec
	o.Exec = func(ctx context.Context, streams ops.Streams, args ...string) (ops.Output, error) {
		if args[0] != "exec" {
			return real(ctx, streams, args...)
		}
		chunk := []byte(strings.Repeat("y\n", 32*1024))
		for range 2000 { // 128 MB
			_, _ = streams.Out.Write(chunk)
		}
		return ops.Output{}, nil
	}
	_ = cli
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	result, err := o.ExecSandbox(ctx, ops.ExecRequest{Name: sandbox.Name, Command: []string{"yes"}})
	runtime.ReadMemStats(&after)
	if err != nil || !result.Truncated || len(result.Stdout) > 70*1024 {
		t.Fatalf("kept %d bytes, %v", len(result.Stdout), err)
	}
	if used := after.TotalAlloc - before.TotalAlloc; used > 16<<20 {
		t.Fatalf("used %d MB to keep 64 KB", used>>20)
	}
}

func TestCancelledCreateLeavesNothing(t *testing.T) {
	o, cli := opstest.New()
	real := o.Exec
	ctx, cancel := context.WithCancel(context.Background())
	o.Exec = func(c context.Context, streams ops.Streams, args ...string) (ops.Output, error) {
		out, err := real(c, streams, args...)
		if args[0] == "run" { // the container exists by the time the caller gives up
			cancel()
			return out, context.Canceled
		}
		return out, err
	}
	if _, err := o.CreateSandbox(ctx, ops.SandboxRequest{}); err == nil {
		t.Fatal("expected an error")
	}
	if left, _ := cli.Containers(context.Background()); len(left) != 0 {
		t.Fatalf("left behind: %s", left[0].Name())
	}
}

func TestOverdueSandboxesAreRemovedFromOutside(t *testing.T) {
	ctx := context.Background()
	o, _ := opstest.New(opstest.Container("mine", "stopped"))
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{TTL: time.Minute})
	if list, _ := o.List(ctx); len(list) != 2 {
		t.Fatalf("a current sandbox was removed: %+v", list)
	}
	o.Now = func() time.Time { return time.Now().Add(2 * time.Minute) }
	list, err := o.List(ctx)
	if err != nil || len(list) != 1 || list[0].Name != "mine" {
		t.Fatalf("%s outlived its time, or something else was removed: %+v %v", sandbox.Name, list, err)
	}
}

func TestStoppedSandboxAndBadRequests(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	_, err := o.ExecSandbox(ctx, ops.ExecRequest{Name: sandbox.Name, Command: []string{"env"}, Env: []string{"AWS_SECRET_ACCESS_KEY"}})
	wantCode(t, err, ops.CodeInvalid) // a bare name would copy the value from the Mac
	if _, err := cli.Command(ctx, []string{"stop", sandbox.Name}); err != nil {
		t.Fatal(err)
	}
	_, _, err = o.ReadFile(ctx, sandbox.Name, "/x", 0)
	wantCode(t, err, ops.CodeNotRunning)
	wantCode(t, o.WriteFile(ctx, sandbox.Name, "/x", strings.NewReader("")), ops.CodeNotRunning)
}

func TestSnapshotNeverReplacesAnImage(t *testing.T) {
	ctx := context.Background()
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(ctx, ops.SandboxRequest{})
	real := o.Exec
	o.Exec = func(ctx context.Context, streams ops.Streams, args ...string) (ops.Output, error) {
		if args[0] == "image" {
			return ops.Output{}, nil // it exists
		}
		return real(ctx, streams, args...)
	}
	_, err := o.SnapshotSandbox(ctx, sandbox.Name, "production:latest")
	wantCode(t, err, ops.CodeInvalid)
	if len(cli.Called("commit")) != 0 {
		t.Fatal("the image was replaced")
	}
}

func TestWaitHTTPIgnoresProxiesAndRedirects(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "http://127.0.0.1:1/nowhere", http.StatusFound)
	}))
	defer server.Close()
	t.Setenv("HTTP_PROXY", "http://127.0.0.1:1")
	o, _ := opstest.New(listening(t, server.URL))
	if _, err := o.Wait(context.Background(), ops.WaitRequest{Name: "web", HTTP: "/", Timeout: time.Second}); err != nil {
		t.Fatalf("a server that redirects is up: %v", err)
	}
}
