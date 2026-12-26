package raster

import (
	"image"
	"image/color"
	"image/draw"
	"math"
	"strings"
)

// Screen is a full colour picture of a terminal, one cell at a time.
type Screen struct {
	*image.RGBA
	CellW, CellH  float64
	regular, bold *Face
}

// NewScreen makes a picture of columns by rows cells on a plain background.
func NewScreen(columns, rows int, cellW, cellH float64, background RGB) (*Screen, error) {
	regular, err := NewFace(false, cellW)
	if err != nil {
		return nil, err
	}
	bold, err := NewFace(true, cellW)
	if err != nil {
		return nil, err
	}
	s := &Screen{RGBA: image.NewRGBA(image.Rect(0, 0, int(float64(columns)*cellW), int(float64(rows)*cellH))), CellW: cellW, CellH: cellH, regular: regular, bold: bold}
	draw.Draw(s, s.Bounds(), image.NewUniform(color.RGBA{background.R, background.G, background.B, 255}), image.Point{}, draw.Src)
	return s, nil
}

func (s *Screen) fill(x0, y0, x1, y1 float64, c RGB) {
	area := image.Rect(int(math.Round(x0)), int(math.Round(y0)), int(math.Round(x1)), int(math.Round(y1)))
	draw.Draw(s, area, image.NewUniform(color.RGBA{c.R, c.G, c.B, 255}), image.Point{}, draw.Src)
}

// Cell draws one character. Blocks are drawn as shapes so they meet exactly.
func (s *Screen) Cell(column, row int, r rune, fg RGB, bg *RGB, bold bool) {
	x0, y0 := float64(column)*s.CellW, float64(row)*s.CellH
	x1, y1 := x0+s.CellW, y0+s.CellH
	if bg != nil {
		s.fill(x0, y0, x1, y1, *bg)
	}
	switch {
	case r == ' ' || r == 0:
		return
	case r >= '▁' && r <= '█':
		s.fill(x0, y1-s.CellH*float64(r-'▁'+1)/8, x1, y1, fg)
		return
	case r >= '▉' && r <= '▏':
		s.fill(x0, y0, x0+s.CellW*float64('▏'-r+1)/8, y1, fg)
		return
	}
	face := s.regular
	if bold {
		face = s.bold
	}
	g := face.glyph(r)
	baseline := int(math.Round(y0 + (s.CellH+face.capTop)/2))
	left := int(math.Round(x0))
	for gy := range g.height {
		for gx := range g.width {
			alpha := int(g.alpha[gy*g.width+gx])
			px, py := left+g.left+gx, baseline+g.top+gy
			if alpha == 0 || !(image.Point{X: px, Y: py}).In(s.Bounds()) {
				continue
			}
			at := s.Pix[s.PixOffset(px, py):]
			for i, value := range [3]uint8{fg.R, fg.G, fg.B} {
				at[i] = uint8((int(at[i])*(255-alpha) + int(value)*alpha) / 255)
			}
		}
	}
}

// Overlay draws a tile picture with its top left corner at a cell.
func (s *Screen) Overlay(c *Canvas, column, row int) {
	left, top := int(float64(column)*s.CellW), int(float64(row)*s.CellH)
	var palette [256]color.NRGBA
	for i, entry := range c.palette {
		palette[i], _ = entry.(color.NRGBA)
	}
	width := min(c.Width, s.Rect.Dx()-left)
	for y := 0; y < c.Height && top+y < s.Rect.Dy(); y++ {
		from := c.pix[y*c.Width:]
		to := s.Pix[(top+y)*s.Stride+left*4:]
		for x := range width {
			p := palette[from[x]]
			at := to[x*4 : x*4+4 : x*4+4]
			switch p.A {
			case 0:
			case 255:
				at[0], at[1], at[2] = p.R, p.G, p.B
			default:
				alpha := int(p.A)
				at[0] = uint8((int(at[0])*(255-alpha) + int(p.R)*alpha) / 255)
				at[1] = uint8((int(at[1])*(255-alpha) + int(p.G)*alpha) / 255)
				at[2] = uint8((int(at[2])*(255-alpha) + int(p.B)*alpha) / 255)
			}
		}
	}
}

// ClearRows paints rows of cells in one colour.
func (s *Screen) ClearRows(from, to int, c RGB) {
	s.fill(0, float64(from)*s.CellH, float64(s.Rect.Dx()), float64(to)*s.CellH, c)
}

// Supported reports whether every character of a string can be drawn.
func (s *Screen) Supported(text string) bool {
	return !strings.ContainsFunc(text, func(r rune) bool {
		return r > ' ' && len(s.regular.glyph(r).alpha) == 0
	})
}
