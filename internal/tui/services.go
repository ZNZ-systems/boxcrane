package tui

import (
	"context"
	"strings"
	"sync"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/compose"
	"github.com/pzep1/lazycontainer/internal/containercli"
)

// handleServiceKey owns the keys specific to the Services pane so the global
// key handler can delegate Services behavior here rather than carrying
// resourceServices special cases. It returns handled=false for keys it does not
// own, letting the caller fall through to the global handler.
func (m Model) handleServiceKey(key string) (tea.Model, tea.Cmd, bool) {
	switch key {
	case "u": // bring the selected service up
		model, cmd := m.upServiceSelected()
		return model, cmd, true
	case "U": // bring the whole project up
		model, cmd := m.upProjectSelected()
		return model, cmd, true
	case "D": // take the whole project down
		model, cmd := m.downProjectSelected()
		return model, cmd, true
	case "d": // take the selected service down
		model, cmd := m.downServiceSelected()
		return model, cmd, true
	case "R": // recreate the selected service
		model, cmd := m.recreateServiceSelected()
		return model, cmd, true
	case "L": // every service's logs in one place
		model, cmd := m.projectLogs()
		return model, cmd, true
	case "e": // shell into the service's container
		model, cmd := m.serviceShellSelected()
		return model, cmd, true
	case "s":
		model, cmd := m.serviceLifecycle("starting", "started", func(ctx context.Context, r compose.Runner, s compose.Service) error {
			return r.Start(ctx, s)
		})
		return model, cmd, true
	case "x":
		model, cmd := m.serviceLifecycle("stopping", "stopped", func(ctx context.Context, r compose.Runner, s compose.Service) error {
			return r.Stop(ctx, s)
		})
		return model, cmd, true
	case "ctrl+r":
		model, cmd := m.serviceLifecycle("restarting", "restarted", func(ctx context.Context, r compose.Runner, s compose.Service) error {
			return r.Restart(ctx, s)
		})
		return model, cmd, true
	}
	return m, nil, false
}

// composeRunner acts on the project through the live client.
func (m Model) composeRunner() compose.Runner {
	return compose.Runner{Project: m.project, Exec: m.client.Command, List: m.client.Containers, HostsDir: m.hostsDir}
}

// runCompose performs a project operation as a job, so image pulls and builds
// can be watched.
func (m Model) runCompose(title string, busy string, act func(context.Context, compose.Runner) error) (tea.Model, tea.Cmd) {
	runner := m.composeRunner()
	warnings := m.project.Warnings
	return m.startJob(title, busy, func(ctx context.Context, emit func(string)) error {
		for _, warning := range warnings {
			emit("note: " + warning)
		}
		runner.Progress = func(service string, step string) { emit(service + ": " + step) }
		runner.Exec = func(ctx context.Context, args []string) (string, error) {
			if args[0] == "exec" { // a health check, repeated until it passes
				return m.client.Command(ctx, args)
			}
			var output []string
			err := m.client.Stream(ctx, args, func(line string) {
				output = append(output, line)
				emit("  " + sanitizeLine(line))
			})
			return strings.Join(output, "\n"), err
		}
		return act(ctx, runner)
	})
}

func (m Model) upServiceSelected() (tea.Model, tea.Cmd) {
	service, ok := m.selectedService()
	if !ok {
		return m, nil
	}
	return m.runCompose("Up "+service.Name, "bringing up "+service.Name, func(ctx context.Context, r compose.Runner) error {
		return r.Up(ctx, service.Name)
	})
}

func (m Model) upProjectSelected() (tea.Model, tea.Cmd) {
	if len(m.project.Services) == 0 {
		return m, nil
	}
	return m.runCompose("Up "+m.project.Name, "bringing up "+m.project.Name, func(ctx context.Context, r compose.Runner) error {
		return r.Up(ctx)
	})
}

func (m Model) recreateServiceSelected() (tea.Model, tea.Cmd) {
	service, ok := m.selectedService()
	if !ok {
		return m, nil
	}
	return m.runCompose("Recreate "+service.Name, "recreating "+service.Name, func(ctx context.Context, r compose.Runner) error {
		return r.Recreate(ctx, service)
	})
}

func (m Model) downServiceSelected() (tea.Model, tea.Cmd) {
	service, ok := m.selectedService()
	if !ok {
		return m, nil
	}
	m.confirm = &pendingConfirm{
		label: "Take service " + service.Name + " down (stop & remove)?",
		run: func(ctx context.Context, m Model) (string, error) {
			return "took down service " + service.Name, m.composeRunner().Down(ctx, false, service.Name)
		},
	}
	return m, nil
}

func (m Model) downProjectSelected() (tea.Model, tea.Cmd) {
	if m.active != resourceServices || len(m.project.Services) == 0 {
		return m, nil
	}
	name := m.project.Name
	m.confirm = &pendingConfirm{
		label: "Take the whole project down (stop & remove all)?",
		run: func(ctx context.Context, m Model) (string, error) {
			return "took down project " + name, m.composeRunner().Down(ctx, false)
		},
	}
	return m, nil
}

// serviceLifecycle runs a start/stop/restart for the selected service through
// the typed compose runner, guarding the "no container yet" case for a helpful
// message.
func (m Model) serviceLifecycle(busy string, done string, op func(context.Context, compose.Runner, compose.Service) error) (tea.Model, tea.Cmd) {
	service, ok := m.selectedService()
	if !ok {
		return m, nil
	}
	container, ok := m.serviceContainer(service)
	if !ok {
		m.statusLine = service.Name + " has no container yet — press u to bring it up"
		return m, nil
	}
	id := container.Name()
	m.busy = busy + " " + id
	m.statusLine = m.busy
	runner := m.composeRunner()
	return m, func() tea.Msg {
		err := op(context.Background(), runner, service)
		return actionDoneMsg{message: done + " " + id, err: err}
	}
}

// serviceShellSelected opens a shell in the container backing the selected
// service.
func (m Model) serviceShellSelected() (tea.Model, tea.Cmd) {
	service, ok := m.selectedService()
	if !ok {
		return m, nil
	}
	container, ok := m.serviceContainer(service)
	if !ok {
		m.statusLine = service.Name + " has no container yet — press u to bring it up"
		return m, nil
	}
	return m.shellForContainer(container.Name())
}
func (m Model) selectedService() (compose.Service, bool) {
	indexes := m.filteredServiceIndexes()
	if len(indexes) == 0 || m.serviceCursor < 0 || m.serviceCursor >= len(indexes) {
		return compose.Service{}, false
	}
	return m.project.Services[indexes[m.serviceCursor]], true
}

// serviceContainer returns the live container backing a service, matched by the
// service's container name, if one exists.
func (m Model) serviceContainer(service compose.Service) (containercli.Container, bool) {
	name := m.project.ContainerNameFor(service)
	for _, container := range m.containers {
		if container.Name() == name {
			return container, true
		}
	}
	return containercli.Container{}, false
}

// serviceState reports a service's container state ("running", "stopped", …) or
// "—" when no container has been created for it yet.
func (m Model) serviceState(service compose.Service) string {
	if container, ok := m.serviceContainer(service); ok {
		return container.State()
	}
	return "—"
}

// serviceRow shows a Compose service with the live load of its container.
func (m Model) serviceRow(service compose.Service, width int, selected bool) string {
	if container, ok := m.serviceContainer(service); ok {
		return m.containerRow(container, service.Name, width, selected)
	}
	style := mutedStyle
	if selected {
		style = strongStyle
	}
	return sideColumns(faintStyle.Render("○ ")+style.Render(service.Name), faintStyle.Render("not created"), width)
}

func (m Model) filteredServiceIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.project.Services))
	for idx, service := range m.project.Services {
		name := m.project.ContainerNameFor(service)
		if m.isIgnored(service.Name, name, service.Image) {
			continue
		}
		if filter == "" || matchFields(filter, service.Name, name, service.Image, m.serviceState(service)) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

// projectLogs follows every running service at once, each line led by the name
// of its service in that service's colour.
func (m Model) projectLogs() (tea.Model, tea.Cmd) {
	type source struct {
		name   string
		prefix string
	}
	var sources []source
	width := 0
	for _, service := range m.project.Services {
		if c, ok := m.serviceContainer(service); ok && c.State() == "running" {
			width = max(width, cellWidth(service.Name))
			sources = append(sources, source{name: c.Name(), prefix: service.Name})
		}
	}
	if len(sources) == 0 {
		m.statusLine = "no service is running"
		return m, nil
	}
	for i, s := range sources {
		sources[i].prefix = lipglossFg(m.colorOf(s.name)).Render(padRight(s.prefix, width)) + "  "
	}
	client, project := m.client, m.project.Name
	next, cmd := m.startJob("Logs of "+project, "", func(ctx context.Context, emit func(string)) error {
		var wait sync.WaitGroup
		for _, s := range sources {
			cmd, err := client.FollowLogsCommand(s.name, 50)
			if err != nil {
				return err
			}
			stream, _ := startStream(0, cmd)
			if stream == nil {
				continue
			}
			wait.Add(1)
			go func() {
				defer wait.Done()
				defer stream.stop()
				for {
					select {
					case line, ok := <-stream.ch:
						if !ok {
							return
						}
						emit(s.prefix + styleLogLine(line))
					case <-ctx.Done():
						return
					}
				}
			}()
		}
		wait.Wait()
		return ctx.Err()
	})
	next.(Model).job.follow = true
	return next, cmd
}
