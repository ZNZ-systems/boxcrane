package tui

import (
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/appmeta"
)

type helpGroup struct {
	title string
	keys  [][2]string
}

func helpGroups() []helpGroup {
	return []helpGroup{
		{"Getting around", [][2]string{
			{"↑ ↓", "move"},
			{"tab", "next section, shift+tab goes back"},
			{"1-9", "jump to a section"},
			{"[ ]", "previous, next tab"},
			{"pgup pgdn", "scroll"},
			{"home end", "top, bottom. end follows logs again"},
			{"+ _", "more or less room for the right side"},
			{"/", "filter the lists"},
			{"ctrl+f", "find text in logs or output, then n and N"},
			{"esc", "clear the search or filter, close output"},
		}},
		{"Everywhere", [][2]string{
			{"ctrl+p", "find any action, container or theme"},
			{"y", "the Yard, your fleet as a container port"},
			{"space", "actions for the selection"},
			{"B", "actions for all of them at once"},
			{":", "run any container command"},
			{";", "run one of your own commands"},
			{"r", "refresh now"},
			{"u", "pause or resume live updates"},
			{"o", "open the config file"},
			{"q", "quit"},
		}},
		{"Containers", [][2]string{
			{"s x", "start, stop"},
			{"ctrl+r", "restart"},
			{"K", "kill"},
			{"l", "logs"},
			{"f", "logs, full screen"},
			{"ctrl+b", "boot logs of its virtual machine"},
			{"e", "open a shell"},
			{"X", "run one command"},
			{"w", "open its first port in the browser"},
			{"c", "copy files in or out"},
			{"E", "export its filesystem"},
			{"v", "show or hide secret values"},
			{"d p", "delete, prune stopped"},
		}},
		{"Services", [][2]string{
			{"u U", "up one, up all"},
			{"d D", "down one, down all"},
			{"R", "recreate"},
			{"L", "logs of all of them together"},
		}},
		{"Images", [][2]string{
			{"R", "run"},
			{"N", "create without starting"},
			{"a", "pull"},
			{"b", "build"},
			{"t P", "tag, push"},
			{"O L", "save to, load from a file"},
			{"d p", "delete, prune unused"},
		}},
		{"Volumes and networks", [][2]string{
			{"C", "create"},
			{"d p", "delete, prune unused"},
		}},
		{"Machines", [][2]string{
			{"M m", "create, configure"},
			{"S", "set as default"},
			{"e l", "shell, logs"},
			{"x d", "stop, delete"},
		}},
		{"Registries, builder, system", [][2]string{
			{"g d", "log in, log out"},
			{"s x", "start, stop"},
		}},
	}
}

// helpBlock is one group as lines: a bright title, then keys and what they do.
func helpBlock(group helpGroup, width int) []string {
	const keyWidth = 12
	lines := []string{strongStyle.Render(group.title)}
	for _, kv := range group.keys {
		lines = append(lines, truncate(textStyle.Render(padRight(kv[0], keyWidth))+mutedStyle.Render(kv[1]), width))
	}
	return append(lines, "")
}

// helpLines flows the groups into as many columns as fit, always adding to the
// shortest one.
func helpLines(width int) []string {
	const gap = 4
	count := clamp((width+gap)/(44+gap), 1, 3)
	columnWidth := (width - gap*(count-1)) / count
	columns := make([][]string, count)
	for _, group := range helpGroups() {
		shortest := 0
		for i := range columns {
			if len(columns[i]) < len(columns[shortest]) {
				shortest = i
			}
		}
		columns[shortest] = append(columns[shortest], helpBlock(group, columnWidth)...)
	}
	lines := columns[0]
	used := columnWidth
	for _, column := range columns[1:] {
		lines = sideBySide(lines, column, used, gap)
		used += gap + columnWidth
	}
	return lines
}

func (m Model) handleHelpKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch msg.String() {
	case "ctrl+c":
		m.stopStream()
		return m, tea.Quit
	case "?", "esc", "q", " ", "space":
		m.showHelp = false
		m.helpOffset = 0
		return m, nil
	case "up", "k":
		if m.helpOffset > 0 {
			m.helpOffset--
		}
		return m, nil
	case "down", "j":
		m.helpOffset = min(m.helpOffset+1, m.maxHelpOffset())
		return m, nil
	case "pgup":
		m.helpOffset -= 10
		if m.helpOffset < 0 {
			m.helpOffset = 0
		}
		return m, nil
	case "pgdown":
		m.helpOffset = min(m.helpOffset+10, m.maxHelpOffset())
		return m, nil
	case "home":
		m.helpOffset = 0
		return m, nil
	}
	return m, nil
}

func (m Model) renderHelp() string {
	l, ok := m.layout()
	if !ok {
		return ""
	}
	width := m.width - 2*l.padX
	margin := strings.Repeat(" ", l.padX)
	rows := make([]string, m.height)
	rows[l.headerY] = margin + brandStyle.Render(appmeta.Name) + "  " + mutedStyle.Render("keys")
	offset := m.helpOffset
	for i, line := range windowLines(helpLines(width), width, l.bodyH, &offset) {
		rows[l.bodyY+i] = margin + line
	}
	rows[l.footerY] = margin + keyHints([][2]string{{"↑/↓", "scroll"}, {"esc", "close"}})
	return strings.Join(rows, "\n")
}

func (m Model) maxHelpOffset() int {
	l, ok := m.layout()
	if !ok {
		return 0
	}
	return max(len(helpLines(m.width-2*l.padX))-l.bodyH, 0)
}
