package tui

import (
	"context"
	"image/png"
	"io"
	"math"
	"strconv"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"github.com/muesli/termenv"

	"github.com/pzep1/boxcrane/internal/raster"
)

// Studio runs the interface without a terminal and takes pictures of it. The
// clock is under its control, so an animation can be drawn frame by frame.
type Studio struct {
	model    Model
	now      time.Time
	measured time.Time
	listed   time.Time
}

// NewStudio starts the interface at a size, in cells.
func NewStudio(client Client, opts Options, width int, height int, now time.Time) *Studio {
	lipgloss.SetColorProfile(termenv.TrueColor)
	s := &Studio{model: NewWithOptions(client, opts), now: now}
	s.send(tea.WindowSizeMsg{Width: width, Height: height})
	s.Advance(0)
	return s
}

func (s *Studio) send(msg tea.Msg) {
	next, _ := s.model.Update(msg)
	s.model = next.(Model)
}

// Advance moves time forward, refreshing lists and figures as the app would.
func (s *Studio) Advance(step time.Duration) {
	s.now = s.now.Add(step)
	if s.listed.IsZero() || s.now.Sub(s.listed) >= defaultRefreshInterval {
		s.listed = s.now
		msg := s.model.refreshCmd()().(snapshotMsg)
		msg.updated = s.now
		s.send(msg)
	}
	if s.measured.IsZero() || s.now.Sub(s.measured) >= statsInterval {
		s.measured = s.now
		stats, err := s.model.client.Stats(context.Background())
		s.send(statsMsg{stats: stats, err: err, at: s.now})
	}
	if s.model.yard != nil {
		if s.model.yard.frame == 0 {
			s.model.yard.last = s.now.Add(-step)
		}
		s.model.advanceYard(s.now)
	}
}

// Press sends keys, by the names in keyByName or as text.
func (s *Studio) Press(keys ...string) {
	for _, key := range keys {
		s.send(keyByName(key))
	}
}

var keyNames = map[string]tea.KeyType{
	"enter": tea.KeyEnter, "esc": tea.KeyEsc, "tab": tea.KeyTab, "shift+tab": tea.KeyShiftTab, "backspace": tea.KeyBackspace, "delete": tea.KeyDelete,
	"left": tea.KeyLeft, "right": tea.KeyRight, "up": tea.KeyUp, "down": tea.KeyDown,
	"home": tea.KeyHome, "end": tea.KeyEnd, "pgup": tea.KeyPgUp, "pgdown": tea.KeyPgDown,
}

// keyByName turns "enter", "ctrl+p" or plain text into a key press.
func keyByName(name string) tea.KeyMsg {
	if kind, ok := keyNames[name]; ok {
		return tea.KeyMsg{Type: kind}
	}
	if letter, ok := strings.CutPrefix(name, "ctrl+"); ok && len(letter) == 1 && letter[0] >= 'a' && letter[0] <= 'z' {
		return tea.KeyMsg{Type: tea.KeyCtrlA + tea.KeyType(letter[0]-'a')}
	}
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(name)}
	if name == " " {
		msg.Type = tea.KeySpace
	}
	return msg
}

// AddLogs puts lines in the log view, which has no process behind it here.
func (s *Studio) AddLogs(lines ...string) {
	s.model.logLines = append(s.model.logLines, lines...)
	s.model.panelOffset = s.model.maxPanelOffset()
}

// Picture draws the current frame with cells of the given size in pixels.
func (s *Studio) Picture(cellW, cellH float64) (*raster.Screen, error) {
	var p painter
	return p.paint(s.model, cellW, cellH)
}

// painter draws frames, and remembers the last one so that it only has to draw
// the lines that changed.
type painter struct {
	screen *raster.Screen
	lines  []string
	theme  string
	yard   bool
}

func (p *painter) paint(m Model, cellW, cellH float64) (*raster.Screen, error) {
	background := RGBOf(theme.Ink)
	if theme.Light {
		background = raster.RGB{R: 255, G: 255, B: 255}
	}
	lines := strings.Split(m.View(), "\n")
	inYard := m.yard != nil && m.palette == nil && !m.showHelp && len(m.yard.bays) > 0
	fresh := p.screen == nil || p.screen.CellW != cellW || p.screen.CellH != cellH || len(p.lines) != len(lines) ||
		p.screen.Bounds().Dx() != int(float64(m.width)*cellW) || p.theme != theme.Name || p.yard != inYard
	if fresh {
		screen, err := raster.NewScreen(m.width, m.height, cellW, cellH, background)
		if err != nil {
			return nil, err
		}
		p.screen, p.theme, p.yard = screen, theme.Name, inYard
		p.lines = make([]string, len(lines))
	}
	top, bottom := 0, 0 // the rows the Yard's picture covers
	grid, ok := m.yardGrid()
	if inYard && ok {
		top, bottom = grid.y, grid.y+grid.height
	}
	for y, line := range lines {
		if y >= top && y < bottom || !fresh && line == p.lines[y] {
			continue
		}
		p.lines[y] = line
		p.screen.ClearRows(y, y+1, background)
		drawLine(p.screen, y, line)
	}
	if bottom > top {
		p.screen.ClearRows(top, bottom, background)
		if picture := m.yard.drawPixels(grid, cellW, cellH); picture != nil {
			p.screen.Overlay(picture, grid.x, grid.y)
		}
	}
	return p.screen, nil
}

// WritePNG saves the current frame.
func (s *Studio) WritePNG(w io.Writer, cellW, cellH float64) error {
	picture, err := s.Picture(cellW, cellH)
	if err != nil {
		return err
	}
	return png.Encode(w, picture)
}

// RGBOf converts a theme colour.
func RGBOf(value string) raster.RGB {
	c := parseColor(value)
	return raster.RGB{R: uint8(c >> 16), G: uint8(c >> 8), B: uint8(c)}
}

// drawLine interprets the styles the interface itself produces: bold, reverse
// and 24-bit colours.
func drawLine(screen *raster.Screen, row int, line string) {
	text := RGBOf(theme.Text)
	fg, bold, reverse := text, false, false
	var bg *raster.RGB
	column := 0
	state := byte(0)
	parser := ansi.NewParser()
	for len(line) > 0 {
		seq, width, n, next := ansi.DecodeSequence(line, state, parser)
		if n <= 0 {
			return
		}
		state, line = next, line[n:]
		if width > 0 {
			r := []rune(seq)[0]
			front, back := fg, bg
			if reverse {
				ink := RGBOf(theme.Ink)
				front, back = ink, &fg
			}
			screen.Cell(column, row, r, front, back, bold)
			column += width
			continue
		}
		if !strings.HasPrefix(seq, "\x1b[") || !strings.HasSuffix(seq, "m") {
			continue
		}
		params := strings.Split(seq[2:len(seq)-1], ";")
		for i := 0; i < len(params); i++ {
			code, _ := strconv.Atoi(params[i])
			number := func(at int) uint8 {
				if at >= len(params) {
					return 0
				}
				value, _ := strconv.Atoi(params[at])
				return uint8(clamp(value, 0, math.MaxUint8))
			}
			switch code {
			case 0:
				fg, bg, bold, reverse = text, nil, false, false
			case 1:
				bold = true
			case 7:
				reverse = true
			case 38, 48:
				if number(i+1) == 2 {
					c := raster.RGB{R: number(i + 2), G: number(i + 3), B: number(i + 4)}
					if code == 38 {
						fg = c
					} else {
						bg = &c
					}
					i += 4
				}
			}
		}
	}
}
