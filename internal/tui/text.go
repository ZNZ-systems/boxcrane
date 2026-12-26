package tui

import (
	"strings"

	"github.com/charmbracelet/x/ansi"
)

// All helpers in this file measure text in terminal cells, not bytes. Names,
// log lines and command output can carry multi-byte runes, wide characters and
// colour escapes; counting bytes would misalign columns and could cut an escape
// sequence in half, leaking colour into the rest of the screen.

// cellWidth is the number of terminal columns value occupies.
func cellWidth(value string) int {
	return ansi.StringWidth(value)
}

// truncate shortens value to width columns, marking the cut with an ellipsis.
// Escape sequences are preserved so a styled string stays correctly terminated.
func truncate(value string, width int) string {
	value = stripNewline(value)
	if width <= 0 {
		return ""
	}
	if cellWidth(value) <= width {
		return value
	}
	return ansi.Truncate(value, width, "…")
}

func stripNewline(value string) string {
	if !strings.ContainsAny(value, "\n\r") {
		return value
	}
	return strings.NewReplacer("\n", " ", "\r", " ").Replace(value)
}

// padRight left-aligns value in a field of width columns. It never truncates.
func padRight(value string, width int) string {
	if gap := width - cellWidth(value); gap > 0 {
		return value + strings.Repeat(" ", gap)
	}
	return value
}

// padLeft right-aligns value in a field of width columns so live-updating
// columns keep a constant width as values gain or lose digits. It never
// truncates.
func padLeft(value string, width int) string {
	if gap := width - cellWidth(value); gap > 0 {
		return strings.Repeat(" ", gap) + value
	}
	return value
}

// fitColumns places left and right at the two edges of a width-column row. The
// left column gives way first when both do not fit.
func fitColumns(left string, right string, width int) string {
	if width <= 0 {
		return ""
	}
	left = stripNewline(left)
	right = stripNewline(right)
	if cellWidth(left)+cellWidth(right)+1 > width {
		remaining := width - cellWidth(right) - 1
		if remaining < width/3 {
			remaining = width / 3
		}
		left = truncate(left, remaining)
	}
	spaces := width - cellWidth(left) - cellWidth(right)
	if spaces < 1 {
		spaces = 1
	}
	return truncate(left+strings.Repeat(" ", spaces)+right, width)
}

// sanitizeLine makes one line of untrusted output (container logs, command
// output) safe to place inside a panel. Colours are kept; everything that could
// move the cursor, clear the screen, set the title or ring the bell is dropped.
// A carriage return overwrites the line, as it would in a terminal, so progress
// bars collapse to their final state.
func sanitizeLine(line string) string {
	line = strings.TrimRight(line, "\r\n")
	if i := strings.LastIndexByte(line, '\r'); i >= 0 {
		line = line[i+1:]
	}
	line = strings.ReplaceAll(line, "\t", "    ")
	clean := true
	for i := 0; i < len(line); i++ {
		if line[i] < 0x20 || line[i] == 0x7f || line[i] == 0xc2 {
			clean = false
			break
		}
	}
	if clean {
		return line
	}

	var out strings.Builder
	styled := false
	state := byte(0)
	parser := ansi.NewParser()
	for len(line) > 0 {
		seq, width, n, next := ansi.DecodeSequence(line, state, parser)
		if n <= 0 {
			break
		}
		switch {
		case width > 0:
			out.WriteString(seq)
		case strings.HasPrefix(seq, "\x1b[") && strings.HasSuffix(seq, "m") && !strings.ContainsAny(seq, "<=>?"):
			out.WriteString(seq)
			styled = true
		}
		state = next
		line = line[n:]
	}
	if styled {
		out.WriteString("\x1b[0m")
	}
	return out.String()
}

// splitLines splits output into sanitized lines.
func splitLines(body string) []string {
	lines := strings.Split(strings.ReplaceAll(body, "\r\n", "\n"), "\n")
	for i, line := range lines {
		lines[i] = sanitizeLine(line)
	}
	return lines
}

// windowLines returns the height lines starting at offset, clamping offset in
// place and padding with blanks. Only the visible lines are measured, so the
// cost of a frame does not grow with the size of the buffer.
func windowLines(lines []string, width int, height int, offset *int) []string {
	maxOffset := len(lines) - height
	if maxOffset < 0 {
		maxOffset = 0
	}
	*offset = clamp(*offset, 0, maxOffset)
	end := *offset + height
	if end > len(lines) {
		end = len(lines)
	}
	visible := make([]string, 0, height)
	for _, line := range lines[*offset:end] {
		visible = append(visible, truncate(line, width))
	}
	for len(visible) < height {
		visible = append(visible, "")
	}
	return visible
}

func renderTextWindow(body string, width int, height int, offset *int) []string {
	return windowLines(splitLines(body), width, height, offset)
}
