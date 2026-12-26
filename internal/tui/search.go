package tui

import (
	"fmt"
	"strings"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
)

// Search finds text in whatever the main column shows: logs, output, JSON. It
// ignores case until the query has a capital letter in it.

type search struct {
	typing bool
	input  lineInput
	query  string
}

func (m Model) startSearch() (tea.Model, tea.Cmd) {
	m.search.typing = true
	m.search.input = newLineInput(m.search.query)
	return m, nil
}

func (s search) matches(line string) bool {
	if s.query == "" {
		return false
	}
	return len(findAll(ansi.Strip(line), s.query)) > 0
}

// findAll returns the byte ranges of every match in plain text.
func findAll(line string, query string) [][2]int {
	if query == "" {
		return nil
	}
	if query == strings.ToLower(query) {
		// Lowering can change the length of a few characters. Matching on the
		// original would then highlight the wrong place, so skip those lines.
		if lower := strings.ToLower(line); len(lower) == len(line) {
			line = lower
		}
	}
	var out [][2]int
	for at := 0; ; {
		i := strings.Index(line[at:], query)
		if i < 0 {
			return out
		}
		out = append(out, [2]int{at + i, at + i + len(query)})
		at += i + len(query)
	}
}

func (m Model) handleSearchKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch msg.String() {
	case "ctrl+c":
		m.stopStream()
		return m, tea.Quit
	case "esc":
		m.search = search{}
		return m, nil
	case "enter":
		m.search.typing = false
		return m, nil
	}
	if m.search.input.handle(msg) {
		m.search.query = m.search.input.String()
		// Start from the newest match, which is where a log is being read.
		m.jumpToMatch(-1, m.panelOffset+m.panelPageSize())
	}
	return m, nil
}

// stepMatch moves to the next match below (1) or above (-1) the current view.
func (m *Model) stepMatch(direction int) {
	from := m.panelOffset
	if direction < 0 {
		from = m.panelOffset + m.panelPageSize()/2
	} else {
		from += m.panelPageSize() / 2
	}
	m.jumpToMatch(direction, from)
}

// jumpToMatch scrolls so the nearest match in a direction sits mid screen. With
// none left that way, it wraps around.
func (m *Model) jumpToMatch(direction int, from int) {
	lines := m.panelLines()
	if len(lines) == 0 || m.search.query == "" {
		return
	}
	at := clamp(from+direction, 0, len(lines)-1)
	for range lines {
		if m.search.matches(lines[at]) {
			m.panelOffset = at - m.panelPageSize()/2
			m.clampPanelOffset()
			m.logFollow = m.panelOffset >= m.maxPanelOffset()
			return
		}
		at = (at + direction + len(lines)) % len(lines)
	}
}

func (m Model) panelLines() []string {
	l, ok := m.layout()
	if !ok {
		return nil
	}
	return m.panel(l.mainW, l.textH).lines
}

// highlight marks the matches in a line that is already styled for display.
func (s search) highlight(line string) string {
	ranges := findAll(ansi.Strip(line), s.query)
	if len(ranges) == 0 {
		return line
	}
	plain := ansi.Strip(line)
	var out strings.Builder
	column := 0
	for _, r := range ranges {
		start, end := cellWidth(plain[:r[0]]), cellWidth(plain[:r[1]])
		out.WriteString(ansi.Cut(line, column, start))
		out.WriteString("\x1b[0m" + searchMatchStyle.Render(plain[r[0]:r[1]]))
		column = end
	}
	out.WriteString(ansi.Cut(line, column, cellWidth(plain)))
	return out.String()
}

// searchStatus is the footer while a search is active.
func (m Model) searchStatus() (string, bool) {
	if !m.search.typing && m.search.query == "" {
		return "", false
	}
	count := 0
	for _, line := range m.panelLines() {
		if m.search.matches(line) {
			count++
		}
	}
	found := fmt.Sprintf("%d lines", count)
	switch count {
	case 0:
		found = "nothing"
	case 1:
		found = "1 line"
	}
	if m.search.typing {
		return mutedStyle.Render("find ") + m.search.input.view(max(m.width/3, 12)) + "  " + faintStyle.Render(found), true
	}
	return mutedStyle.Render("find ") + strongStyle.Render(m.search.query) + "  " + faintStyle.Render(found), true
}
