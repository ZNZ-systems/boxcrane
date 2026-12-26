// Package ops holds the operations lazycontainer offers to scripts and agents:
// one call, one structured answer. The command line and the MCP server are thin
// layers over it, so both always behave the same.
package ops

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strings"
	"syscall"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// Error codes are part of the public contract: callers branch on them.
const (
	CodeInvalid         = "invalid"          // the request itself is wrong
	CodeNotFound        = "not_found"        // no such container or sandbox
	CodeNotRunning      = "not_running"      // it exists but is stopped
	CodeNotSandbox      = "not_a_sandbox"    // refusing to touch a container we do not own
	CodeTimeout         = "timeout"          // the wait or command ran out of time
	CodeServicesStopped = "services_stopped" // the container services are off
	CodeCLIMissing      = "cli_missing"      // Apple's container CLI is not installed
	CodeFailed          = "failed"           // the container CLI reported an error
)

// Error is a failure a program can act on: a stable code, what happened, and
// what to do next.
type Error struct {
	Code    string `json:"code"`
	Message string `json:"message"`
	Hint    string `json:"hint,omitempty"`
	// Output is the end of what the failed command printed, when the message
	// alone does not explain it.
	Output []string `json:"output,omitempty"`
}

func (e *Error) Error() string {
	if e.Hint == "" {
		return e.Message
	}
	return e.Message + ". " + e.Hint
}

func fail(code string, hint string, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...), Hint: hint}
}

// AsError converts any error to an *Error, recognising the container CLI's own
// complaints.
func AsError(err error) *Error {
	if err == nil {
		return nil
	}
	var known *Error
	if errors.As(err, &known) {
		return known
	}
	text := err.Error()
	message := cleanMessage(text)
	lower := strings.ToLower(message)
	switch {
	case errors.Is(err, exec.ErrNotFound) || strings.Contains(lower, "executable file not found"):
		return fail(CodeCLIMissing, "Install it with: brew install container", "Apple's container CLI is not installed")
	case errors.Is(err, context.DeadlineExceeded):
		return fail(CodeTimeout, "", "timed out")
	case strings.Contains(lower, "container system start"), strings.Contains(lower, "xpc connection error"), strings.Contains(lower, "apiserver is not running"):
		return fail(CodeServicesStopped, "Start them with: container system start", "The container services are not running")
	case strings.Contains(lower, "not found"), strings.Contains(lower, "no such"):
		return fail(CodeNotFound, "", "%s", message)
	}
	return fail(CodeFailed, "", "%s", message)
}

// cleanMessage keeps the part of a CLI error a reader needs. The CLI nests
// causes inside quotes inside causes; the first line names the problem.
func cleanMessage(text string) string {
	if i := strings.Index(text, "Error: "); i >= 0 {
		text = text[i+len("Error: "):]
	}
	line, _, _ := strings.Cut(strings.TrimSpace(text), "\n")
	return strings.TrimSpace(line)
}

// ExitCode is the process exit status for an error.
func ExitCode(err error) int {
	if err == nil {
		return 0
	}
	switch AsError(err).Code {
	case CodeInvalid:
		return 2
	case CodeNotFound:
		return 3
	case CodeTimeout:
		return 4
	case CodeServicesStopped, CodeCLIMissing:
		return 5
	}
	return 1
}

// Output is what one `container` process produced.
type Output struct {
	Stdout   []byte
	Stderr   []byte
	ExitCode int
}

// Streams connects a process to its caller. Output is captured where a writer is
// nil.
type Streams struct {
	In  io.Reader
	Out io.Writer
	Err io.Writer
}

// Execer runs `container args...`. It returns an error only when the process
// could not run or was cut short; a non-zero exit is reported in Output.
type Execer func(ctx context.Context, streams Streams, args ...string) (Output, error)

// Client is the part of the container CLI wrapper that ops needs.
type Client interface {
	SystemStatus(context.Context) (containercli.SystemStatus, error)
	SystemDiskUsage(context.Context) (containercli.SystemDiskUsage, error)
	Containers(context.Context) ([]containercli.Container, error)
	Stats(context.Context, ...string) ([]containercli.Stat, error)
	Command(context.Context, []string) (string, error)
}

// Ops performs operations through the container CLI.
type Ops struct {
	Client Client
	Exec   Execer
	Now    func() time.Time
	// Owner names who is asking, for example "claude-code". It is recorded on
	// sandboxes so a person can tell whose they are.
	Owner string
	// Record is called after every command run in a sandbox. Optional.
	Record func(Activity)
}

func New(binary string) *Ops {
	return &Ops{Client: containercli.New(binary), Exec: execContainer(binary), Now: time.Now}
}

func execContainer(binary string) Execer {
	return func(ctx context.Context, streams Streams, args ...string) (Output, error) {
		cmd := exec.CommandContext(ctx, binary, args...)
		var stdout, stderr bytes.Buffer
		cmd.Stdin, cmd.Stdout, cmd.Stderr = streams.In, streams.Out, streams.Err
		if streams.Out == nil {
			cmd.Stdout = &stdout
		}
		if streams.Err == nil {
			cmd.Stderr = &stderr
		}
		// The CLI forwards SIGTERM to the process inside the VM. Killing it
		// outright would leave that process running, so give TERM time to work.
		cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) }
		cmd.WaitDelay = 3 * time.Second
		err := cmd.Run()
		out := Output{Stdout: stdout.Bytes(), Stderr: stderr.Bytes()}
		if ctx.Err() != nil {
			out.ExitCode = -1
			return out, ctx.Err()
		}
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			out.ExitCode = exit.ExitCode()
			return out, nil
		}
		return out, err
	}
}

// command runs `container args...` and treats a non-zero exit as an error.
func (o *Ops) command(ctx context.Context, stdin io.Reader, args ...string) (Output, error) {
	out, err := o.Exec(ctx, Streams{In: stdin}, args...)
	if err != nil {
		return out, err
	}
	if out.ExitCode != 0 {
		return out, AsError(errors.New(string(out.Stderr)))
	}
	return out, nil
}

func (o *Ops) containers(ctx context.Context) ([]containercli.Container, error) {
	list, err := o.Client.Containers(ctx)
	if err != nil {
		return nil, AsError(err)
	}
	kept := list[:0:0]
	for _, c := range list {
		if Overdue(c, o.Now()) {
			if _, err := o.command(ctx, nil, "delete", "--force", c.Name()); err == nil {
				continue
			}
		}
		kept = append(kept, c)
	}
	return kept, nil
}

// find looks a container up by its exact name.
func (o *Ops) find(ctx context.Context, name string) (containercli.Container, error) {
	if strings.TrimSpace(name) == "" {
		return containercli.Container{}, fail(CodeInvalid, "", "a container name is required")
	}
	list, err := o.containers(ctx)
	if err != nil {
		return containercli.Container{}, err
	}
	names := make([]string, 0, len(list))
	for _, c := range list {
		if c.Name() == name {
			return c, nil
		}
		names = append(names, c.Name())
	}
	hint := "There are no containers"
	if len(names) > 0 {
		hint = "Containers: " + strings.Join(names, ", ")
	}
	return containercli.Container{}, fail(CodeNotFound, hint, "no container named %q", name)
}
