package compose

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/pzep1/boxcrane/internal/containercli"
)

// Runner brings a project up and down.
type Runner struct {
	Project Project
	// Exec runs one `container` command and returns its output.
	Exec func(ctx context.Context, args []string) (string, error)
	// List returns the containers that exist.
	List func(ctx context.Context) ([]containercli.Container, error)
	// HostsDir is where hosts files are kept. Without it, services cannot find
	// each other by name.
	HostsDir string
	// Rebuild builds images again and replaces the containers that use them.
	Rebuild bool
	// Progress is told what is happening to which service. Optional.
	Progress func(service string, step string)
}

// BuildError is a failed image build, with what it printed.
type BuildError struct {
	Service string
	Output  string
	Err     error
}

func (e *BuildError) Error() string { return "the build of " + e.Service + " failed" }
func (e *BuildError) Unwrap() error { return e.Err }

func (r Runner) report(service string, step string) {
	if r.Progress != nil {
		r.Progress(service, step)
	}
}

// Results of bringing a service up.
const (
	Started   = "started"
	Unchanged = "already running"
	Recreated = "recreated"
	Finished  = "finished"
	Removed   = "removed"
	Absent    = "not there"
)

// Final reports whether a progress step is a result and not something on the
// way to one.
func Final(step string) bool {
	return slices.Contains([]string{Started, Unchanged, Recreated, Finished, Removed, Absent}, step)
}

// Up starts the named services and what they depend on, or everything. Services
// that already run with the same options are left alone.
func (r Runner) Up(ctx context.Context, names ...string) error {
	services := r.Project.Select(names...)
	if err := r.createNetworks(ctx, services); err != nil {
		return err
	}
	for _, service := range services {
		if err := r.up(ctx, service, r.Rebuild && service.Build != ""); err != nil {
			var build *BuildError
			if errors.As(err, &build) || ctx.Err() != nil {
				return err
			}
			return fmt.Errorf("%s: %w", service.Name, err)
		}
	}
	return nil
}

// Recreate replaces a service's container with a new one.
func (r Runner) Recreate(ctx context.Context, service Service) error {
	if err := r.createNetworks(ctx, []Service{service}); err != nil {
		return err
	}
	return r.up(ctx, service, true)
}

func (r Runner) up(ctx context.Context, service Service, force bool) error {
	for _, name := range service.DependsOn {
		if err := r.await(ctx, name, service.Conditions[name]); err != nil {
			return err
		}
	}
	containers, err := r.List(ctx)
	if err != nil {
		return err
	}
	name := r.Project.ContainerNameFor(service)
	index := slices.IndexFunc(containers, func(c containercli.Container) bool { return c.Name() == name })
	oneShot := r.Project.runsToCompletion(service)
	if index >= 0 {
		existing := containers[index]
		if !r.Project.Owns(service, existing) {
			return fmt.Errorf("there already is a container called %s that this project did not create. Delete it, or set container_name", name)
		}
		labels := existing.Configuration.Labels
		same := first(labels[labelConfig], labels[labelConfigBefore]) == r.Project.Fingerprint(service)
		switch {
		case !same || force || oneShot:
			// Replaced below.
		case existing.State() == "running":
			r.report(service.Name, Unchanged)
			return nil
		default:
			if _, err := r.Exec(ctx, []string{"start", name}); err != nil {
				return err
			}
			r.report(service.Name, Started)
			return r.sync(ctx)
		}
	}

	// Build before removing anything: if it fails, what runs now keeps running.
	if service.Build != "" && (service.Image == "" || index < 0 || force) {
		r.report(service.Name, "building")
		if output, err := r.Exec(ctx, r.Project.BuildArgs(service)); err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			return &BuildError{Service: service.Name, Output: output, Err: err}
		}
	}
	result := Started
	if index >= 0 {
		if err := r.remove(ctx, name); err != nil {
			return err
		}
		if !oneShot {
			result = Recreated
		}
	}
	for _, volume := range service.Volumes {
		// A missing folder on the Mac side is created, as Docker does.
		if source, _, _ := strings.Cut(volume, ":"); filepath.IsAbs(source) {
			if _, err := os.Stat(source); os.IsNotExist(err) {
				if err := os.MkdirAll(source, 0o755); err != nil {
					return err
				}
			}
		}
	}
	hosts := r.hostsPath(service)
	if hosts != "" {
		running := map[string]containercli.Container{}
		for _, c := range containers {
			if c.State() == "running" && c.Name() != name {
				running[c.Name()] = c
			}
		}
		if err := writeHosts(hosts, r.Project.hosts(service, running)); err != nil {
			return err
		}
	}
	if oneShot {
		r.report(service.Name, "running until it finishes")
		result = Finished
	} else {
		r.report(service.Name, "starting")
	}
	if output, err := r.Exec(ctx, r.Project.RunArgs(service, hosts)); err != nil {
		if oneShot && ctx.Err() == nil {
			return fmt.Errorf("it failed, and other services need it to succeed: %s", strings.TrimSpace(first(lastLine(output), err.Error())))
		}
		return err
	}
	r.report(service.Name, result)
	return r.sync(ctx)
}

func (r Runner) sync(ctx context.Context) error {
	if r.HostsDir == "" {
		return nil
	}
	containers, err := r.List(ctx)
	if err != nil {
		return err
	}
	return r.SyncHosts(containers)
}

func (r Runner) createNetworks(ctx context.Context, services []Service) error {
	created := map[string]bool{}
	for _, service := range services {
		for _, key := range service.Networks {
			network := r.Project.Networks[key]
			if network.Name == "" || network.External || created[network.Name] {
				continue
			}
			created[network.Name] = true
			args := []string{"network", "create"}
			if network.Internal {
				args = append(args, "--internal")
			}
			if network.Subnet != "" {
				args = append(args, "--subnet", network.Subnet)
			}
			if output, err := r.Exec(ctx, append(args, network.Name)); err != nil && !mentions(err, output, "exists") {
				return fmt.Errorf("network %s: %w", network.Name, err)
			}
		}
	}
	return nil
}

const pollEvery = 500 * time.Millisecond

// await blocks until a dependency satisfies a condition.
func (r Runner) await(ctx context.Context, name string, condition string) error {
	service, _ := r.Project.Service(name)
	container := r.Project.ContainerNameFor(service)
	// A service that has to finish first was run to its end when it was its turn.
	if condition == conditionHealthy {
		if service.Healthcheck == nil {
			return fmt.Errorf("it waits for %s to be healthy, but %s has no healthcheck", name, name)
		}
		return r.awaitHealthy(ctx, name, container, *service.Healthcheck)
	}
	return nil
}

func lastLine(text string) string {
	lines := strings.Split(strings.TrimSpace(text), "\n")
	return lines[len(lines)-1]
}

// awaitHealthy runs the check until it passes. It asks more often than the file
// says, because nobody is served by waiting out a 30 second interval, but allows
// as much time as the file would.
func (r Runner) awaitHealthy(ctx context.Context, service string, container string, check Healthcheck) error {
	patience := check.StartPeriod + time.Duration(max(check.Retries, 1))*(check.Interval+check.Timeout)
	deadline := time.Now().Add(max(patience, 10*time.Second))
	for tries := 1; ; tries++ {
		attempt, cancel := context.WithTimeout(ctx, max(check.Timeout, time.Second))
		output, err := r.Exec(attempt, append([]string{"exec", container}, check.Test...))
		cancel()
		if err == nil {
			return nil
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("%s did not become healthy: %s", service, strings.TrimSpace(first(output, err.Error())))
		}
		if tries == 1 {
			r.report(service, "waiting until healthy")
		}
		if err := sleep(ctx, min(check.Interval, 2*pollEvery)); err != nil {
			return err
		}
	}
}

func sleep(ctx context.Context, d time.Duration) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(d):
		return nil
	}
}

// Down stops and removes the named services, or all of them along with the
// project's networks. Volumes are kept unless told otherwise.
func (r Runner) Down(ctx context.Context, volumes bool, names ...string) error {
	containers, err := r.List(ctx)
	if err != nil {
		return err
	}
	existing := map[string]containercli.Container{}
	for _, c := range containers {
		existing[c.Name()] = c
	}
	services := r.Project.Ordered()
	slices.Reverse(services) // dependents go before what they depend on
	for _, service := range services {
		if len(names) > 0 && !slices.Contains(names, service.Name) {
			continue
		}
		name := r.Project.ContainerNameFor(service)
		container, exists := existing[name]
		if exists && !r.Project.Owns(service, container) {
			r.report(service.Name, "left alone: this project did not create "+name)
			continue
		}
		if !exists {
			if len(names) > 0 {
				r.report(service.Name, Absent)
			}
			continue
		}
		if err := r.remove(ctx, name); err != nil {
			return fmt.Errorf("%s: %w", service.Name, err)
		}
		r.report(service.Name, Removed)
	}
	if len(names) > 0 {
		return r.sync(ctx)
	}
	for _, network := range r.Project.Networks {
		if !network.External {
			// One that is still in use, or never existed, is not a failure.
			_, _ = r.Exec(ctx, []string{"network", "delete", network.Name})
		}
	}
	if volumes {
		for _, volume := range r.Project.Volumes {
			if volume.External {
				continue
			}
			if output, err := r.Exec(ctx, []string{"volume", "delete", volume.Name}); err != nil && !isNotFound(err, output) {
				return fmt.Errorf("volume %s: %w", volume.Name, err)
			}
		}
	}
	if r.HostsDir != "" && r.Project.Name != "" {
		_ = os.RemoveAll(filepath.Join(r.HostsDir, r.Project.Name))
	}
	return nil
}

// remove stops and deletes a container. One that is already gone is fine.
func (r Runner) remove(ctx context.Context, name string) error {
	for _, args := range [][]string{{"stop", name}, {"delete", "--force", name}} {
		if output, err := r.Exec(ctx, args); err != nil && !isNotFound(err, output) {
			return err
		}
	}
	return nil
}

// Start, Stop and Restart act on a service's existing container. The caller has
// checked that the project owns it.
func (r Runner) Start(ctx context.Context, service Service) error {
	if _, err := r.Exec(ctx, []string{"start", r.Project.ContainerNameFor(service)}); err != nil {
		return err
	}
	return r.sync(ctx)
}

func (r Runner) Stop(ctx context.Context, service Service) error {
	_, err := r.Exec(ctx, []string{"stop", r.Project.ContainerNameFor(service)})
	return err
}

func (r Runner) Restart(ctx context.Context, service Service) error {
	if err := r.Stop(ctx, service); err != nil {
		return err
	}
	return r.Start(ctx, service)
}

func mentions(err error, output string, phrases ...string) bool {
	if err == nil {
		return false
	}
	message := strings.ToLower(err.Error() + "\n" + output)
	return slices.ContainsFunc(phrases, func(phrase string) bool { return strings.Contains(message, phrase) })
}

// isNotFound reports whether a command failed only because its target was
// already gone.
func isNotFound(err error, output string) bool {
	return mentions(err, output, "not found", "no such", "does not exist", "doesn't exist", "not running", "no container", "cannot find")
}
