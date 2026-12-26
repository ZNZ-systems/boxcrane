// Package raster draws rounded tiles with text on them into a PNG, for terminals
// that can show images. A tile that is an image has real corners and real gaps,
// which character cells cannot do.
package raster

import (
	_ "embed"
	"image"
	"image/color"
	"image/png"
	"io"
	"math"
	"sync"

	"golang.org/x/image/font"
	"golang.org/x/image/font/opentype"
	"golang.org/x/image/font/sfnt"
	"golang.org/x/image/math/fixed"
)

// JetBrains Mono, under the SIL Open Font License in fonts/OFL.txt.
var (
	//go:embed fonts/JetBrainsMono-Bold.ttf
	boldFont []byte
	//go:embed fonts/JetBrainsMono-Regular.ttf
	regularFont []byte

	parseBold    = sync.OnceValue(func() *sfnt.Font { f, _ := opentype.Parse(boldFont); return f })
	parseRegular = sync.OnceValue(func() *sfnt.Font { f, _ := opentype.Parse(regularFont); return f })
)

// RGB is an opaque colour.
type RGB struct{ R, G, B uint8 }

// Pixels are palette indexes, 16 per fill colour: 0-7 is the fill fading in from
// transparent, for smooth edges on any background, and 8-15 is the fill turning
// into its text colour. An indexed image encodes several times faster than a
// full colour one, which is what makes animation cheap.
const (
	shades   = 16
	MaxFills = 16
)

type glyph struct {
	left, top     int // offset of the mask from the pen position
	width, height int
	alpha         []uint8
}

// Face is a font at one size. It remembers the glyphs it has drawn.
type Face struct {
	face    font.Face
	glyphs  map[rune]glyph
	Advance float64
	capTop  float64
}

// NewFace returns the font sized so one character is advance pixels wide.
func NewFace(bold bool, advance float64) (*Face, error) {
	source := parseRegular()
	if bold {
		source = parseBold()
	}
	// The advance is a fixed share of the size in a monospaced font.
	const share = 0.6
	face, err := opentype.NewFace(source, &opentype.FaceOptions{Size: advance / share, DPI: 72, Hinting: font.HintingNone})
	if err != nil {
		return nil, err
	}
	return &Face{face: face, glyphs: map[rune]glyph{}, Advance: advance, capTop: float64(face.Metrics().CapHeight) / 64}, nil
}

func (f *Face) glyph(r rune) glyph {
	if g, ok := f.glyphs[r]; ok {
		return g
	}
	var g glyph
	bounds, mask, at, _, ok := f.face.Glyph(fixed.Point26_6{}, r)
	if ok {
		g = glyph{left: bounds.Min.X, top: bounds.Min.Y, width: bounds.Dx(), height: bounds.Dy()}
		g.alpha = make([]uint8, g.width*g.height)
		for y := range g.height {
			for x := range g.width {
				_, _, _, a := mask.At(at.X+x, at.Y+y).RGBA()
				g.alpha[y*g.width+x] = uint8(a >> 8)
			}
		}
	}
	f.glyphs[r] = g
	return g
}

// Canvas is an indexed image being drawn. Fill 0 is reserved for "nothing".
type Canvas struct {
	Width, Height int
	pix           []uint8
	palette       color.Palette
}

func NewCanvas(width, height int, fills []RGB) *Canvas {
	c := &Canvas{Width: max(width, 1), Height: max(height, 1)}
	c.pix = make([]uint8, c.Width*c.Height)
	c.palette = make(color.Palette, 0, shades*MaxFills)
	for i := range min(len(fills)+1, MaxFills) {
		if i == 0 {
			for range shades {
				c.palette = append(c.palette, color.NRGBA{})
			}
			continue
		}
		fill := fills[i-1]
		ink := inkFor(fill)
		for s := range shades {
			if s < 8 {
				c.palette = append(c.palette, color.NRGBA{fill.R, fill.G, fill.B, uint8(s * 255 / 7)})
				continue
			}
			t := float64(s-7) / 8
			blend := func(a, b uint8) uint8 { return uint8(float64(a) + (float64(b)-float64(a))*t + 0.5) }
			c.palette = append(c.palette, color.NRGBA{blend(fill.R, ink.R), blend(fill.G, ink.G), blend(fill.B, ink.B), 255})
		}
	}
	return c
}

// inkFor picks black or white text, whichever reads better.
func inkFor(c RGB) RGB {
	if 0.299*float64(c.R)+0.587*float64(c.G)+0.114*float64(c.B) > 0.45*255 {
		return RGB{}
	}
	return RGB{255, 255, 255}
}

// Tile draws a rounded rectangle.
func (c *Canvas) Tile(x, y, w, h, radius float64, fill int) {
	if fill <= 0 || fill >= MaxFills || w <= 0 || h <= 0 {
		return
	}
	base := uint8(fill * shades)
	radius = math.Min(radius, math.Min(w, h)/2)
	x0, y0 := max(int(math.Floor(x)), 0), max(int(math.Floor(y)), 0)
	x1, y1 := min(int(math.Ceil(x+w)), c.Width), min(int(math.Ceil(y+h)), c.Height)
	cx, cy := x+w/2, y+h/2
	for py := y0; py < y1; py++ {
		row := c.pix[py*c.Width : (py+1)*c.Width]
		dy := math.Abs(float64(py)+0.5-cy) - (h/2 - radius)
		// Away from the edges everything is solid, which is most of the tile.
		solidFrom, solidTo := x1, x1
		if dy-radius <= -0.5 {
			solidFrom = clampInt(int(math.Ceil(x+radius+1)), x0, x1)
			solidTo = clampInt(int(math.Floor(x+w-radius-1)), solidFrom, x1)
			for px := solidFrom; px < solidTo; px++ {
				row[px] = base + 7
			}
		}
		for px := x0; px < x1; px++ {
			if px == solidFrom && solidTo > solidFrom {
				px = solidTo - 1
				continue
			}
			dx := math.Abs(float64(px)+0.5-cx) - (w/2 - radius)
			// Distance to the edge: negative inside, positive outside.
			d := math.Max(dx, dy) - radius
			if dx > 0 && dy > 0 {
				d = math.Hypot(dx, dy) - radius
			}
			switch coverage := 0.5 - d; {
			case coverage >= 1:
				row[px] = base + 7
			case coverage > 0:
				if shade := base + uint8(coverage*7+0.5); shade > row[px] || row[px] < shades {
					row[px] = shade
				}
			}
		}
	}
}

func clampInt(v, low, high int) int { return max(low, min(v, high)) }

// Text writes on a tile, centred between x and x+w and between y and y+h.
func (c *Canvas) Text(face *Face, x, y, w, h float64, text string, fill int) {
	count := 0
	for range text {
		count++
	}
	pen := math.Round(x + (w-float64(count)*face.Advance)/2)
	baseline := int(math.Round(y + (h+face.capTop)/2))
	base := uint8(fill * shades)
	for _, r := range text {
		g := face.glyph(r)
		for gy := range g.height {
			py := baseline + g.top + gy
			if py < 0 || py >= c.Height {
				continue
			}
			for gx := range g.width {
				px := int(pen) + g.left + gx
				alpha := g.alpha[gy*g.width+gx]
				if alpha < 16 || px < 0 || px >= c.Width {
					continue
				}
				c.pix[py*c.Width+px] = base + 8 + alpha>>5
			}
		}
		pen += face.Advance
	}
}

// Image returns the picture drawn so far. It shares memory with the canvas.
func (c *Canvas) Image() *image.Paletted {
	return &image.Paletted{Pix: c.pix, Stride: c.Width, Rect: image.Rect(0, 0, c.Width, c.Height), Palette: c.palette}
}

// WritePNG encodes the picture, quickly rather than small.
func (c *Canvas) WritePNG(w io.Writer) error {
	encoder := png.Encoder{CompressionLevel: png.BestSpeed}
	return encoder.Encode(w, c.Image())
}
