package tui

import (
	"fmt"
	"strconv"
	"strings"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

// section describes one resource kind in the sidebar.
type section struct {
	kind  resourceKind
	title string
	label string
	empty string // what to do when there is nothing here yet
	// single sections (builder, system) hold exactly one thing and take one line.
	single bool
	count  func(Model) int
	total  func(Model) int
	cursor func(Model) int
	row    func(m Model, index int, width int, selected bool) string
	value  func(Model) string // the right side of a one-line section
}

var sections = []section{
	{
		kind: resourceContainers, title: "Containers", label: "containers",
		empty:  "No containers yet. Go to Images (3) and press R to run one.",
		count:  func(m Model) int { return len(m.filteredContainerIndexes()) },
		total:  func(m Model) int { return len(m.containers) },
		cursor: func(m Model) int { return m.containerCursor },
		row: func(m Model, i int, width int, selected bool) string {
			return m.containerRow(m.containers[m.filteredContainerIndexes()[i]], "", width, selected)
		},
	},
	{
		kind: resourceServices, title: "Services", label: "services",
		empty:  "No compose.yaml found in this folder. Start lazycontainer next to one to manage its services here.",
		count:  func(m Model) int { return len(m.filteredServiceIndexes()) },
		total:  func(m Model) int { return len(m.project.Services) },
		cursor: func(m Model) int { return m.serviceCursor },
		row: func(m Model, i int, width int, selected bool) string {
			return m.serviceRow(m.project.Services[m.filteredServiceIndexes()[i]], width, selected)
		},
	},
	{
		kind: resourceImages, title: "Images", label: "images",
		empty:  "No images yet. Press a to pull one, or b to build one.",
		count:  func(m Model) int { return len(m.filteredImageIndexes()) },
		total:  func(m Model) int { return len(m.images) },
		cursor: func(m Model) int { return m.imageCursor },
		row: func(m Model, i int, width int, selected bool) string {
			image := m.images[m.filteredImageIndexes()[i]]
			return sideRow(shortImageRef(image.Name()), usedLabel(m.imageInUseCount(image.Name())), image.Size(), width, selected)
		},
	},
	{
		kind: resourceBuilder, title: "Builder", label: "builder", single: true,
		count: func(m Model) int { return boolCount(m.builderMatchesFilter()) },
		value: func(m Model) string { return stateLabel(m.builder.State()) },
	},
	{
		kind: resourceVolumes, title: "Volumes", label: "volumes",
		empty:  "No volumes yet. Press C to create one.",
		count:  func(m Model) int { return len(m.filteredVolumeIndexes()) },
		total:  func(m Model) int { return len(m.volumes) },
		cursor: func(m Model) int { return m.volumeCursor },
		row: func(m Model, i int, width int, selected bool) string {
			volume := m.volumes[m.filteredVolumeIndexes()[i]]
			return sideRow(volume.Name(), usedLabel(m.volumeInUseCount(volume.Name())), volume.Size(), width, selected)
		},
	},
	{
		kind: resourceNetworks, title: "Networks", label: "networks",
		empty:  "No networks yet. Press C to create one.",
		count:  func(m Model) int { return len(m.filteredNetworkIndexes()) },
		total:  func(m Model) int { return len(m.networks) },
		cursor: func(m Model) int { return m.networkCursor },
		row: func(m Model, i int, width int, selected bool) string {
			network := m.networks[m.filteredNetworkIndexes()[i]]
			return sideRow(network.Name(), usedLabel(m.networkInUseCount(network.Name())), emptyDash(network.Configuration.Mode), width, selected)
		},
	},
	{
		kind: resourceMachines, title: "Machines", label: "machines",
		empty:  "No machines yet. A machine is a small Linux VM that keeps its state. Press M to create one.",
		count:  func(m Model) int { return len(m.filteredMachineIndexes()) },
		total:  func(m Model) int { return len(m.machines) },
		cursor: func(m Model) int { return m.machineCursor },
		row: func(m Model, i int, width int, selected bool) string {
			machine := m.machines[m.filteredMachineIndexes()[i]]
			note := ""
			if machine.Default {
				note = "default"
			}
			return sideRow(machine.Name(), note, stateLabel(machine.State()), width, selected)
		},
	},
	{
		kind: resourceRegistries, title: "Registries", label: "registries",
		empty:  "Not logged in to any registry. Press g to log in.",
		count:  func(m Model) int { return len(m.filteredRegistryIndexes()) },
		total:  func(m Model) int { return len(m.registries) },
		cursor: func(m Model) int { return m.registryCursor },
		row: func(m Model, i int, width int, selected bool) string {
			registry := m.registries[m.filteredRegistryIndexes()[i]]
			return sideRow(registry.Name(), "", registry.User(), width, selected)
		},
	},
	{
		kind: resourceSystem, title: "System", label: "system", single: true,
		count: func(m Model) int { return m.filteredSystemCount() },
		value: func(m Model) string { return stateLabel(m.system.Status) },
	},
}

func sectionFor(kind resourceKind) section {
	for _, s := range sections {
		if s.kind == kind {
			return s
		}
	}
	return section{}
}

func boolCount(value bool) int {
	if value {
		return 1
	}
	return 0
}

func resourceLabel(kind resourceKind) string {
	if s := sectionFor(kind); s.label != "" {
		return s.label
	}
	return "resource"
}

func (m Model) visibleCount(kind resourceKind) int {
	if s := sectionFor(kind); s.count != nil {
		return s.count(m)
	}
	return 0
}

func (m Model) cursorFor(kind resourceKind) int {
	if s := sectionFor(kind); s.cursor != nil {
		return s.cursor(m)
	}
	return 0
}

// sideHit is what a click on a sidebar line selects. index is -1 on a heading.
type sideHit struct {
	kind  resourceKind
	index int
	ok    bool
}

// sidebar is the drawn column plus a hit target for every line.
type sidebar struct {
	lines []string
	hits  []sideHit
	order []resourceKind // sections from top to bottom, for tab
}

func (s *sidebar) add(line string, hit sideHit) {
	s.lines = append(s.lines, line)
	s.hits = append(s.hits, hit)
}

// buildSidebar draws the resource column. Kinds that hold something are lists
// with a heading. Empty kinds, the builder and the system need only a line each,
// so they sit together below and the lists get the room. Focusing a section never
// moves it, which keeps tab going steadily down the column.
func (m Model) buildSidebar(width int, height int) sidebar {
	var lists, singles []section
	for _, s := range sections {
		if !s.single && s.count(m) > 0 {
			lists = append(lists, s)
		} else {
			singles = append(singles, s)
		}
	}

	var out sidebar
	for _, s := range append(append([]section(nil), lists...), singles...) {
		out.order = append(out.order, s.kind)
	}

	rows, gaps := m.sidebarRows(lists, len(singles), height)
	for _, s := range lists {
		granted, shown := rows[s.kind]
		if !shown {
			continue
		}
		if len(out.lines) > 0 && gaps {
			out.add("", sideHit{})
		}
		out.add(m.sectionHeading(s, width), sideHit{kind: s.kind, index: -1, ok: true})
		count := s.count(m)
		start := visibleStart(s.cursor(m), granted, count)
		for i := start; i < min(start+granted, count); i++ {
			selected := s.kind == m.active && i == s.cursor(m)
			line := s.row(m, i, width, selected)
			if selected {
				line = onSurface(line, width)
			}
			out.add(line, sideHit{kind: s.kind, index: i, ok: true})
		}
	}
	if gaps && len(singles) > 0 {
		out.add("", sideHit{})
	}
	for _, s := range singles {
		if len(out.lines) >= height {
			break
		}
		out.add(m.singleRow(s, width), sideHit{kind: s.kind, index: 0, ok: true})
	}
	return out
}

// sidebarRows shares height among the lists. The focused list is served first
// and gets twice the share of the rest. gaps reports whether there is room for
// blank lines between sections; they are the first thing to go.
func (m Model) sidebarRows(lists []section, singles int, height int) (map[resourceKind]int, bool) {
	rows := make(map[resourceKind]int, len(lists))
	wants := make(map[resourceKind]int, len(lists))
	need := 0
	for _, s := range lists {
		wants[s.kind] = s.count(m)
		need += 1 + min(wants[s.kind], 3)
	}
	gapCount := len(lists) // between lists, and before the one-line group
	gaps := need+singles+gapCount <= height

	budget := height
	if gaps {
		budget -= gapCount
	}
	if need+singles <= height {
		budget -= singles
	}

	// Headings first, the focused one ahead of the others.
	for _, focused := range []bool{true, false} {
		for _, s := range lists {
			if (s.kind == m.active) == focused && budget >= 2 {
				rows[s.kind] = 1
				budget -= 2
			}
		}
	}
	for progressed := true; progressed && budget > 0; {
		progressed = false
		for _, s := range lists {
			if _, shown := rows[s.kind]; !shown {
				continue
			}
			step := 1
			if s.kind == m.active {
				step = 2
			}
			for ; step > 0 && budget > 0 && rows[s.kind] < wants[s.kind]; step-- {
				rows[s.kind]++
				budget--
				progressed = true
			}
		}
	}
	return rows, gaps
}

func (m Model) sectionHeading(s section, width int) string {
	style := mutedStyle
	if s.kind == m.active {
		style = strongStyle
	}
	return truncate(style.Render(s.title)+"  "+faintStyle.Render(countLabel(s.count(m), s.total(m))), width)
}

func countLabel(shown int, total int) string {
	if shown == total {
		return strconv.Itoa(total)
	}
	return fmt.Sprintf("%d of %d", shown, total)
}

func (m Model) singleRow(s section, width int) string {
	value := faintStyle.Render("none")
	if s.value != nil {
		value = s.value(m)
	}
	if s.kind == m.active {
		return onSurface(sideColumns(strongStyle.Render(s.title), value, width), width)
	}
	return sideColumns(mutedStyle.Render(s.title), value, width)
}

func (m Model) emptyMessage(s section) string {
	if activeFilter(m.filter) != "" {
		return "Nothing matches " + strconv.Quote(m.filter)
	}
	if s.kind == resourceServices && m.projectErr != nil {
		return "compose error: " + m.projectErr.Error()
	}
	return s.empty
}

// sideColumns places two styled strings at the edges of a row, keeping a one
// cell margin on the right so the selection background does not clip the text.
func sideColumns(left string, right string, width int) string {
	room := width - 1 - cellWidth(right) - 1
	left = truncate(left, max(room, 4))
	return truncate(padRight(left, room)+" "+right, width)
}

// sideRow is the common shape of a list row: name, a quiet note, a value.
func sideRow(name string, note string, value string, width int, selected bool) string {
	style := textStyle
	if selected {
		style = strongStyle
	}
	right := mutedStyle.Render(padLeft(value, 9))
	if width >= 40 && note != "" {
		right = faintStyle.Render(note) + "  " + right
	}
	return sideColumns("  "+style.Render(name), right, width)
}

func stateLabel(state string) string {
	switch strings.ToLower(strings.TrimSpace(state)) {
	case "running", "ready", "active":
		return runningStyle.Render("●") + " " + mutedStyle.Render("running")
	case "", "not created", "unknown":
		return faintStyle.Render(emptyDash(state))
	default:
		return stoppedStyle.Render("○") + " " + mutedStyle.Render(state)
	}
}

func usedLabel(count int) string {
	switch count {
	case 0:
		return "unused"
	case 1:
		return "in use"
	default:
		return fmt.Sprintf("in use ×%d", count)
	}
}

// containerRow shows a container's identity colour, name and live load. alias
// replaces the name, for a compose service backed by the container.
func (m Model) containerRow(c containercli.Container, alias string, width int, selected bool) string {
	name := c.Name()
	color := m.colorOf(name)
	if alias != "" {
		name = alias
	}
	if c.State() != "running" {
		style := mutedStyle
		if selected {
			style = strongStyle
		}
		return sideColumns(faintStyle.Render("○ ")+style.Render(name), faintStyle.Render(c.State()), width)
	}
	style := textStyle
	if selected {
		style = strongStyle
	}
	cpu, memory := "", ""
	if sample, ok := m.latestStatSample(c.Name()); ok {
		if sample.hasCPU {
			cpu = fmt.Sprintf("%.0f%%", sample.cpuPercent)
		}
		if sample.hasMemory {
			memory = compactBytes(sample.memoryBytes)
		}
	}
	right := mutedStyle.Render(padLeft(cpu, 5) + padLeft(memory, 9))
	if width >= 46 {
		values, _ := historyValues(m.statHistoryForContainer(c.Name()), func(s statHistorySample) (float64, bool) { return s.cpuPercent, s.hasCPU })
		right = sparkline(values, 10, sparkScale(values), tintRamp(color)) + right
	}
	left := lipglossFg(color).Render("● ") + style.Render(name)
	if label, ok := ops.SandboxOf(c); ok && label.Owner != "" {
		if noted := left + "  " + faintStyle.Render(label.Owner); cellWidth(noted)+cellWidth(right)+2 <= width {
			left = noted
		}
	}
	return sideColumns(left, right, width)
}

// sparkScale fits a small chart to its own range, with a floor so an idle
// container does not look busy.
func sparkScale(values []float64) float64 {
	return max(peak(values)*1.1, 10)
}

// shortImageRef drops the parts of a reference everyone knows: Docker Hub's host
// and its library namespace.
func shortImageRef(ref string) string {
	ref = strings.TrimPrefix(ref, "docker.io/")
	return strings.TrimPrefix(ref, "library/")
}

// compactBytes is a short size without needless decimals: "16 MB", "1.2 GB".
func compactBytes(value float64) string {
	units := []string{"B", "KB", "MB", "GB", "TB"}
	unit := 0
	for value >= 1000 && unit < len(units)-1 {
		value /= 1024
		unit++
	}
	if unit > 0 && value < 10 {
		return strconv.FormatFloat(value, 'f', 1, 64) + " " + units[unit]
	}
	return strconv.FormatFloat(value, 'f', 0, 64) + " " + units[unit]
}

func visibleStart(cursor int, height int, total int) int {
	if height <= 0 || total <= height {
		return 0
	}
	return clamp(cursor-height/2, 0, total-height)
}
