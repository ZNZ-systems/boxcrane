package tui

import (
	"bytes"
	"encoding/base64"
	"fmt"
	"math"
	"strings"

	"github.com/pzep1/lazycontainer/internal/appmeta"
	"github.com/pzep1/lazycontainer/internal/raster"
)

// Graphics says whether the terminal can show images, and how many pixels one
// character cell has.
type Graphics struct {
	Images   bool
	CellSize func() (width int, height int)
}

func (m Model) renderYard() string {
	l, ok := m.layout()
	g, fits := m.yardGrid()
	if !ok || !fits {
		return fmt.Sprintf("%s: the yard needs a taller window. esc goes back", appmeta.Name)
	}
	rows := make([]string, m.height)
	margin := strings.Repeat(" ", l.padX)
	rows[l.headerY] = margin + m.renderHeader(m.width-2*l.padX)

	if len(m.yard.bays) == 0 {
		rows[g.y+g.height/2] = margin + mutedStyle.Render("The yard is empty. Containers show up here as soon as they run.")
	} else {
		if image := m.yardImage(g); image != "" {
			// The picture hangs off this one position. The rows under it stay blank.
			rows[g.y] = margin + image
		} else {
			for i, line := range m.yard.drawCells(g).lines() {
				rows[g.y+i] = margin + line
			}
		}
		names, figures := m.yardCaptions(g)
		rows[g.y+g.height+1] = margin + names
		rows[g.y+g.height+2] = margin + figures
	}

	left := faintStyle.Render("1 chip = " + strings.Replace(compactBytes(m.yard.unit), ".0", "", 1) + " of memory   white = CPU at work")
	if m.yard.paused {
		left = stoppedStyle.Render("paused")
	}
	keys := keyHints([][2]string{{"←/→", "choose"}, {"enter", "open"}, {"space", "pause"}, {"esc", "back"}})
	rows[l.footerY] = margin + footerColumns(left, keys, m.width-2*l.padX)
	return strings.Join(rows, "\n")
}

// yardCaptions is the name and the figures under each stack.
func (m Model) yardCaptions(g yardGrid) (string, string) {
	names, figures := strings.Repeat(" ", g.left), strings.Repeat(" ", g.left)
	for i, name := range g.names {
		if i > 0 {
			names += strings.Repeat(" ", yardGap)
			figures += strings.Repeat(" ", yardGap)
		}
		bay := m.yard.bay(name)
		style := textStyle
		if name == m.yard.cursor {
			style = strongStyle
		}
		names += padRight(style.Render(truncate(name, g.bayWidth)), g.bayWidth)
		figure := fmt.Sprintf("%.0f%%  %s", bay.cpu, compactBytes(bay.memory))
		figures += padRight(mutedStyle.Render(truncate(figure, g.bayWidth)), g.bayWidth)
	}
	return names, figures
}

func yardFill(fill int) rgb {
	base := parseColor(theme.Faint)
	switch {
	case fill == yardDim:
		return mix(parseColor(theme.Ink), base, 0.42)
	case fill == yardWhite:
		if theme.Light {
			return newRGB(20, 22, 26)
		}
		return newRGB(255, 255, 255)
	case fill == yardSteel:
		return base
	default:
		return parseColor(theme.Series[(fill-yardSeries)%len(theme.Series)])
	}
}

// drawCells draws the scene with characters. A chip is a run of filled cells
// with an empty one after it.
func (y *yard) drawCells(g yardGrid) *canvas {
	grid := newCanvas(g.width, g.height)
	for _, chip := range y.scene(g) {
		fill := yardFill(chip.fill)
		row := int(math.Round(chip.y))
		left, right := int(math.Round(chip.x)), int(math.Round(chip.x+chip.width))
		if chip.height < 0.5 { // the rail
			for x := left; x < right; x++ {
				grid.set(x, row, '─', fill, 0)
			}
			continue
		}
		if chip.width < 1 { // a rope
			grid.set(left, int(math.Round(chip.y+chip.height/2)), '│', fill, 0)
			continue
		}
		right--
		if row%2 == 1 && !theme.Light {
			// Rows of cells touch. A slight change of shade keeps them apart.
			fill = mix(fill, newRGB(0, 0, 0), 0.14)
		}
		for x := left; x < right; x++ {
			grid.set(x, row, ' ', 0, fill)
		}
		if room := right - left; chip.label != "" && cellWidth(chip.label) <= room {
			grid.text(left+(room-cellWidth(chip.label))/2, row, chip.label, inkFor(fill), fill, true)
		}
	}
	return grid
}

// yardImageID and the one after it take turns.
const yardImageID = 7100

// yardImage draws the scene as a picture and returns the escape sequence that
// places it, or "" when the terminal cannot show images.
func (m Model) yardImage(g yardGrid) string {
	if !m.graphics.Images || m.graphics.CellSize == nil {
		return ""
	}
	cellWidth, cellHeight := m.graphics.CellSize()
	if cellWidth < 5 || cellHeight < 10 {
		return ""
	}
	picture := m.yard.drawPixels(g, float64(cellWidth), float64(cellHeight))
	if picture == nil {
		return ""
	}
	var encoded bytes.Buffer
	if picture.WritePNG(&encoded) != nil {
		return ""
	}
	id := yardImageID + m.yard.frame%2
	previous := yardImageID + (m.yard.frame+1)%2
	return kittyImage(id, g.width, g.height, encoded.Bytes()) + kittyDelete(previous)
}

// drawPixels draws the scene with rounded tiles.
func (y *yard) drawPixels(g yardGrid, cellW, cellH float64) *raster.Canvas {
	fills := make([]raster.RGB, 0, raster.MaxFills)
	for i := 1; i < raster.MaxFills && i < yardSeries+len(theme.Series); i++ {
		c := yardFill(i)
		fills = append(fills, raster.RGB{R: uint8(c >> 16), G: uint8(c >> 8), B: uint8(c)})
	}
	face, err := yardFace(cellW)
	if err != nil {
		return nil
	}
	picture := raster.NewCanvas(int(float64(g.width)*cellW), int(float64(g.height)*cellH), fills)
	gapX, gapY := cellW*0.9, cellH*0.2
	for _, chip := range y.scene(g) {
		x, top, w, h := chip.x*cellW, chip.y*cellH, chip.width*cellW, chip.height*cellH
		if chip.height >= 0.6 && chip.width >= 1 {
			x, w = x+gapX/2, w-gapX
			top, h = top+gapY/2, h-gapY
		}
		picture.Tile(x, top, w, h, cellH*0.17, chip.fill)
		if chip.label != "" {
			picture.Text(face, x, top, w, h, chip.label, chip.fill)
		}
	}
	return picture
}

var yardFaces = map[float64]*raster.Face{}

func yardFace(cellW float64) (*raster.Face, error) {
	advance := math.Round(cellW*0.92*4) / 4
	if face := yardFaces[advance]; face != nil {
		return face, nil
	}
	face, err := raster.NewFace(true, advance)
	if err == nil {
		yardFaces[advance] = face
	}
	return face, err
}

// kittyImage transmits a PNG and shows it at the cursor, scaled to a number of
// cells, without moving the cursor. Terminals take the data in pieces of 4096.
func kittyImage(id int, columns int, rows int, data []byte) string {
	encoded := base64.StdEncoding.EncodeToString(data)
	var out strings.Builder
	out.Grow(len(encoded) + len(encoded)/4096*16 + 64)
	first := true
	for len(encoded) > 0 {
		piece := encoded[:min(4096, len(encoded))]
		encoded = encoded[len(piece):]
		more := 0
		if len(encoded) > 0 {
			more = 1
		}
		if first {
			fmt.Fprintf(&out, "\x1b_Ga=T,f=100,q=2,C=1,i=%d,p=1,c=%d,r=%d,m=%d;%s\x1b\\", id, columns, rows, more, piece)
			first = false
		} else {
			fmt.Fprintf(&out, "\x1b_Gm=%d;%s\x1b\\", more, piece)
		}
	}
	return out.String()
}

func kittyDelete(id int) string {
	return fmt.Sprintf("\x1b_Ga=d,d=I,q=2,i=%d\x1b\\", id)
}

// ClearImages is the sequence that removes every picture the interface drew.
func ClearImages() string { return kittyDelete(yardImageID) + kittyDelete(yardImageID+1) }
