// Package opstest provides an in-memory container CLI for tests of everything
// built on ops.
package opstest

import (
	"context"
	"errors"
	"io"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

// CLI is a fake `container` binary. Containers are created by run, changed by
// start and stop, and removed by delete.
type CLI struct {
	mu         sync.Mutex
	containers []containercli.Container

	Calls [][]string
	Input map[string]string // standard input, by the command that read it
	// OnExec answers `container exec`. The default succeeds with no output.
	OnExec func(ctx context.Context, name string, command []string) (ops.Output, error)
	Logs   map[string]string
	Err    error // returned by every read
}

// New returns operations backed by a fake with the given containers.
func New(containers ...containercli.Container) (*ops.Ops, *CLI) {
	cli := &CLI{containers: containers, Input: map[string]string{}, Logs: map[string]string{}}
	return &ops.Ops{Client: cli, Exec: cli.exec, Now: time.Now, Owner: "tester"}, cli
}

// Container builds a container for New.
func Container(name string, state string) containercli.Container {
	return containercli.Container{
		ID:            name,
		Configuration: containercli.ContainerConfiguration{ID: name, Image: containercli.ImageRef{Reference: "alpine"}, Labels: map[string]string{}},
		Status:        containercli.ContainerStatus{State: state},
	}
}

// Called returns the calls that start with the given words.
func (c *CLI) Called(prefix ...string) [][]string {
	c.mu.Lock()
	defer c.mu.Unlock()
	var out [][]string
	for _, call := range c.Calls {
		if len(call) >= len(prefix) && slices.Equal(call[:len(prefix)], prefix) {
			out = append(out, call)
		}
	}
	return out
}

func (c *CLI) SystemStatus(context.Context) (containercli.SystemStatus, error) {
	return containercli.SystemStatus{Status: "running", APIServerVersion: "1.8.0"}, c.Err
}

func (c *CLI) SystemDiskUsage(context.Context) (containercli.SystemDiskUsage, error) {
	return containercli.SystemDiskUsage{Images: containercli.DiskUsageCategory{SizeInBytes: 1000, Reclaimable: 400}}, c.Err
}

func (c *CLI) Containers(context.Context) ([]containercli.Container, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.Clone(c.containers), c.Err
}

func (c *CLI) Stats(context.Context, ...string) ([]containercli.Stat, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	var stats []containercli.Stat
	for _, container := range c.containers {
		if container.State() == "running" {
			stats = append(stats, containercli.Stat{"id": container.Name(), "cpuUtilization": 0.25, "memoryUsageBytes": float64(1 << 20), "numProcesses": 3.0})
		}
	}
	return stats, nil
}

func (c *CLI) Command(ctx context.Context, args []string) (string, error) {
	out, err := c.exec(ctx, ops.Streams{}, args...)
	if err == nil && out.ExitCode != 0 {
		err = errors.New(string(out.Stderr))
	}
	return string(out.Stdout), err
}

func (c *CLI) exec(ctx context.Context, streams ops.Streams, args ...string) (ops.Output, error) {
	input := ""
	if streams.In != nil {
		data, _ := io.ReadAll(streams.In)
		input = string(data)
	}
	c.mu.Lock()
	c.Calls = append(c.Calls, args)
	if input != "" {
		c.Input[args[0]] = input
	}
	missing := func(name string) (ops.Output, error) {
		return ops.Output{Stderr: []byte("Error: container " + name + " not found"), ExitCode: 1}, nil
	}
	name := args[len(args)-1]
	index := slices.IndexFunc(c.containers, func(k containercli.Container) bool { return k.Name() == name })
	switch args[0] {
	case "run":
		container := Container("unnamed", "running")
		for i := 0; i+1 < len(args); i++ {
			switch args[i] {
			case "--name":
				container = Container(args[i+1], "running")
			case "--label":
				key, value, _ := strings.Cut(args[i+1], "=")
				container.Configuration.CreationDate = time.Now().UTC().Format(time.RFC3339)
				container.Configuration.Labels[key] = value
			}
		}
		c.containers = append(c.containers, container)
	case "delete":
		if index < 0 {
			c.mu.Unlock()
			return missing(name)
		}
		c.containers = slices.Delete(slices.Clone(c.containers), index, index+1)
	case "start", "stop":
		if index < 0 {
			c.mu.Unlock()
			return missing(name)
		}
		c.containers = slices.Clone(c.containers)
		c.containers[index].Status.State = map[string]string{"start": "running", "stop": "stopped"}[args[0]]
	case "image": // no images exist
		c.mu.Unlock()
		return ops.Output{Stderr: []byte("Error: image " + name + " not found"), ExitCode: 1}, nil
	case "logs":
		text := c.Logs[name]
		if slices.Contains(args, "--boot") {
			text = c.Logs[name+" boot"]
		}
		c.mu.Unlock()
		return ops.Output{Stdout: []byte(text)}, nil
	}
	c.mu.Unlock()

	if args[0] == "exec" && strings.Contains(args[len(args)-1], "LAZYCONTAINER_RUN=") {
		return ops.Output{}, nil // the clean-up after an interrupted command
	}
	if args[0] == "exec" && c.OnExec != nil {
		rest := args[1:]
		for len(rest) > 0 && strings.HasPrefix(rest[0], "--") {
			if rest[0] == "--workdir" || rest[0] == "--env" {
				rest = rest[1:]
			}
			rest = rest[1:]
		}
		out, err := c.OnExec(ctx, rest[0], rest[1:])
		if streams.Out != nil {
			_, _ = streams.Out.Write(out.Stdout)
			out.Stdout = nil
		}
		if streams.Err != nil {
			_, _ = streams.Err.Write(out.Stderr)
			out.Stderr = nil
		}
		return out, err
	}
	return ops.Output{}, nil
}
