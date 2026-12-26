package tui

import (
	"fmt"
	"strings"
	"time"

	"github.com/pzep1/lazycontainer/internal/appmeta"
	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

// statusLifetime is how long a message stays in the footer. After that the
// footer goes back to being quiet.
const statusLifetime = 6 * time.Second

func (m Model) View() string {
	if m.width == 0 || m.height == 0 {
		return ""
	}
	l, ok := m.layout()
	if !ok {
		return fmt.Sprintf("%s needs at least %dx%d", appmeta.Name, minWidth, minHeight)
	}
	if m.showHelp {
		return m.renderHelp()
	}
	if m.palette == nil && m.yard != nil {
		return m.renderYard()
	}
	screen := m.renderScreen(l)
	if m.graphics.Images {
		// Pictures outlive the text around them, so clear away the Yard's.
		screen = ClearImages() + screen
	}
	switch {
	case m.menu != nil:
		return m.renderMenuOverlay(screen)
	case m.bulkMenu != nil:
		return m.renderBulkMenuOverlay(screen)
	case m.prompt != promptNone:
		return m.renderPrompt(screen)
	case m.confirm != nil:
		return m.renderConfirm(screen)
	case m.palette != nil:
		return m.renderPalette(screen)
	}
	return screen
}

// renderScreen composes the frame line by line from the layout.
func (m Model) renderScreen(l layout) string {
	rows := make([]string, m.height)
	margin := strings.Repeat(" ", l.padX)
	rows[l.headerY] = margin + m.renderHeader(m.width-2*l.padX)
	rows[l.footerY] = margin + m.renderFooter(m.width-2*l.padX)

	main := m.renderMain(l)
	for i := 0; i < l.bodyH; i++ {
		line := margin
		if l.sideW > 0 {
			side := ""
			if i < len(l.side.lines) {
				side = l.side.lines[i]
			}
			line += padRight(side, l.sideW) + strings.Repeat(" ", columnGap)
		}
		if i < len(main) {
			line += main[i]
		}
		rows[l.bodyY+i] = line
	}
	return strings.Join(rows, "\n")
}

// renderHeader is the name on the left and the fleet's vital signs on the right.
// Figures drop off from the end when space runs out.
func (m Model) renderHeader(width int) string {
	left := brandStyle.Render(appmeta.Name)
	switch {
	case !m.loaded && m.system.Status == "":
	case m.system.Status != "running":
		left += "  " + errorStyle.Render("● "+m.servicesState())
	case m.system.APIServerVersion != "" && width > 90:
		left += "  " + faintStyle.Render("container "+shortVersion(m.system.APIServerVersion))
	}

	var figures []string
	add := func(label string, value string) {
		figures = append(figures, mutedStyle.Render(label+" ")+strongStyle.Render(value))
	}
	if running := m.runningCount(); len(m.containers) > 0 {
		add("up", fmt.Sprintf("%d/%d", running, len(m.containers)))
	}
	if fleet := m.fleet(); fleet.sampled > 0 {
		add("cpu", fmt.Sprintf("%.0f%%", fleet.cpu))
		add("mem", compactBytes(fleet.memory))
		if fleet.hasNetwork {
			add("↓", compactBytes(fleet.receive)+"/s")
			add("↑", compactBytes(fleet.send)+"/s")
		}
	}
	if total := m.systemUsage.Total(); total > 0 {
		add("disk", compactBytes(float64(total)))
	}
	for len(figures) > 0 {
		right := strings.Join(figures, "   ")
		if gap := width - cellWidth(left) - cellWidth(right); gap >= 4 {
			return left + strings.Repeat(" ", gap) + right
		}
		figures = figures[:len(figures)-1]
	}
	return truncate(left, width)
}

func (m Model) servicesState() string {
	if m.system.Status == "" {
		return "not running"
	}
	return m.system.Status
}

// shortVersion reduces "container-apiserver version 1.0.0 (build…)" to "1.0.0".
func shortVersion(value string) string {
	for _, field := range strings.Fields(value) {
		if field[0] >= '0' && field[0] <= '9' {
			return field
		}
	}
	return value
}

// renderFooter shows what just happened on the left and what you can do next on
// the right.
func (m Model) renderFooter(width int) string {
	if m.filtering {
		left := keyHintStyle.Render("/") + " " + m.filterInput.view(max(width/2, 12))
		return footerColumns(left, keyHints([][2]string{{"enter", "keep"}, {"esc", "cancel"}}), width)
	}
	if found, active := m.searchStatus(); active {
		keys := [][2]string{{"n", "older"}, {"N", "newer"}, {"esc", "clear"}}
		if m.search.typing {
			keys = [][2]string{{"enter", "keep"}, {"esc", "cancel"}}
		}
		return footerColumns(found, keyHints(keys), width)
	}
	left := ""
	switch {
	case m.busy != "":
		left = stoppedStyle.Render(spinnerFrame()) + " " + mutedStyle.Render(m.busy)
	case m.err != nil:
		left = errorStyle.Render(m.statusLine)
	case m.statusLine != "" && time.Since(m.statusAt) < statusLifetime:
		left = mutedStyle.Render(m.statusLine)
	case activeFilter(m.filter) != "":
		left = mutedStyle.Render("filter ") + strongStyle.Render(m.filter) + faintStyle.Render("  esc clears")
	case !m.autoRefresh:
		left = stoppedStyle.Render("paused") + faintStyle.Render("  u resumes")
	}
	pairs := m.footerKeyHints()
	const always = 3
	for len(pairs) > always && cellWidth(keyHints(pairs)) > width-min(cellWidth(left), width/2)-3 {
		pairs = append(pairs[:len(pairs)-always-1:len(pairs)-always-1], pairs[len(pairs)-always:]...)
	}
	return footerColumns(left, keyHints(pairs), width)
}

func footerColumns(left string, right string, width int) string {
	room := width - cellWidth(right) - 2
	if room < 8 {
		return truncate(left, width)
	}
	return padRight(truncate(left, room), room+2) + right
}

// footerKeyHints is the few keys that matter most here. The last three are always
// the way to everything else.
func (m Model) footerKeyHints() [][2]string {
	var pairs [][2]string
	switch m.active {
	case resourceContainers:
		pairs = [][2]string{{"s", "start"}, {"x", "stop"}, {"l", "logs"}, {"e", "shell"}}
		if c, ok := m.selectedContainer(); ok {
			if c.State() == "running" {
				pairs = [][2]string{{"l", "logs"}, {"e", "shell"}, {"x", "stop"}, {"ctrl+r", "restart"}}
			} else {
				pairs = [][2]string{{"s", "start"}, {"l", "logs"}, {"d", "delete"}}
			}
		}
	case resourceServices:
		pairs = [][2]string{{"u", "up"}, {"U", "up all"}, {"d", "down"}, {"l", "logs"}}
	case resourceImages:
		pairs = [][2]string{{"R", "run"}, {"a", "pull"}, {"b", "build"}, {"d", "delete"}}
	case resourceVolumes, resourceNetworks:
		pairs = [][2]string{{"C", "create"}, {"d", "delete"}, {"p", "prune"}}
	case resourceMachines:
		pairs = [][2]string{{"e", "shell"}, {"M", "create"}, {"S", "default"}}
	case resourceRegistries:
		pairs = [][2]string{{"g", "log in"}, {"d", "log out"}}
	case resourceBuilder, resourceSystem:
		pairs = [][2]string{{"s", "start"}, {"x", "stop"}}
	}
	return append(pairs, [2]string{"y", "yard"}, [2]string{"ctrl+p", "find anything"}, [2]string{"?", "help"})
}

// keyHints renders "key label   key label" with bright keys and quiet labels.
func keyHints(pairs [][2]string) string {
	segments := make([]string, 0, len(pairs))
	for _, p := range pairs {
		segments = append(segments, keyHintStyle.Render(p[0])+" "+mutedStyle.Render(p[1]))
	}
	return strings.Join(segments, "   ")
}

func spinnerFrame() string {
	frames := []rune("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
	return string(frames[time.Now().UnixMilli()/100%int64(len(frames))])
}

// fleetTotals sums the latest reading of every running container.
type fleetTotals struct {
	cpu, memory, receive, send float64
	hasNetwork                 bool
	sampled                    int
}

func (m Model) fleet() fleetTotals {
	var total fleetTotals
	for _, c := range m.containers {
		if c.State() != "running" {
			continue
		}
		sample, ok := m.latestStatSample(c.Name())
		if !ok {
			continue
		}
		total.sampled++
		total.cpu += sample.cpuPercent
		total.memory += sample.memoryBytes
		if sample.hasNetwork {
			total.hasNetwork = true
			total.receive += sample.receiveRate
			total.send += sample.sendRate
		}
	}
	return total
}

// renderMain draws the right column: what is selected, its tabs, and the active
// tab's content.
func (m Model) renderMain(l layout) []string {
	lines := make([]string, 0, l.bodyH)
	if setup := m.setupLines(l.mainW); setup != nil {
		return setup
	}
	if l.titleY >= 0 {
		lines = append(lines, truncate(m.mainTitle(l.mainW), l.mainW), "")
	}
	lines = append(lines, m.renderTabs(l.mainW), "")
	content := m.panel(l.mainW, l.textH)
	offset := m.panelOffset
	return append(lines, content.window(l.mainW, l.textH, &offset, m.search)...)
}

// mainTitle names the selection. Containers wear their identity colour.
func (m Model) mainTitle(width int) string {
	if m.bufferKind == bufOutput {
		return strongStyle.Render(m.panelTitle)
	}
	container, isContainer := m.selectedContainer()
	switch m.active {
	case resourceContainers:
		if !isContainer {
			return strongStyle.Render("Containers")
		}
		return m.containerTitle(container, container.Name(), width)
	case resourceServices:
		service, ok := m.selectedService()
		if !ok {
			return strongStyle.Render("Services")
		}
		if container, ok := m.serviceContainer(service); ok {
			return m.containerTitle(container, service.Name, width)
		}
		return strongStyle.Render(service.Name) + "  " + mutedStyle.Render("not created")
	case resourceImages:
		if image, ok := m.selectedImage(); ok {
			return strongStyle.Render(shortImageRef(image.Name())) + "  " + mutedStyle.Render(image.Size())
		}
	case resourceBuilder:
		return strongStyle.Render("Builder") + "  " + stateLabel(m.builder.State())
	case resourceSystem:
		return strongStyle.Render("System") + "  " + stateLabel(m.system.Status)
	}
	if name := m.selectionTitle(); name != "" {
		return strongStyle.Render(name)
	}
	return strongStyle.Render(sectionFor(m.active).title)
}

func (m Model) containerTitle(c containercli.Container, name string, width int) string {
	now := effectiveNow(m.lastUpdated)
	if c.State() != "running" {
		return chip(name, theme.Faint) + "  " + mutedStyle.Render(c.State())
	}
	facts := []string{"up " + c.Uptime(now)}
	if label, ok := ops.SandboxOf(c); ok {
		facts = []string{"sandbox"}
		if label.Owner != "" {
			facts = append(facts, "by "+label.Owner)
		}
		if left := timeLeft(label, now); left != "" {
			facts = append(facts, "gone in "+left)
		}
	}
	if ip := c.IP(); ip != "" {
		facts = append(facts, ip)
	}
	for _, port := range c.Configuration.PublishedPorts {
		facts = append(facts, fmt.Sprintf(":%d", port.HostPort))
	}
	title := chip(name, m.colorOf(c.Name()))
	for len(facts) > 1 && cellWidth(title)+2+cellWidth(strings.Join(facts, "   ")) > width {
		facts = facts[:len(facts)-1]
	}
	return title + "  " + mutedStyle.Render(strings.Join(facts, "   "))
}

func (m Model) selectionTitle() string {
	switch m.active {
	case resourceVolumes:
		if v, ok := m.selectedVolume(); ok {
			return v.Name()
		}
	case resourceNetworks:
		if n, ok := m.selectedNetwork(); ok {
			return n.Name()
		}
	case resourceMachines:
		if mm, ok := m.selectedMachine(); ok {
			return mm.Name()
		}
	case resourceRegistries:
		if r, ok := m.selectedRegistry(); ok {
			return r.Name()
		}
	}
	return ""
}

const tabGap = 3

func (m Model) renderTabs(width int) string {
	if m.bufferKind == bufOutput {
		if m.job != nil && !m.job.follow && m.panelTitle == m.job.title {
			return faintStyle.Render("esc leaves it running   x stops it")
		}
		return faintStyle.Render("esc returns")
	}
	if s := sectionFor(m.active); !s.single && s.count(m) == 0 {
		return ""
	}
	active := m.activeMainTab()
	var out strings.Builder
	used := 0
	for i, t := range m.activeTabs() {
		label := m.tabLabel(t)
		if i > 0 {
			if used+tabGap+len(label) > width {
				break
			}
			out.WriteString(strings.Repeat(" ", tabGap))
			used += tabGap
		}
		if t == active {
			out.WriteString(strongStyle.Render(label))
		} else {
			out.WriteString(mutedStyle.Render(label))
		}
		used += len(label)
	}
	return out.String()
}

// tabAtColumn is the tab drawn at a column of the tab line.
func (m Model) tabAtColumn(column int, width int) (mainTab, bool) {
	if m.bufferKind == bufOutput {
		return tabConfig, false
	}
	at := 0
	for i, t := range m.activeTabs() {
		label := m.tabLabel(t)
		if i > 0 {
			at += tabGap
		}
		if at+len(label) > width && i > 0 {
			break
		}
		if column >= at-1 && column <= at+len(label) {
			return t, true
		}
		at += len(label)
	}
	return tabConfig, false
}

// setupLines replaces the main column when there is nothing to show because the
// CLI is missing or its services are off. It says what to do about it.
func (m Model) setupLines(width int) []string {
	if !m.loaded || m.system.Status == "running" || m.bufferKind == bufOutput {
		return nil
	}
	if m.active == resourceSystem && m.activeMainTab() == tabLogs {
		return nil
	}
	if m.err != nil && strings.Contains(m.err.Error(), "executable file not found") {
		return []string{
			strongStyle.Render("Apple's container CLI is not installed"), "",
			mutedStyle.Render("lazycontainer drives it, so it needs to be there first:"), "",
			"  " + textStyle.Render("brew install container"), "",
			mutedStyle.Render("To look around without installing anything, quit and run:"), "",
			"  " + textStyle.Render(appmeta.Name+" --demo"),
		}
	}
	lines := []string{
		strongStyle.Render("Container services are not running"), "",
		mutedStyle.Render("Press ") + keyHintStyle.Render("s") + mutedStyle.Render(" to start them."),
	}
	if m.busy != "" {
		lines[2] = mutedStyle.Render("Starting. The first time can take a minute.")
	}
	if m.err != nil {
		lines = append(lines, "")
		for _, line := range wrapText(m.err.Error(), width) {
			lines = append(lines, faintStyle.Render(line))
		}
	}
	return lines
}

// renderConfirm asks before anything destructive.
func (m Model) renderConfirm(base string) string {
	width := clamp(cellWidth(m.confirm.label)+8, 40, max(m.width-8, 24))
	lines := []string{keyHints([][2]string{{"y", "yes"}, {"n", "no"}})}
	return m.popup(base, m.confirm.label, lines, width)
}
