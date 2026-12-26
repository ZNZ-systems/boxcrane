package tui

import (
	"math"
	"strings"
)

// Charts are solid: one column per reading, with eighth-block caps so the top
// edge moves smoothly instead of a whole row at a time.
var eighthBlocks = []rune(" ▁▂▃▄▅▆▇█")

// ramp is a colour gradient from the bottom of a chart to the top.
type ramp []rgb

func (r ramp) at(t float64) rgb {
	if len(r) == 0 {
		return 0
	}
	if len(r) == 1 || t <= 0 {
		return r[0]
	}
	if t >= 1 {
		return r[len(r)-1]
	}
	scaled := t * float64(len(r)-1)
	i := int(scaled)
	return mix(r[i], r[i+1], scaled-float64(i))
}

func loadRamp() ramp {
	return ramp{parseColor(theme.OK), parseColor(theme.Warn), parseColor(theme.Error)}
}

// tintRamp runs from a softened version of one colour up to the full colour.
func tintRamp(color string) ramp {
	full := parseColor(color)
	return ramp{mix(parseColor(theme.Surface), full, 0.85), full}
}

// levelsFor scales the newest readings to eighths of a row, right-aligned so the
// latest is always at the right edge. Columns without a reading are -1.
func levelsFor(values []float64, count int, rows int, scale float64) []int {
	levels := make([]int, count)
	for i := range levels {
		levels[i] = -1
	}
	if scale <= 0 {
		scale = 1
	}
	if len(values) > count {
		values = values[len(values)-count:]
	}
	offset := count - len(values)
	for i, value := range values {
		ratio := math.Min(math.Max(value/scale, 0), 1)
		// The lowest eighth is the baseline, so an idle series is a thin line.
		levels[offset+i] = 1 + int(math.Round(ratio*float64(rows*8-1)))
	}
	return levels
}

// areaChart renders values as a filled chart of width x height cells.
func areaChart(values []float64, width int, height int, scale float64, colors ramp) []string {
	if width < 1 || height < 1 {
		return nil
	}
	grid := newCanvas(width, height)
	idle := mix(parseColor(theme.Faint), parseColor(theme.Surface), 0.5)
	for x, level := range levelsFor(values, width, height, scale) {
		if level < 0 {
			grid.set(x, height-1, '▁', idle, 0)
			continue
		}
		if level == 1 {
			grid.set(x, height-1, '▁', colors.at(0), 0)
			continue
		}
		for row := 0; row*8 < level; row++ {
			grid.set(x, height-1-row, eighthBlocks[min(level-row*8, 8)], colors.at((float64(row)+0.5)/float64(height)), 0)
		}
	}
	return grid.lines()
}

// sparkline is a one-row chart for lists.
func sparkline(values []float64, width int, scale float64, colors ramp) string {
	if lines := areaChart(values, width, 1, scale, colors); len(lines) == 1 {
		return lines[0]
	}
	return ""
}

// gauge is a horizontal bar with eighth-cell precision.
func gauge(ratio float64, width int, color rgb) string {
	if width < 1 {
		return ""
	}
	ratio = math.Min(math.Max(ratio, 0), 1)
	eighths := int(math.Round(ratio * float64(width) * 8))
	if eighths == 0 && ratio > 0 {
		eighths = 1
	}
	partial := []rune(" ▏▎▍▌▋▊▉")
	track := mix(parseColor(theme.Faint), parseColor(theme.Surface), 0.4)
	grid := newCanvas(width, 1)
	for x := 0; x < width; x++ {
		switch filled := eighths - x*8; {
		case filled >= 8:
			grid.set(x, 0, '█', color, 0)
		case filled > 0:
			grid.set(x, 0, partial[filled], color, track)
		default:
			grid.set(x, 0, ' ', 0, track)
		}
	}
	return grid.lines()[0]
}

// chartBlock is a chart with a heading: what it shows, the current value, and
// the value its top edge stands for.
func chartBlock(title string, current string, scale string, body []string, width int) []string {
	heading := mutedStyle.Render(title) + "  " + strongStyle.Render(current)
	right := faintStyle.Render(scale)
	if gap := width - cellWidth(heading) - cellWidth(right); gap > 0 {
		heading += strings.Repeat(" ", gap) + right
	}
	return append([]string{truncate(heading, width)}, body...)
}

// sideBySide joins two blocks of lines into columns.
func sideBySide(left []string, right []string, leftWidth int, gap int) []string {
	lines := make([]string, max(len(left), len(right)))
	for i := range lines {
		l, r := "", ""
		if i < len(left) {
			l = left[i]
		}
		if i < len(right) {
			r = right[i]
		}
		lines[i] = padRight(l, leftWidth) + strings.Repeat(" ", gap) + r
	}
	return lines
}

// peak is the largest value, or 0 for none.
func peak(values []float64) float64 {
	top := 0.0
	for _, value := range values {
		top = math.Max(top, value)
	}
	return top
}
