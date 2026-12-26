package cli

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/pzep1/lazycontainer/internal/appmeta"
	"github.com/pzep1/lazycontainer/internal/ops"
)

func sandboxCommands() []command {
	return []command{
		{"run", "-- COMMAND", "run one command in a fresh sandbox, then delete it", sandboxRun},
		{"create", "", "start a sandbox and keep it until it expires", sandboxCreate},
		{"exec", "NAME -- COMMAND", "run a command in a sandbox", sandboxExec},
		{"shell", "[NAME]", "open a shell, in a new sandbox if none is named", sandboxShell},
		{"write", "NAME PATH", "write standard input to a file", sandboxWrite},
		{"read", "NAME PATH", "print a file", sandboxRead},
		{"snapshot", "NAME [IMAGE]", "save it as an image to start others from", sandboxSnapshot},
		{"list", "", "sandboxes that exist now", sandboxList},
		{"rm", "NAME... | --all | --mine", "delete sandboxes", sandboxRemove},
	}
}

func runSandboxCommand(ctx context.Context, env *Env, args []string) error {
	if len(args) > 0 {
		for _, c := range sandboxCommands() {
			if c.name == args[0] {
				return c.run(ctx, env, args[1:])
			}
		}
	}
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" || args[0] == "help" {
		fmt.Fprintf(env.Stdout, "Throwaway Linux VMs for running code. Each one deletes itself when its time is up.\n\nUsage: %s sandbox COMMAND\n\n", appmeta.Name)
		table := tabwriter.NewWriter(env.Stdout, 0, 0, 3, ' ', 0)
		for _, c := range sandboxCommands() {
			fmt.Fprintf(table, "  %s\t%s\n", strings.TrimSpace(c.name+" "+c.args), c.summary)
		}
		return table.Flush()
	}
	return usageError("unknown sandbox command %q", args[0])
}

// createFlags adds the options that describe a new sandbox.
func createFlags(f *flags) func() ops.SandboxRequest {
	var mounts, env list
	image := f.String("image", ops.DefaultImage, "start from this `IMAGE`")
	name := f.String("name", "", "call it `NAME` instead of picking one")
	f.Var(&mounts, "mount", "share a folder, `HOST[:PATH][:ro]`; the first goes to /workspace. Repeatable")
	f.Var(&env, "env", "set an environment variable, `KEY=VALUE`. Repeatable")
	cpus := f.Int("cpus", 0, "give it `N` CPUs")
	memory := f.String("memory", "", "give it this much memory, for example `2G`")
	ttl := f.Duration("ttl", time.Hour, "delete it after this `LONG`, at most 24h")
	offline := f.Bool("offline", false, "no network at all")
	purpose := f.String("purpose", "", "a few `WORDS` on what it is for, shown in the UI")
	return func() ops.SandboxRequest {
		return ops.SandboxRequest{
			Name: *name, Image: *image, Mounts: mounts, Env: env, CPUs: *cpus, Memory: *memory,
			TTL: *ttl, Offline: *offline, Purpose: *purpose,
		}
	}
}

func sandboxCreate(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox create", "[--mount .] [--image IMAGE] [--ttl 1h] [--offline] [--json]")
	request := createFlags(f)
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	sandbox, err := env.Ops.CreateSandbox(ctx, request())
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(sandbox)
	}
	fmt.Fprintln(env.Stdout, sandbox.Name)
	return nil
}

func sandboxRun(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox run", "[--mount .] [--image IMAGE] [--timeout 2m] [--offline] [--json] -- COMMAND")
	request := createFlags(f)
	timeout := f.Duration("timeout", 2*time.Minute, "stop the command after this `LONG`")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	create := request()
	// The VM only has to outlive its one command.
	if *timeout <= 0 {
		return usageError("--timeout must be longer than zero")
	}
	create.TTL = min(*timeout+time.Minute, 24*time.Hour)
	run := env.execRequest(f, append(rest, f.after...), *timeout)
	result, err := env.Ops.RunSandbox(ctx, create, run)
	return env.finishExec(f, result, err)
}

func sandboxExec(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox exec", "NAME [--timeout 2m] [--workdir PATH] [--env KEY=VALUE] [--json] -- COMMAND")
	var variables list
	timeout := f.Duration("timeout", 2*time.Minute, "stop the command after this `LONG`")
	workdir := f.String("workdir", "", "run it in this folder, `PATH`")
	f.Var(&variables, "env", "set an environment variable, `KEY=VALUE`. Repeatable")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if len(rest) == 0 {
		return usageError("a sandbox name is required")
	}
	run := env.execRequest(f, append(rest[1:], f.after...), *timeout)
	run.Name, run.Workdir, run.Env = rest[0], *workdir, variables
	result, err := env.Ops.ExecSandbox(ctx, run)
	return env.finishExec(f, result, err)
}

// execRequest captures output for JSON and passes it straight through otherwise.
// A single argument with shell syntax is run by a shell, so both
// `-- ls -la` and `-- 'cd x && make'` do what they look like.
func (env *Env) execRequest(f *flags, command []string, timeout time.Duration) ops.ExecRequest {
	run := ops.ExecRequest{Command: command, Timeout: timeout}
	if len(command) == 1 && strings.ContainsAny(command[0], " \t\n|&;<>()$`") {
		run.Command, run.Script = nil, command[0]
	}
	if !env.StdinTTY {
		run.Stdin = env.Stdin
	}
	if !*f.json {
		run.Stdout, run.Stderr = env.Stdout, env.Stderr
	}
	return run
}

func (env *Env) finishExec(f *flags, result ops.ExecResult, err error) error {
	if err != nil {
		return err
	}
	if *f.json {
		if err := env.print(result); err != nil {
			return err
		}
	} else if result.TimedOut {
		fmt.Fprintf(env.Stderr, "%s: the command was stopped because it ran out of time\n", appmeta.Name)
	}
	if result.ExitCode != 0 {
		return exitStatus(result.ExitCode)
	}
	return nil
}

func sandboxShell(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox shell", "[NAME] [--mount .] [--image IMAGE]")
	request := createFlags(f)
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if !env.StdinTTY || !env.StdoutTTY {
		return &ops.Error{Code: ops.CodeInvalid, Message: "a shell needs a terminal", Hint: "Use: " + appmeta.Name + " sandbox exec NAME -- COMMAND"}
	}
	name := ""
	if len(rest) > 0 {
		if name, err = oneName(rest, "a sandbox name"); err != nil {
			return err
		}
	} else {
		sandbox, err := env.Ops.CreateSandbox(ctx, request())
		if err != nil {
			return err
		}
		name = sandbox.Name
		fmt.Fprintf(env.Stderr, "%s, gone when you leave\n", name)
		defer func() { _ = env.Ops.DeleteSandbox(context.WithoutCancel(ctx), name) }()
	}
	result, err := env.Ops.ExecSandbox(ctx, ops.ExecRequest{
		Name: name, Script: "command -v bash >/dev/null && exec bash; exec sh", TTY: true, Timeout: 24 * time.Hour,
		Stdin: env.Stdin, Stdout: env.Stdout, Stderr: env.Stderr,
	})
	if err != nil {
		return err
	}
	if result.ExitCode != 0 {
		return exitStatus(result.ExitCode)
	}
	return nil
}

func sandboxWrite(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox write", "NAME PATH < FILE")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if len(rest) != 2 {
		return usageError("needs a sandbox name and a path")
	}
	if env.StdinTTY {
		return usageError("give the content on standard input")
	}
	if err := env.Ops.WriteFile(ctx, rest[0], rest[1], env.Stdin); err != nil {
		return err
	}
	if *f.json {
		return env.print(map[string]string{"sandbox": rest[0], "path": rest[1]})
	}
	return nil
}

func sandboxRead(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox read", "NAME PATH [--max-bytes N] [--json]")
	limit := f.Int("max-bytes", 1<<20, "read at most `N` bytes")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if len(rest) != 2 {
		return usageError("needs a sandbox name and a path")
	}
	content, truncated, err := env.Ops.ReadFile(ctx, rest[0], rest[1], *limit)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(map[string]any{"sandbox": rest[0], "path": rest[1], "content": content, "truncated": truncated})
	}
	fmt.Fprint(env.Stdout, content)
	return nil
}

func sandboxSnapshot(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox snapshot", "NAME [IMAGE] [--json]")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if len(rest) == 0 || len(rest) > 2 {
		return usageError("needs a sandbox name and at most one image name")
	}
	image := ""
	if len(rest) == 2 {
		image = rest[1]
	}
	image, err = env.Ops.SnapshotSandbox(ctx, rest[0], image)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(map[string]string{"sandbox": rest[0], "image": image})
	}
	fmt.Fprintln(env.Stdout, image)
	return nil
}

func sandboxList(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox list", "[--json]")
	rest, err := f.parse(args)
	if err != nil {
		return err
	}
	if err := none(rest); err != nil {
		return err
	}
	sandboxes, err := env.Ops.Sandboxes(ctx)
	if err != nil {
		return err
	}
	if *f.json {
		return env.print(sandboxes)
	}
	table := tabwriter.NewWriter(env.Stdout, 0, 0, 3, ' ', 0)
	fmt.Fprintln(table, "NAME\tOWNER\tIMAGE\tEXPIRES IN\tPURPOSE")
	for _, s := range sandboxes {
		left := "-"
		if at, err := time.Parse(time.RFC3339, s.Sandbox.ExpiresAt); err == nil {
			left = time.Until(at).Round(time.Minute).String()
			left = strings.TrimSuffix(left, "0s")
		}
		fmt.Fprintf(table, "%s\t%s\t%s\t%s\t%s\n", s.Name, dash(s.Sandbox.Owner), s.Image, left, dash(s.Sandbox.Purpose))
	}
	return table.Flush()
}

func sandboxRemove(ctx context.Context, env *Env, args []string) error {
	f := newFlags(env, "sandbox rm", "NAME... | --all | --mine")
	all := f.Bool("all", false, "delete every sandbox, whoever made it")
	mine := f.Bool("mine", false, "delete the sandboxes this owner made")
	names, err := f.parse(args)
	if err != nil {
		return err
	}
	removed := []string{}
	switch {
	case *all && *mine, (*all || *mine) == (len(names) > 0):
		return usageError("name the sandboxes to delete, or use --all or --mine")
	case *all, *mine:
		owner := ""
		if *mine {
			if owner = env.Ops.Owner; owner == "" {
				return usageError("cannot tell who you are. Set LAZYCONTAINER_OWNER")
			}
		}
		if removed, err = env.Ops.DeleteSandboxes(ctx, owner); err != nil {
			return err
		}
	default:
		for _, name := range names {
			if err := env.Ops.DeleteSandbox(ctx, name); err != nil {
				return err
			}
			removed = append(removed, name)
		}
	}
	if *f.json {
		return env.print(map[string][]string{"removed": removed})
	}
	for _, name := range removed {
		fmt.Fprintln(env.Stdout, name)
	}
	return nil
}

// IsTerminal reports whether a file is an interactive terminal.
func IsTerminal(file *os.File) bool {
	info, err := file.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0 && filepath.Base(file.Name()) != "null"
}
