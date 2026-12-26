// Package cli is the command line for scripts and agents. Every command can
// answer in JSON, fails with a stable code, and never asks a question.
package cli

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/pzep1/boxcrane/internal/activity"
	"github.com/pzep1/boxcrane/internal/appmeta"
	"github.com/pzep1/boxcrane/internal/compose"
	"github.com/pzep1/boxcrane/internal/config"
	"github.com/pzep1/boxcrane/internal/mcp"
	"github.com/pzep1/boxcrane/internal/ops"
)

// Env is what a command runs with. Tests replace all of it.
type Env struct {
	Stdin   io.Reader
	Stdout  io.Writer
	Stderr  io.Writer
	Ops     *ops.Ops
	Version string
	// HostsDir is where Compose projects keep their hosts files.
	HostsDir string
	// StdinTTY and StdoutTTY report whether a person is at the other end.
	StdinTTY  bool
	StdoutTTY bool
}

type command struct {
	name    string
	args    string
	summary string
	run     func(ctx context.Context, env *Env, args []string) error
}

func commands() []command {
	return []command{
		{"status", "", "services, containers with live load, and disk use", runStatus},
		{"ps", "", "containers, without load figures (instant)", runPs},
		{"logs", "NAME", "output of a container: --tail N, --grep REGEX, --boot", runLogs},
		{"wait", "NAME", "block until --for running|stopped, --port N, --http PATH or --log REGEX", runWait},
		{"diagnose", "NAME", "find out why a container misbehaves", runDiagnose},
		{"events", "", "stream container changes, one JSON object per line", runEvents},
		{"up", "[SERVICE...]", "start the compose.yaml in this folder", runUp},
		{"down", "[SERVICE...]", "stop and remove its containers", runDown},
		{"sandbox", "COMMAND", "throwaway Linux VMs for running code", runSandboxCommand},
		{"mcp", "", "serve these operations to an agent over MCP", runMCP},
		{"guide", "", "how to use all this, written for agents", runGuide},
	}
}

// Handles reports whether these arguments are for this package: one of its
// commands, or anything that asks for JSON.
func Handles(args []string) bool {
	for _, c := range commands() {
		if len(args) > 0 && c.name == args[0] {
			return true
		}
	}
	return wantsJSON(args)
}

// Usage prints the command list.
func Usage(w io.Writer) {
	table := tabwriter.NewWriter(w, 0, 0, 3, ' ', 0)
	for _, c := range commands() {
		fmt.Fprintf(table, "  %s\t%s\n", strings.TrimSpace(c.name+" "+c.args), c.summary)
	}
	_ = table.Flush()
}

// exitStatus carries the exit code of a command that ran inside a sandbox.
type exitStatus int

func (e exitStatus) Error() string { return fmt.Sprintf("exit status %d", int(e)) }

// Run executes one command and returns the process exit code.
func Run(ctx context.Context, env *Env, args []string) int {
	asJSON := wantsJSON(args)
	if len(args) > 1 && strings.HasPrefix(args[0], "-") { // --json before the command
		args = append(append([]string{args[1]}, args[0]), args[2:]...)
	}
	var err error = &ops.Error{Code: ops.CodeInvalid, Message: "unknown command", Hint: "See: " + appmeta.Name + " --help"}
	if len(args) > 0 {
		err = &ops.Error{Code: ops.CodeInvalid, Message: fmt.Sprintf("unexpected argument %q", args[0]), Hint: "See: " + appmeta.Name + " --help"}
	}
	for _, c := range commands() {
		if len(args) > 0 && c.name == args[0] {
			err = c.run(ctx, env, args[1:])
		}
	}
	var status exitStatus
	switch {
	case err == nil, errors.Is(err, flag.ErrHelp):
		return 0
	case errors.As(err, &status):
		return int(status)
	}
	known := ops.AsError(err)
	if asJSON {
		_ = json.NewEncoder(env.Stderr).Encode(map[string]*ops.Error{"error": known})
	} else {
		fmt.Fprintf(env.Stderr, "%s: %s\n", appmeta.Name, known.Message)
		if known.Hint != "" {
			fmt.Fprintf(env.Stderr, "%s\n", known.Hint)
		}
		for _, line := range known.Output {
			fmt.Fprintf(env.Stderr, "  %s\n", line)
		}
	}
	return ops.ExitCode(err)
}

// wantsJSON looks for --json before any "--", so even a usage error answers in
// the format the caller asked for.
func wantsJSON(args []string) bool {
	for _, arg := range args {
		if arg == "--" {
			return false
		}
		if name, value, given := strings.Cut(strings.TrimLeft(arg, "-"), "="); name == "json" && strings.HasPrefix(arg, "-") {
			on, err := strconv.ParseBool(value)
			return !given || err == nil && on
		}
	}
	return false
}

// flags is a flag set that allows options before, between and after arguments,
// and keeps everything after "--" apart.
type flags struct {
	*flag.FlagSet
	json  *bool
	after []string
	help  func()
}

func newFlags(env *Env, name string, usage string) *flags {
	set := flag.NewFlagSet(name, flag.ContinueOnError)
	set.SetOutput(io.Discard)
	f := &flags{FlagSet: set, json: set.Bool("json", false, "answer in JSON")}
	set.Usage = func() {} // it would also run on a mistyped flag, in the middle of JSON
	f.help = func() {
		fmt.Fprintf(env.Stdout, "Usage: %s %s %s\n\nOptions:\n", appmeta.Name, name, usage)
		table := tabwriter.NewWriter(env.Stdout, 0, 0, 3, ' ', 0)
		set.VisitAll(func(option *flag.Flag) {
			value, text := flag.UnquoteUsage(option)
			fmt.Fprintf(table, "  --%s\t%s\n", strings.TrimSpace(option.Name+" "+value), text)
		})
		_ = table.Flush()
	}
	return f
}

func (f *flags) parse(args []string) ([]string, error) {
	for i, arg := range args {
		if arg == "--" {
			f.after = args[i+1:]
			args = args[:i]
			break
		}
	}
	var positional []string
	for {
		if err := f.Parse(args); err != nil {
			if errors.Is(err, flag.ErrHelp) {
				f.help()
				return nil, err
			}
			message := strings.Replace(err.Error(), ": -", ": --", 1)
			return nil, &ops.Error{Code: ops.CodeInvalid, Message: message, Hint: "See: " + appmeta.Name + " " + f.Name() + " --help"}
		}
		if f.NArg() == 0 {
			return positional, nil
		}
		positional = append(positional, f.Arg(0))
		args = f.Args()[1:]
	}
}

// list is a flag that can be given more than once.
type list []string

func (l *list) String() string     { return strings.Join(*l, ",") }
func (l *list) Set(v string) error { *l = append(*l, v); return nil }

func usageError(format string, args ...any) error {
	return &ops.Error{Code: ops.CodeInvalid, Message: fmt.Sprintf(format, args...)}
}

func oneName(args []string, what string) (string, error) {
	switch len(args) {
	case 0:
		return "", usageError("%s is required", what)
	case 1:
		return args[0], nil
	}
	return "", usageError("unexpected argument %q", args[1])
}

func none(args []string) error {
	if len(args) > 0 {
		return usageError("unexpected argument %q", args[0])
	}
	return nil
}

func (env *Env) print(value any) error {
	encoder := json.NewEncoder(env.Stdout)
	encoder.SetEscapeHTML(false)
	encoder.SetIndent("", "  ")
	return encoder.Encode(value)
}

func runStatus(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "status", "[--json]")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	status, err := env.Ops.Status(ctx)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(status)
	}
	fmt.Fprintf(env.Stdout, "services %s, container %s, disk %s (%s can be freed)\n\n", status.Services, status.Version, size(status.DiskBytes), size(status.Freeable))
	return printContainers(env, status.Containers, true)
}

func runPs(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "ps", "[--json]")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	containers, err := env.Ops.List(ctx)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(containers)
	}
	return printContainers(env, containers, false)
}

func printContainers(env *Env, containers []ops.Container, load bool) error {
	table := tabwriter.NewWriter(env.Stdout, 0, 0, 3, ' ', 0)
	header := "NAME\tSTATE\tIMAGE\tADDRESS\tPORTS"
	if load {
		header += "\tCPU\tMEMORY"
	}
	fmt.Fprintln(table, header)
	for _, c := range containers {
		ports := make([]string, 0, len(c.Ports))
		for _, p := range c.Ports {
			ports = append(ports, fmt.Sprintf("%d→%d", p.Host, p.Container))
		}
		fmt.Fprintf(table, "%s\t%s\t%s\t%s\t%s", c.Name, c.State, c.Image, dash(c.Address), dash(strings.Join(ports, ",")))
		if load {
			cpu, memory := "-", "-"
			if c.CPUPercent != nil {
				cpu = fmt.Sprintf("%.1f%%", *c.CPUPercent)
			}
			if c.MemoryBytes != nil {
				memory = size(*c.MemoryBytes)
			}
			fmt.Fprintf(table, "\t%s\t%s", cpu, memory)
		}
		fmt.Fprintln(table)
	}
	return table.Flush()
}

func dash(value string) string {
	if value == "" {
		return "-"
	}
	return value
}

func size(bytes int64) string {
	units := []string{"B", "KB", "MB", "GB", "TB"}
	value, unit := float64(bytes), 0
	for value >= 1000 && unit < len(units)-1 {
		value /= 1024
		unit++
	}
	if unit == 0 {
		return fmt.Sprintf("%d B", bytes)
	}
	return fmt.Sprintf("%.1f %s", value, units[unit])
}

func runLogs(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "logs", "NAME [--tail N] [--grep REGEX] [--boot] [--json]")
	tail := f.Int("tail", 100, "read the last `N` lines")
	grep := f.String("grep", "", "keep only lines matching this `REGEX`")
	boot := f.Bool("boot", false, "show the virtual machine's boot log")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	name, err := oneName(rest, "a container name")
	if err != nil {
		return err
	}
	logs, err := env.Ops.Logs(ctx, ops.LogsRequest{Name: name, Tail: *tail, Grep: *grep, Boot: *boot})
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(logs)
	}
	for _, line := range logs.Lines {
		fmt.Fprintln(env.Stdout, line)
	}
	return nil
}

func runWait(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "wait", "NAME [--for running|stopped | --port N | --http PATH | --log REGEX] [--timeout 60s] [--json]")
	state := f.String("for", "", "wait for this `STATE`: running or stopped")
	port := f.Int("port", 0, "wait until container port `N` accepts connections")
	path := f.String("http", "", "wait until `PATH` answers with a status below 500")
	line := f.String("log", "", "wait for a log line matching this `REGEX`")
	timeout := f.Duration("timeout", time.Minute, "give up after this `LONG`")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	name, err := oneName(rest, "a container name")
	if err != nil {
		return err
	}
	result, err := env.Ops.Wait(ctx, ops.WaitRequest{Name: name, State: *state, Port: *port, HTTP: *path, Log: *line, Timeout: *timeout})
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(result)
	}
	fmt.Fprintf(env.Stdout, "%s: %s after %.1fs\n", name, result.Condition, float64(result.ElapsedMs)/1000)
	return nil
}

func runDiagnose(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "diagnose", "NAME [--json]")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	name, err := oneName(rest, "a container name")
	if err != nil {
		return err
	}
	d, err := env.Ops.Diagnose(ctx, name)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(d)
	}
	fmt.Fprintf(env.Stdout, "%s is %s\n\n", name, d.Container.State)
	for _, finding := range d.Findings {
		fmt.Fprintf(env.Stdout, "%-8s %s\n", finding.Level, finding.Message)
		if finding.Hint != "" {
			fmt.Fprintf(env.Stdout, "         %s\n", finding.Hint)
		}
	}
	for title, lines := range map[string][]string{"last output": d.Logs, "boot log": d.BootLog} {
		if len(lines) == 0 {
			continue
		}
		fmt.Fprintf(env.Stdout, "\n%s\n", title)
		for _, line := range lines[max(len(lines)-10, 0):] {
			fmt.Fprintf(env.Stdout, "  %s\n", line)
		}
	}
	return nil
}

func runEvents(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "events", "[--for 30s]")
	duration := f.Duration("for", 0, "stop after this `LONG`; without it, run until interrupted")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	if *duration > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, *duration)
		defer cancel()
	}
	encoder := json.NewEncoder(env.Stdout)
	return env.Ops.Events(ctx, time.Second, func(event ops.Event) { _ = encoder.Encode(event) })
}

func loadProject() (compose.Project, error) {
	dir, err := os.Getwd()
	if err != nil {
		return compose.Project{}, err
	}
	path, ok := compose.Discover(dir)
	if !ok {
		return compose.Project{}, &ops.Error{Code: ops.CodeNotFound, Message: "there is no compose.yaml in " + dir}
	}
	return compose.Load(path)
}

type serviceResult struct {
	Service   string `json:"service"`
	Container string `json:"container"`
	Result    string `json:"result"`
}

func runUp(ctx context.Context, env *Env, args []string) error {
	return runProject(ctx, env, args, "up")
}

func runDown(ctx context.Context, env *Env, args []string) error {
	return runProject(ctx, env, args, "down")
}

func runProject(ctx context.Context, env *Env, args []string, verb string) error {
	f := newFlags(env, verb, "[SERVICE...] [--json]")
	var volumes, rebuild bool
	if verb == "down" {
		f.BoolVar(&volumes, "volumes", false, "delete the project's volumes and everything in them too")
	} else {
		f.BoolVar(&rebuild, "build", false, "build images again first")
	}
	names, err := f.parse(args)
	if err != nil {
		return err
	}
	project, err := loadProject()
	if err != nil {
		return err
	}
	for _, name := range names {
		if _, ok := project.Service(name); !ok {
			return &ops.Error{Code: ops.CodeNotFound, Message: fmt.Sprintf("no service named %q in %s", name, project.File)}
		}
	}
	last := map[string]string{}
	runner := compose.Runner{
		Project: project, Exec: env.Ops.Client.Command, List: env.Ops.Client.Containers, HostsDir: env.HostsDir, Rebuild: rebuild,
		Progress: func(service string, step string) {
			if compose.Final(step) {
				last[service] = step
			}
			if !*f.json {
				fmt.Fprintf(env.Stdout, "%s: %s\n", service, step)
			}
		},
	}
	if !*f.json {
		for _, warning := range project.Warnings {
			fmt.Fprintf(env.Stderr, "note: %s\n", warning)
		}
	}
	if verb == "up" {
		err = runner.Up(ctx, names...)
	} else {
		err = runner.Down(ctx, volumes, names...)
	}
	var build *compose.BuildError
	if errors.As(err, &build) {
		lines := strings.Split(strings.TrimSpace(build.Output), "\n")
		return &ops.Error{Code: ops.CodeFailed, Message: build.Error(), Output: lines[max(len(lines)-20, 0):]}
	}
	if err != nil || !*f.json {
		return err
	}
	answer := struct {
		Project  string          `json:"project"`
		Services []serviceResult `json:"services"`
		Warnings []string        `json:"warnings,omitempty"`
	}{Project: project.Name, Services: []serviceResult{}, Warnings: project.Warnings}
	for _, service := range project.Ordered() {
		if result, ok := last[service.Name]; ok {
			answer.Services = append(answer.Services, serviceResult{Service: service.Name, Container: project.ContainerNameFor(service), Result: result})
		}
	}
	return env.print(answer)
}

func runMCP(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "mcp", "[--read-only | --sandbox-only]")
	readOnly := f.Bool("read-only", false, "offer only tools that change nothing")
	sandboxOnly := f.Bool("sandbox-only", false, "offer only the sandbox tools")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	if env.StdinTTY {
		fmt.Fprintf(env.Stderr, "This speaks MCP on standard input, for an agent to start. To add it to Claude Code:\n\n  claude mcp add %s -- %s mcp\n", appmeta.Name, appmeta.Name)
		return nil
	}
	server := mcp.New(env.Ops, mcp.Options{Version: env.Version, ReadOnly: *readOnly, SandboxOnly: *sandboxOnly, KeepOwner: OwnerIsSet()})
	return server.Serve(ctx, env.Stdin, env.Stdout)
}

func runGuide(_ context.Context, env *Env, args []string) error {
	f := newFlags(env, "guide", "[--skill]")
	skill := f.Bool("skill", false, "print it as a SKILL.md file")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	text := guide
	if *skill {
		text = skillHeader + guide
	}
	if *f.json {
		return env.print(map[string]string{"guide": text})
	}
	fmt.Fprint(env.Stdout, text)
	return nil
}

// setting reads an environment variable of ours, also under its earlier name. The
// one that turns off recording must not stop working because of a new name.
func setting(name string) string {
	for _, prefix := range []string{"BOXCRANE_", "LAZYCONTAINER_"} {
		if value := strings.TrimSpace(os.Getenv(prefix + name)); value != "" {
			return value
		}
	}
	return ""
}

// OwnerIsSet reports whether the person chose a name for their sandboxes.
func OwnerIsSet() bool { return setting("OWNER") != "" }

// Owner guesses which agent is calling, so its sandboxes carry its name.
func Owner() string {
	if name := setting("OWNER"); name != "" {
		return name
	}
	agents := map[string]string{"CLAUDECODE": "claude-code", "CURSOR_AGENT": "cursor", "GEMINI_CLI": "gemini-cli", "CODEX_SANDBOX": "codex"}
	variables := make([]string, 0, len(agents))
	for variable := range agents {
		variables = append(variables, variable)
	}
	sort.Strings(variables)
	for _, variable := range variables {
		if os.Getenv(variable) != "" {
			return agents[variable]
		}
	}
	return os.Getenv("USER")
}

// HostsDir is the default place for the hosts files of Compose projects.
func HostsDir() string {
	path, err := config.DefaultPath()
	if err != nil {
		return ""
	}
	return filepath.Join(filepath.Dir(path), "hosts")
}

// NewOps connects operations to the real CLI and the activity journal.
func NewOps() *ops.Ops {
	o := ops.New("container")
	o.Owner = Owner()
	if journal, err := activity.Default(); err == nil && setting("NO_ACTIVITY") == "" {
		o.Record = func(entry ops.Activity) { _ = journal.Append(entry) }
	}
	return o
}
