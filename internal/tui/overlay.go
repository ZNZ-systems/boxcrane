package tui

import (
	"strings"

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

// popup renders a titled panel over the dimmed main screen. It is a filled block
// with room around the text; the fill is the only thing marking its edge.
func (m Model) popup(base string, title string, lines []string, width int) string {
	return m.popupOver(dimScreen(base), title, lines, width)
}

// popupOver is popup without dimming what is behind it.
func (m Model) popupOver(base string, title string, lines []string, width int) string {
	const padX, padY = 3, 1
	width = clamp(width, 24, m.width-4)
	inner := width - 2*padX
	if room := m.height - 2*padY - 4; room > 0 && len(lines) > room {
		lines = lines[:room]
	}
	content := append([]string{"", strongStyle.Render(truncate(title, inner)), ""}, lines...)
	content = append(content, "")
	margin := strings.Repeat(" ", padX)
	for i, line := range content {
		content[i] = onSurface(margin+truncate(line, inner), width)
	}
	x := (m.width - width) / 2
	y := (m.height - len(content)) / 3
	return placeOverlay(base, strings.Join(content, "\n"), max(x, 0), max(y, 0))
}

// popupInner is the text width inside a popup of the given width.
func (m Model) popupInner(width int) int {
	return clamp(width, 24, m.width-4) - 6
}
