package tui

import (
	"strconv"
	"strings"

	"github.com/charmbracelet/lipgloss"
	"github.com/muesli/termenv"
)

// rgb is a packed 24-bit colour. The zero value means "terminal default".
type rgb uint32

const colorSet rgb = 1 << 24 // distinguishes black from unset

func newRGB(r, g, b uint8) rgb {
	return colorSet | rgb(r)<<16 | rgb(g)<<8 | rgb(b)
}

// ansi16 approximates the terminal's own colours for blending. Only the
// "terminal" theme uses them.
var ansi16 = [16]rgb{
	newRGB(40, 44, 52), newRGB(205, 82, 82), newRGB(70, 170, 100), newRGB(200, 160, 60),
	newRGB(70, 120, 210), newRGB(170, 90, 190), newRGB(60, 160, 180), newRGB(200, 205, 215),
	newRGB(110, 118, 130), newRGB(240, 100, 100), newRGB(90, 210, 130), newRGB(240, 200, 90),
	newRGB(100, 160, 255), newRGB(210, 130, 240), newRGB(90, 210, 230), newRGB(240, 244, 250),
}

// parseColor reads "#rrggbb" or a 0-255 terminal colour number.
func parseColor(value string) rgb {
	if strings.HasPrefix(value, "#") && len(value) == 7 {
		n, err := strconv.ParseUint(value[1:], 16, 32)
		if err == nil {
			return colorSet | rgb(n)
		}
	}
	n, err := strconv.Atoi(value)
	switch {
	case err != nil || n < 0 || n > 255:
		return ansi16[7]
	case n < 16:
		return ansi16[n]
	case n >= 232:
		gray := uint8(8 + (n-232)*10)
		return newRGB(gray, gray, gray)
	}
	// 16-231 is a 6x6x6 colour cube.
	level := func(v int) uint8 {
		if v == 0 {
			return 0
		}
		return uint8(55 + v*40)
	}
	n -= 16
	return newRGB(level(n/36), level(n/6%6), level(n%6))
}

// mix blends from a to b; t=0 is a, t=1 is b.
func mix(a, b rgb, t float64) rgb {
	if t <= 0 {
		return a
	}
	if t >= 1 {
		return b
	}
	channel := func(shift uint) uint8 {
		from, to := float64(a>>shift&0xff), float64(b>>shift&0xff)
		return uint8(from + (to-from)*t + 0.5)
	}
	return newRGB(channel(16), channel(8), channel(0))
}

// luminance is the perceived brightness from 0 to 1.
func (c rgb) luminance() float64 {
	return (0.299*float64(c>>16&0xff) + 0.587*float64(c>>8&0xff) + 0.114*float64(c&0xff)) / 255
}

// Turning a colour into an escape sequence means converting it to what the
// terminal supports. Animated views ask for the same few hundred colours many
// times a second, so the results are kept.
type colorKey struct {
	color rgb
	bg    bool
}

var colorCache = map[colorKey]string{}

func clearColorCache() { colorCache = map[colorKey]string{} }

func (c rgb) sequence(bg bool) string {
	key := colorKey{c, bg}
	if seq, ok := colorCache[key]; ok {
		return seq
	}
	seq := ""
	if profile := lipgloss.ColorProfile(); profile != termenv.Ascii {
		hex := "#" + strconv.FormatUint(uint64(c&0xffffff)|1<<24, 16)[1:]
		seq = profile.Color(hex).Sequence(bg)
	}
	if len(colorCache) > 8192 {
		clearColorCache()
	}
	colorCache[key] = seq
	return seq
}

type cell struct {
	r    rune
	fg   rgb
	bg   rgb
	bold bool
}

// canvas is a grid of coloured cells for views that draw freely instead of
// laying out text.
type canvas struct {
	width  int
	height int
	cells  []cell
}

func newCanvas(width, height int) *canvas {
	c := &canvas{width: max(width, 0), height: max(height, 0)}
	c.cells = make([]cell, c.width*c.height)
	return c
}

func (c *canvas) at(x, y int) *cell {
	if x < 0 || y < 0 || x >= c.width || y >= c.height {
		return nil
	}
	return &c.cells[y*c.width+x]
}

// set draws one cell. An unset background keeps what is already there.
func (c *canvas) set(x, y int, r rune, fg, bg rgb) {
	if at := c.at(x, y); at != nil {
		at.r, at.fg = r, fg
		if bg != 0 {
			at.bg = bg
		}
		at.bold = false
	}
}

func (c *canvas) text(x, y int, value string, fg, bg rgb, bold bool) {
	for _, r := range value {
		c.set(x, y, r, fg, bg)
		if at := c.at(x, y); at != nil {
			at.bold = bold
		}
		x++
	}
}

// lines renders the grid, emitting an escape sequence only where the style
// changes from one cell to the next.
func (c *canvas) lines() []string {
	out := make([]string, c.height)
	var b strings.Builder
	for y := range out {
		b.Reset()
		var last cell
		styled := false
		for x := 0; x < c.width; x++ {
			at := c.cells[y*c.width+x]
			if at.r == 0 {
				at.r = ' '
			}
			if at.fg != last.fg || at.bg != last.bg || at.bold != last.bold {
				if styled {
					b.WriteString("\x1b[0m")
					styled = false
				}
				if params := cellStyle(at); params != "" {
					b.WriteString("\x1b[" + params + "m")
					styled = true
				}
				last = at
			}
			b.WriteRune(at.r)
		}
		if styled {
			b.WriteString("\x1b[0m")
		}
		out[y] = b.String()
	}
	return out
}

func cellStyle(at cell) string {
	if lipgloss.ColorProfile() == termenv.Ascii { // NO_COLOR, or output is not a terminal
		return ""
	}
	params := make([]string, 0, 3)
	if at.bold {
		params = append(params, "1")
	}
	if at.fg != 0 {
		if seq := at.fg.sequence(false); seq != "" {
			params = append(params, seq)
		}
	}
	if at.bg != 0 {
		if seq := at.bg.sequence(true); seq != "" {
			params = append(params, seq)
		}
	}
	return strings.Join(params, ";")
}
