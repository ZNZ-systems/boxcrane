package ops

import (
	"context"
	"fmt"
	"io"
	"math/rand/v2"
	"os"
	"os/user"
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
	if err := checkEnv(req.Env); err != nil {
		return Sandbox{}, err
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
		// Interrupted halfway, the CLI leaves a container that never ran, and so
		// has no timer to remove it. A name already in use is not ours to clean up.
		if message := AsError(err).Message; !strings.Contains(message, "exists") {
			o.discard(ctx, name)
		}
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

// discard deletes a sandbox even when the caller has given up. The CLI may still
// be finishing its creation, so it looks more than once.
func (o *Ops) discard(ctx context.Context, name string) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 20*time.Second)
	defer cancel()
	for range 3 {
		if o.DeleteSandbox(ctx, name) == nil {
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(300 * time.Millisecond):
		}
	}
}

// Overdue reports whether a sandbox should be gone by now. The timer inside is
// what normally ends it, but code in there can stop the timer, so sandboxes past
// their time are also removed from the outside whenever lazycontainer runs. So
// are ones that stopped without being deleted.
func Overdue(c containercli.Container, now time.Time) bool {
	label := sandboxLabel(c)
	if label == nil {
		return false
	}
	expires, err := time.Parse(time.RFC3339, label.ExpiresAt)
	if err != nil || now.After(expires.Add(10*time.Second)) {
		return true
	}
	created, err := time.Parse(time.RFC3339, c.Configuration.CreationDate)
	return err == nil && c.State() != "running" && now.Sub(created) > time.Minute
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
		if protected(absolute) {
			return nil, "", fail(CodeInvalid, "Mount just the project folder", "refusing to mount %s: your whole home folder is in it", absolute)
		}
		if i == 0 {
			workdir = guest
		}
		mounts = append(mounts, absolute+":"+guest+mode)
	}
	return mounts, workdir, nil
}

// protected reports whether a folder is the home folder or holds it. It compares
// the folders themselves and not their names, because one folder has several
// names on a Mac: letters in another case, or a path through
// /System/Volumes/Data. The home folder comes from the user database as well as
// $HOME, which can say anything.
func protected(path string) bool {
	info, err := os.Stat(path)
	if err != nil {
		return true
	}
	homes := []string{"/System/Volumes/Data/Users"}
	if home, err := os.UserHomeDir(); err == nil {
		homes = append(homes, home)
	}
	if account, err := user.Current(); err == nil {
		homes = append(homes, account.HomeDir)
	}
	for _, home := range homes {
		if home == "" {
			continue
		}
		if resolved, err := filepath.EvalSymlinks(home); err == nil {
			home = resolved
		}
		for folder := home; ; folder = filepath.Dir(folder) {
			if other, err := os.Stat(folder); err == nil && os.SameFile(info, other) {
				return true
			}
			if folder == filepath.Dir(folder) {
				break
			}
		}
	}
	return false
}

func checkEnv(entries []string) error {
	for _, entry := range entries {
		if name, _, ok := strings.Cut(entry, "="); !ok || name == "" {
			return fail(CodeInvalid, "", "environment entries look like KEY=VALUE, not %q", entry)
		}
	}
	return nil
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

func (o *Ops) runningSandbox(ctx context.Context, name string) error {
	c, err := o.sandbox(ctx, name)
	if err == nil && c.State() != "running" {
		return fail(CodeNotRunning, "Create a new one", "sandbox %s has ended", name)
	}
	return err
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
	if err := checkEnv(req.Env); err != nil {
		return ExecResult{}, err
	}
	if err := o.runningSandbox(ctx, req.Name); err != nil {
		return ExecResult{}, err
	}
	timeout := req.Timeout
	if timeout <= 0 {
		timeout = defaultExecTimeout
	}
	limit := req.MaxOutput
	if limit <= 0 {
		limit = defaultMaxOutput
	}

	mark := fmt.Sprintf("%s=%08x%08x", markVariable, rand.Uint32(), rand.Uint32())
	args := []string{"exec", "--env", mark}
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
	stdout, stderr := &clipped{limit: limit}, &clipped{limit: limit}
	streams := Streams{In: req.Stdin, Out: req.Stdout, Err: req.Stderr}
	if streams.Out == nil {
		streams.Out = stdout
	}
	if streams.Err == nil {
		streams.Err = stderr
	}
	out, err := o.Exec(runCtx, streams, args...)
	if err != nil {
		o.stopMarked(ctx, req.Name, mark)
	}
	result := ExecResult{Sandbox: req.Name, ExitCode: out.ExitCode, DurationMs: o.Now().Sub(started).Milliseconds()}
	if err != nil {
		if runCtx.Err() != context.DeadlineExceeded || ctx.Err() != nil {
			return ExecResult{}, AsError(err)
		}
		result.TimedOut = true
		result.ExitCode = 124 // what timeout(1) uses
	}
	result.Stdout, result.Stderr = stdout.String(), stderr.String()
	result.Truncated = stdout.cut() || stderr.cut()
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

// markVariable is set for every command, and so for everything it starts. It is
// how a command's processes are found again to stop them all.
const markVariable = "LAZYCONTAINER_RUN"

// stopMarked kills everything a command started. The CLI passes a stop signal
// only to the process it launched, which may ignore it or leave children behind.
// Killing the process groups catches children that dropped the variable.
func (o *Ops) stopMarked(ctx context.Context, name string, mark string) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer cancel()
	const script = `n=0
while [ $n -lt 10 ]; do
	hit=
	for p in /proc/[0-9]*; do
		grep -q "$1" "$p/environ" 2>/dev/null || continue
		hit=1
		group=$(sed "s/.*) //" "$p/stat" 2>/dev/null | cut -d" " -f3)
		[ "${group:-0}" -gt 1 ] && kill -9 "-$group" 2>/dev/null
		kill -9 "${p#/proc/}" 2>/dev/null
	done
	[ -z "$hit" ] && exit 0
	n=$((n+1))
done`
	_, _ = o.Exec(ctx, Streams{}, "exec", name, "/bin/sh", "-c", script, "sh", mark)
}

// clipped collects output but keeps only its start and its end, however much
// there is. Errors are usually at the end, and what led to them at the start.
type clipped struct {
	limit int
	total int
	head  []byte
	tail  []byte
}

func (c *clipped) Write(data []byte) (int, error) {
	n := len(data)
	c.total += n
	if room := c.limit/2 - len(c.head); room > 0 {
		take := min(room, len(data))
		c.head = append(c.head, data[:take]...)
		data = data[take:]
	}
	c.tail = append(c.tail, data...)
	keep := c.limit - c.limit/2
	if len(c.tail) > 2*keep+4096 { // trim now and then, not on every write
		c.tail = append(c.tail[:0], c.tail[len(c.tail)-keep:]...)
	}
	return n, nil
}

func (c *clipped) cut() bool { return c.total > c.limit }

func (c *clipped) String() string {
	valid := func(data []byte) string { return strings.ToValidUTF8(string(data), "\uFFFD") }
	if !c.cut() {
		return valid(append(append([]byte(nil), c.head...), c.tail...))
	}
	head, tail := c.head, c.tail
	if keep := c.limit - c.limit/2; len(tail) > keep {
		tail = tail[len(tail)-keep:]
	}
	// Do not cut a character in half.
	for i := 1; i <= min(utf8.UTFMax, len(head)); i++ {
		if start := len(head) - i; utf8.RuneStart(head[start]) {
			if !utf8.FullRune(head[start:]) {
				head = head[:start]
			}
			break
		}
	}
	for i := 0; i < utf8.UTFMax && len(tail) > 0 && !utf8.RuneStart(tail[0]); i++ {
		tail = tail[1:]
	}
	return valid(head) + fmt.Sprintf("\n… %d bytes left out …\n", c.total-len(head)-len(tail)) + valid(tail)
}

// RunSandbox runs one command in a fresh sandbox and deletes it afterwards.
func (o *Ops) RunSandbox(ctx context.Context, create SandboxRequest, run ExecRequest) (ExecResult, error) {
	sandbox, err := o.CreateSandbox(ctx, create)
	if err != nil {
		return ExecResult{}, err
	}
	defer o.discard(ctx, sandbox.Name)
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
	if err := o.runningSandbox(ctx, name); err != nil {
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
	if err := o.runningSandbox(ctx, name); err != nil {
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
	if err := o.runningSandbox(ctx, name); err != nil {
		return "", err
	}
	if image == "" {
		image = "sandbox/" + name + ":" + o.Now().Format("20060102-150405")
	}
	if out, err := o.Exec(ctx, Streams{}, "image", "inspect", image); err != nil {
		return "", AsError(err)
	} else if out.ExitCode == 0 {
		return "", fail(CodeInvalid, "Pick another name", "there already is an image called %s", image)
	}
	if _, err := o.command(ctx, nil, "commit", name, image); err != nil {
		return "", AsError(err)
	}
	return image, nil
}
