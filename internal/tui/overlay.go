package tui

import (
	"strings"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
)

// placeOverlay draws box over base with its top-left corner at (x, y). Both are
// newline-separated screens that may contain colour; cells outside the box are
// left exactly as they were.
func placeOverlay(base string, box string, x int, y int) string {
	baseLines := strings.Split(base, "\n")
	boxLines := strings.Split(box, "\n")
	for i, boxLine := range boxLines {
		row := y + i
		if row < 0 || row >= len(baseLines) {
			continue
		}
		line := baseLines[row]
		if gap := x - cellWidth(line); gap > 0 {
			line += strings.Repeat(" ", gap)
		}
		left := ansi.Truncate(line, x, "")
		right := ansi.TruncateLeft(line, x+cellWidth(boxLine), "")
		baseLines[row] = left + "\x1b[0m" + boxLine + "\x1b[0m" + right
	}
	return strings.Join(baseLines, "\n")
}

// dimScreen flattens a rendered screen to a single faint colour so a popup on
// top of it reads as the only active thing.
func dimScreen(screen string) string {
	lines := strings.Split(screen, "\n")
	for i, line := range lines {
		lines[i] = backdropStyle.Render(ansi.Strip(line))
	}
	return strings.Join(lines, "\n")
}

// popup renders a titled box centred over the dimmed main screen.
func (m Model) popup(base string, title string, lines []string, width int) string {
	width = clamp(width, 24, m.width-4)
	maxLines := m.height - 6
	if maxLines > 0 && len(lines) > maxLines {
		lines = lines[:maxLines]
	}
	content := append([]string{tabActiveStyle.Render(truncate(title, width-4)), ""}, lines...)
	box := popupStyle.Width(width - 2).Render(strings.Join(content, "\n"))
	x := (m.width - lipgloss.Width(box)) / 2
	y := (m.height - lipgloss.Height(box)) / 3
	return placeOverlay(dimScreen(base), box, max(x, 0), max(y, 0))
}
