package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/pzep1/boxcrane/internal/ops"
	"github.com/pzep1/boxcrane/internal/ops/opstest"
)

func execute(t *testing.T, o *ops.Ops, stdin string, args ...string) (code int, stdout string, stderr string) {
	t.Helper()
	var out, errs bytes.Buffer
	code = Run(context.Background(), &Env{Stdin: strings.NewReader(stdin), Stdout: &out, Stderr: &errs, Ops: o, Version: "test"}, args)
	return code, out.String(), errs.String()
}

func TestExitCodeAndOutputPassThrough(t *testing.T) {
	o, cli := opstest.New()
	var got []string
	cli.OnExec = func(_ context.Context, _ string, command []string) (ops.Output, error) {
		got = command
		return ops.Output{Stdout: []byte("out\n"), Stderr: []byte("err\n"), ExitCode: 42}, nil
	}
	code, stdout, stderr := execute(t, o, "", "sandbox", "run", "--offline", "--", "ls", "-la")
	if code != 42 || stdout != "out\n" || stderr != "err\n" || strings.Join(got, " ") != "ls -la" {
		t.Fatalf("code %d, stdout %q, stderr %q, command %v", code, stdout, stderr, got)
	}
	code, stdout, stderr = execute(t, o, "", "sandbox", "run", "--json", "--", "cd /tmp && make")
	var result ops.ExecResult
	if err := json.Unmarshal([]byte(stdout), &result); err != nil || code != 42 || stderr != "" || result.Stdout != "out\n" || result.ExitCode != 42 {
		t.Fatalf("code %d, stdout %q, stderr %q, %v", code, stdout, stderr, err)
	}
	if strings.Join(got, "|") != "/bin/sh|-c|cd /tmp && make" {
		t.Fatalf("shell syntax was not run by a shell: %q", got)
	}
}

func TestErrorsAreJSONWhenAsked(t *testing.T) {
	o, _ := opstest.New(opstest.Container("web", "running"))
	for _, tt := range []struct {
		args []string
		code string
		exit int
	}{
		{[]string{"logs", "nope", "--json"}, ops.CodeNotFound, 3},
		{[]string{"logs", "--json"}, ops.CodeInvalid, 2},
		{[]string{"ps", "--json", "--wat"}, ops.CodeInvalid, 2},
		{[]string{"sandbox", "rm", "web", "--json"}, ops.CodeNotSandbox, 1},
		{[]string{"sandbox", "rm", "--json"}, ops.CodeInvalid, 2},
		{[]string{"--json", "logs", "nope"}, ops.CodeNotFound, 3},
		{[]string{"logs", "nope", "--json=1"}, ops.CodeNotFound, 3},
		{[]string{"nonsense", "--json"}, ops.CodeInvalid, 2},
		{[]string{"sandbox", "run", "--json", "--timeout", "0", "--", "ls"}, ops.CodeInvalid, 2},
		{[]string{"wait", "web", "--log", "never", "--timeout", "10ms", "--json"}, ops.CodeTimeout, 4},
	} {
		exit, stdout, stderr := execute(t, o, "", tt.args...)
		var answer struct{ Error ops.Error }
		if err := json.Unmarshal([]byte(stderr), &answer); err != nil {
			t.Errorf("%v: stderr is not JSON: %q", tt.args, stderr)
			continue
		}
		if exit != tt.exit || answer.Error.Code != tt.code || stdout != "" {
			t.Errorf("%v: exit %d code %s stdout %q", tt.args, exit, answer.Error.Code, stdout)
		}
	}
}

func TestFlagsWorkAnywhere(t *testing.T) {
	o, cli := opstest.New(opstest.Container("web", "running"))
	cli.Logs["web"] = "one\ntwo\n"
	for _, args := range [][]string{{"logs", "web", "--grep", "tw"}, {"logs", "--grep=tw", "web"}} {
		if code, stdout, stderr := execute(t, o, "", args...); code != 0 || stdout != "two\n" {
			t.Errorf("%v: %d %q %q", args, code, stdout, stderr)
		}
	}
}

func TestEveryCommandHasHelp(t *testing.T) {
	o, cli := opstest.New()
	check := func(args ...string) {
		if code, stdout, _ := execute(t, o, "", append(args, "--help")...); code != 0 || !strings.Contains(stdout, "Usage:") {
			t.Errorf("%v --help: %d %q", args, code, stdout)
		}
	}
	for _, c := range commands() {
		check(c.name)
	}
	for _, c := range sandboxCommands() {
		check("sandbox", c.name)
	}
	if len(cli.Calls) != 0 {
		t.Fatalf("asking for help ran something: %v", cli.Calls)
	}
}

// The guide is what agents act on, so it must not mention options that do not
// exist.
func TestGuideMatchesTheCommands(t *testing.T) {
	o, _ := opstest.New()
	for _, line := range strings.Split(guide, "\n") {
		line = strings.TrimSpace(line)
		if !strings.HasPrefix(line, "boxcrane ") {
			continue
		}
		words := strings.Fields(line)[1:]
		name := words[:1]
		if words[0] == "sandbox" {
			name = words[:2]
		}
		code, help, _ := execute(t, o, "", append(append([]string{}, name...), "--help")...)
		if code != 0 {
			t.Errorf("the guide uses an unknown command: %s", line)
			continue
		}
		for _, word := range words {
			if word == "--" {
				break
			}
			if strings.HasPrefix(word, "--") && !strings.Contains(help, word) {
				t.Errorf("the guide uses %s, which %v does not have", word, name)
			}
		}
	}
	var asJSON map[string]string
	if _, stdout, _ := execute(t, o, "", "guide", "--json"); json.Unmarshal([]byte(stdout), &asJSON) != nil || asJSON["guide"] != guide {
		t.Error("guide --json is not JSON")
	}
	if _, stdout, _ := execute(t, o, "", "guide", "--skill"); !strings.HasPrefix(stdout, "---\nname: boxcrane\n") {
		t.Error("the skill has no front matter")
	}
}

func TestUpAndDown(t *testing.T) {
	dir := t.TempDir()
	compose := "name: shop\nservices:\n  web:\n    image: nginx\n    depends_on: [db]\n  db:\n    image: postgres\n"
	if err := os.WriteFile(filepath.Join(dir, "compose.yaml"), []byte(compose), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Chdir(dir)
	o, _ := opstest.New()
	if code, stdout, stderr := execute(t, o, "", "up"); code != 0 || stdout != "db: starting\ndb: started\nweb: starting\nweb: started\n" {
		t.Fatalf("up: %d %q %q", code, stdout, stderr)
	}
	if _, stdout, _ := execute(t, o, "", "up", "web"); stdout != "db: already running\nweb: already running\n" {
		t.Fatalf("second up: %q", stdout)
	}
	if code, stdout, stderr := execute(t, o, "", "down"); code != 0 || stdout != "web: removed\ndb: removed\n" {
		t.Fatalf("down: %d %q %q", code, stdout, stderr)
	}
	if code, _, _ := execute(t, o, "", "up", "nope"); code != 3 {
		t.Fatalf("unknown service: exit %d", code)
	}
}

func TestPublishedGuideIsCurrent(t *testing.T) {
	published, err := os.ReadFile(filepath.Join("..", "..", "docs", "agent-guide.md"))
	if err != nil {
		t.Fatal(err)
	}
	if string(published) != guide {
		t.Fatal("docs/agent-guide.md is out of date. Run: go run ./cmd/boxcrane guide > docs/agent-guide.md")
	}
}

func TestEarlierVariableNamesStillWork(t *testing.T) {
	t.Setenv("BOXCRANE_NO_ACTIVITY", "")
	t.Setenv("LAZYCONTAINER_NO_ACTIVITY", "1")
	if NewOps().Record != nil {
		t.Fatal("recording was turned off under the earlier name, and is on again")
	}
}
