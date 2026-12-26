package ops

import (
	"context"
	"fmt"
	"io"
	"math/rand/v2"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// A sandbox is a throwaway Linux VM for running code you do not want on your
// Mac. It is an ordinary container with labels, so every other tool sees it too.
// It removes itself when its time is up, even if nothing is left to clean up
// after it: its main process simply ends and the CLI deletes the container.

const (
	labelSandbox = "dev.lazycontainer.sandbox"
	labelOwner   = "dev.lazycontainer.owner"
	labelExpires = "dev.lazycontainer.expires"
	labelPurpose = "dev.lazycontainer.purpose"

	DefaultImage = "debian:stable-slim"
	Workspace    = "/workspace"

	defaultTTL = time.Hour
	maxTTL     = 24 * time.Hour

	defaultExecTimeout = 2 * time.Minute
	defaultMaxOutput   = 64 * 1024
)

// SandboxLabel is what a container's labels say about it being a sandbox.
type SandboxLabel struct {
	Owner     string `json:"owner,omitempty"`
	Purpose   string `json:"purpose,omitempty"`
	ExpiresAt string `json:"expiresAt,omitempty"`
}

func sandboxLabel(c containercli.Container) *SandboxLabel {
	labels := c.Configuration.Labels
	if labels[labelSandbox] != "true" {
		return nil
	}
	return &SandboxLabel{Owner: labels[labelOwner], Purpose: labels[labelPurpose], ExpiresAt: labels[labelExpires]}
}

// SandboxOf reports whether a container is a sandbox, and whose.
func SandboxOf(c containercli.Container) (SandboxLabel, bool) {
	if label := sandboxLabel(c); label != nil {
		return *label, true
	}
	return SandboxLabel{}, false
}

// SandboxRequest describes the VM to create. The zero value is useful.
type SandboxRequest struct {
	Name    string
	Image   string
	Mounts  []string // host[:guest][:ro]; the first defaults to /workspace
	Env     []string // KEY=VALUE
	CPUs    int
	Memory  string // for example 2G
	TTL     time.Duration
	Offline bool // no network at all
	Purpose string
}

type Sandbox struct {
	Name      string   `json:"name"`
	Image     string   `json:"image"`
	Address   string   `json:"address,omitempty"`
	Workdir   string   `json:"workdir"`
	Mounts    []string `json:"mounts,omitempty"`
	Offline   bool     `json:"offline"`
	ExpiresAt string   `json:"expiresAt"`
	StartedMs int64    `json:"startedMs"`
}

var (
	sandboxName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,40}$`)

	adjectives = strings.Fields("amber brisk calm clever cosmic crisp dusty eager fuzzy gentle golden happy jolly keen lucky mellow misty nimble proud quiet rapid shiny silent sunny swift tidy vivid witty")
	animals    = strings.Fields("badger beaver crane dolphin falcon ferret finch gecko heron ibis koala lemur lynx marlin mole newt otter owl panda pelican puffin quail raven seal stoat tapir walrus wombat")
)

func randomSandboxName() string {
	return "sbx-" + adjectives[rand.IntN(len(adjectives))] + "-" + animals[rand.IntN(len(animals))]
}

// CreateSandbox boots a VM and returns once commands can run in it.
func (o *Ops) CreateSandbox(ctx context.Context, req SandboxRequest) (Sandbox, error) {
	ttl := req.TTL
	if ttl == 0 {
		ttl = defaultTTL
	}
	if ttl < time.Second || ttl > maxTTL {
		return Sandbox{}, fail(CodeInvalid, "", "the lifetime must be between 1s and %s", maxTTL)
	}
	image := req.Image
	if image == "" {
		image = DefaultImage
	}
	mounts, workdir, err := resolveMounts(req.Mounts)
	if err != nil {
		return Sandbox{}, err
	}
	for _, entry := range req.Env {
		if name, _, ok := strings.Cut(entry, "="); !ok || name == "" {
			return Sandbox{}, fail(CodeInvalid, "", "environment entries look like KEY=VALUE, not %q", entry)
		}
	}

	name := req.Name
	if name == "" {
		taken := map[string]bool{}
		if list, err := o.containers(ctx); err == nil {
			for _, c := range list {
				taken[c.Name()] = true
			}
		}
		for name = randomSandboxName(); taken[name]; {
			name = fmt.Sprintf("%s-%d", randomSandboxName(), rand.IntN(1000))
		}
	} else if !sandboxName.MatchString(name) {
		return Sandbox{}, fail(CodeInvalid, "", "sandbox names use lowercase letters, digits and dashes, not %q", name)
	}

	started := o.Now()
	expires := started.Add(ttl).UTC().Format(time.RFC3339)
	args := []string{
		"run", "--detach", "--rm", "--name", name, "--workdir", workdir,
		"--label", labelSandbox + "=true",
		"--label", labelExpires + "=" + expires,
	}
	if o.Owner != "" {
		args = append(args, "--label", labelOwner+"="+o.Owner)
	}
	if req.Purpose != "" {
		args = append(args, "--label", labelPurpose+"="+oneLine(req.Purpose, 120))
	}
	for _, mount := range mounts {
		args = append(args, "--volume", mount)
	}
	for _, entry := range req.Env {
		args = append(args, "--env", entry)
	}
	if req.CPUs > 0 {
		args = append(args, "--cpus", strconv.Itoa(req.CPUs))
	}
	if req.Memory != "" {
		args = append(args, "--memory", req.Memory)
	}
	if req.Offline {
		args = append(args, "--network", "none")
	}
	// The main process is a timer. When it ends, --rm removes the container.
	args = append(args, "--entrypoint", "/bin/sh", image, "-c",
		fmt.Sprintf(`trap "exit 0" TERM INT; sleep %d & wait $!`, int(ttl.Seconds())))

	if _, err := o.command(ctx, nil, args...); err != nil {
		return Sandbox{}, AsError(err)
	}
	sandbox := Sandbox{
		Name: name, Image: image, Workdir: workdir, Mounts: mounts, Offline: req.Offline,
		ExpiresAt: expires, StartedMs: o.Now().Sub(started).Milliseconds(),
	}
	if c, err := o.find(ctx, name); err == nil {
		sandbox.Address = c.IP()
	}
	return sandbox, nil
}

// resolveMounts turns host paths into absolute ones and refuses the two that
// would hand over everything: the home folder and the filesystem root.
func resolveMounts(requested []string) ([]string, string, error) {
	workdir := "/"
	var mounts []string
	for i, spec := range requested {
		mode := ""
		if trimmed, found := strings.CutSuffix(spec, ":ro"); found {
			spec, mode = trimmed, ":ro"
		}
		host, guest, _ := strings.Cut(spec, ":")
		if guest == "" {
			if i > 0 {
				return nil, "", fail(CodeInvalid, "Write it as host:guest", "only the first mount can leave out where it goes")
			}
			guest = Workspace
		}
		if !filepath.IsAbs(guest) {
			return nil, "", fail(CodeInvalid, "", "the path inside the sandbox must be absolute, not %q", guest)
		}
		home, _ := os.UserHomeDir()
		if host == "~" || strings.HasPrefix(host, "~/") {
			host = home + host[1:]
		}
		absolute, err := filepath.Abs(host)
		if err != nil {
			return nil, "", fail(CodeInvalid, "", "cannot resolve %q: %v", host, err)
		}
		if resolved, err := filepath.EvalSymlinks(absolute); err == nil {
			absolute = resolved
		} else {
			return nil, "", fail(CodeInvalid, "", "there is no folder at %s", absolute)
		}
		if resolvedHome, err := filepath.EvalSymlinks(home); err == nil {
			home = resolvedHome
		}
		if rel, err := filepath.Rel(absolute, home); err == nil && !strings.HasPrefix(rel, "..") {
			return nil, "", fail(CodeInvalid, "Mount just the project folder", "refusing to mount %s: it contains your whole home folder", absolute)
		}
		if i == 0 {
			workdir = guest
		}
		mounts = append(mounts, absolute+":"+guest+mode)
	}
	return mounts, workdir, nil
}

func oneLine(value string, limit int) string {
	value = strings.Join(strings.Fields(value), " ")
	if runes := []rune(value); len(runes) > limit {
		value = string(runes[:limit])
	}
	return value
}

// sandbox finds a container and makes sure it is one of ours. Everything that
// changes a sandbox goes through here, so a wrong name can never reach a
// container somebody cares about.
func (o *Ops) sandbox(ctx context.Context, name string) (containercli.Container, error) {
	c, err := o.find(ctx, name)
	if err != nil {
		return c, err
	}
	if sandboxLabel(c) == nil {
		return c, fail(CodeNotSandbox, "Sandbox commands only touch containers made with: lazycontainer sandbox create", "%s is not a sandbox", name)
	}
	return c, nil
}

// ExecRequest is one command to run in a sandbox.
type ExecRequest struct {
	Name      string
	Command   []string // program and arguments
	Script    string   // or a shell script, run with sh -c
	Stdin     io.Reader
	Workdir   string
	Env       []string
	Timeout   time.Duration
	MaxOutput int // bytes kept of stdout and of stderr

	// Stdout and Stderr receive output as it happens. The result then leaves
	// them out.
	Stdout io.Writer
	Stderr io.Writer
	TTY    bool
}

// ExecResult is how it went. A failing command is a result, not an error.
type ExecResult struct {
	Sandbox    string `json:"sandbox"`
	ExitCode   int    `json:"exitCode"`
	Stdout     string `json:"stdout"`
	Stderr     string `json:"stderr"`
	DurationMs int64  `json:"durationMs"`
	TimedOut   bool   `json:"timedOut,omitempty"`
	Truncated  bool   `json:"truncated,omitempty"`
}

// ExecSandbox runs a command and waits for it.
func (o *Ops) ExecSandbox(ctx context.Context, req ExecRequest) (ExecResult, error) {
	command := req.Command
	if req.Script != "" {
		if len(command) > 0 {
			return ExecResult{}, fail(CodeInvalid, "", "give a command or a script, not both")
		}
		command = []string{"/bin/sh", "-c", req.Script}
	}
	if len(command) == 0 {
		return ExecResult{}, fail(CodeInvalid, "", "there is no command to run")
	}
	c, err := o.sandbox(ctx, req.Name)
	if err != nil {
		return ExecResult{}, err
	}
	if c.State() != "running" {
		return ExecResult{}, fail(CodeNotRunning, "Create a new one", "sandbox %s has ended", req.Name)
	}
	timeout := req.Timeout
	if timeout <= 0 {
		timeout = defaultExecTimeout
	}
	limit := req.MaxOutput
	if limit <= 0 {
		limit = defaultMaxOutput
	}

	args := []string{"exec"}
	if req.Stdin != nil {
		args = append(args, "--interactive")
	}
	if req.TTY {
		args = append(args, "--tty")
	}
	if req.Workdir != "" {
		args = append(args, "--workdir", req.Workdir)
	}
	for _, entry := range req.Env {
		args = append(args, "--env", entry)
	}
	args = append(append(args, req.Name), command...)

	started := o.Now()
	runCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	out, err := o.Exec(runCtx, Streams{In: req.Stdin, Out: req.Stdout, Err: req.Stderr}, args...)
	result := ExecResult{Sandbox: req.Name, ExitCode: out.ExitCode, DurationMs: o.Now().Sub(started).Milliseconds()}
	if err != nil {
		if runCtx.Err() != context.DeadlineExceeded || ctx.Err() != nil {
			return ExecResult{}, AsError(err)
		}
		result.TimedOut = true
		result.ExitCode = 124 // what timeout(1) uses
	}
	var cutOut, cutErr bool
	result.Stdout, cutOut = clip(out.Stdout, limit)
	result.Stderr, cutErr = clip(out.Stderr, limit)
	result.Truncated = cutOut || cutErr
	if o.Record != nil {
		shown := strings.Join(command, " ")
		if req.Script != "" {
			shown = req.Script
		}
		o.Record(Activity{
			Time: started, Owner: o.Owner, Sandbox: req.Name, Command: oneLine(shown, 500),
			ExitCode: result.ExitCode, DurationMs: result.DurationMs,
		})
	}
	return result, nil
}

// Activity is one command that ran in a sandbox.
type Activity struct {
	Time       time.Time `json:"time"`
	Owner      string    `json:"owner,omitempty"`
	Sandbox    string    `json:"sandbox"`
	Command    string    `json:"command"`
	ExitCode   int       `json:"exitCode"`
	DurationMs int64     `json:"durationMs"`
}

// clip keeps the start and the end of long output. Errors are usually at the
// end, and what led to them at the start.
func clip(data []byte, limit int) (string, bool) {
	if len(data) <= limit {
		return strings.ToValidUTF8(string(data), "\uFFFD"), false
	}
	head, end := limit/2, len(data)-limit/2
	for head > 0 && !utf8.RuneStart(data[head]) {
		head--
	}
	for end < len(data) && !utf8.RuneStart(data[end]) {
		end++
	}
	return strings.ToValidUTF8(string(data[:head]), "\uFFFD") +
		fmt.Sprintf("\n… %d bytes left out …\n", end-head) +
		strings.ToValidUTF8(string(data[end:]), "\uFFFD"), true
}

// RunSandbox runs one command in a fresh sandbox and deletes it afterwards.
func (o *Ops) RunSandbox(ctx context.Context, create SandboxRequest, run ExecRequest) (ExecResult, error) {
	sandbox, err := o.CreateSandbox(ctx, create)
	if err != nil {
		return ExecResult{}, err
	}
	defer func() {
		// Clean up even when the caller has already given up.
		cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
		defer cancel()
		_ = o.DeleteSandbox(cleanup, sandbox.Name)
	}()
	run.Name = sandbox.Name
	return o.ExecSandbox(ctx, run)
}

// Sandboxes lists the sandboxes that exist now.
func (o *Ops) Sandboxes(ctx context.Context) ([]Container, error) {
	all, err := o.List(ctx)
	if err != nil {
		return nil, err
	}
	out := []Container{}
	for _, c := range all {
		if c.Sandbox != nil {
			out = append(out, c)
		}
	}
	return out, nil
}

func (o *Ops) DeleteSandbox(ctx context.Context, name string) error {
	if _, err := o.sandbox(ctx, name); err != nil {
		return err
	}
	if _, err := o.command(ctx, nil, "delete", "--force", name); err != nil && AsError(err).Code != CodeNotFound {
		return AsError(err)
	}
	return nil
}

// DeleteSandboxes removes every sandbox, or only those of one owner, and
// returns their names.
func (o *Ops) DeleteSandboxes(ctx context.Context, owner string) ([]string, error) {
	list, err := o.Sandboxes(ctx)
	if err != nil {
		return nil, err
	}
	removed := []string{}
	for _, c := range list {
		if owner != "" && c.Sandbox.Owner != owner {
			continue
		}
		if err := o.DeleteSandbox(ctx, c.Name); err != nil && AsError(err).Code != CodeNotFound {
			return removed, err
		}
		removed = append(removed, c.Name)
	}
	sort.Strings(removed)
	return removed, nil
}

// WriteFile puts a file into a sandbox, creating its folder.
func (o *Ops) WriteFile(ctx context.Context, name string, path string, content io.Reader) error {
	if !filepath.IsAbs(path) {
		return fail(CodeInvalid, "", "the path must be absolute, not %q", path)
	}
	if _, err := o.sandbox(ctx, name); err != nil {
		return err
	}
	_, err := o.command(ctx, content, "exec", "--interactive", name, "/bin/sh", "-c",
		`mkdir -p "$(dirname "$1")" && cat > "$1"`, "sh", path)
	if err != nil {
		return AsError(err)
	}
	return nil
}

// ReadFile returns a file from a sandbox, up to limit bytes.
func (o *Ops) ReadFile(ctx context.Context, name string, path string, limit int) (string, bool, error) {
	if _, err := o.sandbox(ctx, name); err != nil {
		return "", false, err
	}
	if limit <= 0 {
		limit = defaultMaxOutput
	}
	out, err := o.command(ctx, nil, "exec", name, "head", "-c", strconv.Itoa(limit+1), "--", path)
	if err != nil {
		return "", false, AsError(err)
	}
	truncated := len(out.Stdout) > limit
	if truncated {
		out.Stdout = out.Stdout[:limit]
	}
	return strings.ToValidUTF8(string(out.Stdout), "\uFFFD"), truncated, nil
}

// SnapshotSandbox saves a sandbox's filesystem as an image, so new sandboxes can
// start from this exact point.
func (o *Ops) SnapshotSandbox(ctx context.Context, name string, image string) (string, error) {
	if _, err := o.sandbox(ctx, name); err != nil {
		return "", err
	}
	if image == "" {
		image = "sandbox/" + name + ":" + o.Now().Format("20060102-150405")
	}
	if _, err := o.command(ctx, nil, "commit", name, image); err != nil {
		return "", AsError(err)
	}
	return image, nil
}
