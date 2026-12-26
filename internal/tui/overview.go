package tui

import (
	"fmt"
	"regexp"
	"sort"
	"strings"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

// focusedContainer is the container the main column is about: the selected one,
// or the one behind the selected service.
func (m Model) focusedContainer() (containercli.Container, bool) {
	switch m.active {
	case resourceContainers:
		return m.selectedContainer()
	case resourceServices:
		if service, ok := m.selectedService(); ok {
			return m.serviceContainer(service)
		}
	}
	return containercli.Container{}, false
}

// facts collects label/value rows for a detail view.
type facts struct {
	lines []string
}

func (f *facts) heading(title string) { f.lines = append(f.lines, "", title) }

func (f *facts) add(label string, value string) {
	if strings.TrimSpace(value) != "" && value != "-" {
		f.lines = append(f.lines, "  "+label+": "+value)
	}
}

// containerOverview answers the questions people open a container for: is it
// busy, how do I reach it, what is it running, what is it attached to.
func (m Model) containerOverview(c containercli.Container, width int, height int) []string {
	var out []string
	if c.State() == "running" && height >= 20 && width >= 60 {
		const gap = 5
		chartWidth := (width - gap) / 2
		cpu, memory := m.loadBlocks(c, chartWidth, clamp(height/5, 3, 7))
		out = append(sideBySide(cpu, memory, chartWidth, gap), "", "")
	}

	now := effectiveNow(m.lastUpdated)
	config := c.Configuration
	var f facts
	f.lines = append(f.lines, "Container")
	if label, ok := ops.SandboxOf(c); ok {
		f.add("For", label.Purpose)
		if commands := m.sandboxCommands(c.Name(), width); len(m.activityOf(c.Name())) > 0 {
			const shown = 8
			out = append(out, mutedStyle.Render("latest commands"))
			out = append(out, commands[max(len(commands)-shown, 0):]...)
			out = append(out, "", "")
		}
	}
	f.add("Image", shortImageRef(c.ImageName()))
	if !isSandbox(c) { // a sandbox's own process is only a timer
		f.add("Command", commandLine(config.InitProcess))
	}
	f.add("Folder", strings.TrimSuffix(config.InitProcess.WorkingDirectory, "/"))
	f.add("Created", createdLabel(config.CreationDate, c.CreatedAgo(now)))
	f.add("Limits", fmt.Sprintf("%s CPUs, %s memory", c.CPUs(), compactBytes(float64(config.Resources.MemoryInBytes))))
	platform := c.Platform()
	if config.Rosetta {
		platform += ", Rosetta"
	}
	f.add("Platform", platform)

	if len(config.PublishedPorts) > 0 || len(c.Status.Networks) > 0 {
		f.heading("Reach it at")
		for _, port := range config.PublishedPorts {
			f.add("localhost", fmt.Sprintf(":%d → %d", port.HostPort, port.ContainerPort)+protocolSuffix(port.Proto))
		}
		for _, network := range c.Status.Networks {
			address, _, _ := strings.Cut(network.IPv4Address, "/")
			f.add(network.Network, address)
		}
	}
	if len(config.Mounts) > 0 {
		f.heading("Mounts")
		for _, mount := range config.Mounts {
			source := mount.Source
			if volume := mount.VolumeName(); volume != "" {
				source = volume
			}
			mode := ""
			for _, option := range mount.Options {
				if option == "ro" || option == "readonly" {
					mode = "  read only"
				}
			}
			f.lines = append(f.lines, "  "+mount.Destination+"  ←  "+emptyDash(source)+mode)
		}
	}
	if len(config.InitProcess.Environment) > 0 {
		title := "Environment"
		if hidden := m.hiddenSecrets(config.InitProcess.Environment); hidden > 0 {
			title += "  v shows hidden values"
		}
		f.heading(title)
		environment := append([]string(nil), config.InitProcess.Environment...)
		sort.Strings(environment)
		for _, entry := range environment {
			name, value, _ := strings.Cut(entry, "=")
			if !m.reveal && secretName.MatchString(name) && value != "" {
				value = "••••••••"
			}
			f.lines = append(f.lines, "  "+name+"="+value)
		}
	}
	if len(config.Labels) > 0 {
		f.heading("Labels")
		names := make([]string, 0, len(config.Labels))
		for name := range config.Labels {
			names = append(names, name)
		}
		sort.Strings(names)
		for _, name := range names {
			f.lines = append(f.lines, "  "+name+"="+config.Labels[name])
		}
	}
	return append(out, styleDetails(f.lines, width)...)
}

// secretName matches variables whose value should not appear on a shared screen
// or in a screenshot.
var secretName = regexp.MustCompile(`(?i)(password|passwd|secret|token|api_?key|private_?key|credential|auth)`)

func (m Model) hiddenSecrets(environment []string) int {
	if m.reveal {
		return 0
	}
	hidden := 0
	for _, entry := range environment {
		if name, value, _ := strings.Cut(entry, "="); value != "" && secretName.MatchString(name) {
			hidden++
		}
	}
	return hidden
}

func commandLine(process containercli.InitProcess) string {
	parts := append([]string{process.Executable}, process.Arguments...)
	for i, part := range parts {
		if part == "" || strings.ContainsAny(part, " \t\n") {
			parts[i] = "'" + strings.ReplaceAll(part, "\n", " ") + "'"
		}
	}
	return strings.TrimSpace(strings.Join(parts, " "))
}

func createdLabel(date string, ago string) string {
	created, err := time.Parse(time.RFC3339Nano, date)
	if err != nil {
		return ago
	}
	return ago + ", " + created.Local().Format("2 Jan 15:04")
}

func protocolSuffix(protocol string) string {
	if protocol == "" || protocol == "tcp" {
		return ""
	}
	return "/" + protocol
}
