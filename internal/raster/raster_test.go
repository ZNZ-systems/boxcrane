package raster

import (
	"bytes"
	"image/png"
	"testing"
)

func TestTileHasSmoothCornersAndText(t *testing.T) {
	face, err := NewFace(true, 10)
	if err != nil {
		t.Fatal(err)
	}
	c := NewCanvas(80, 24, []RGB{{255, 176, 0}})
	c.Tile(2, 2, 76, 20, 5, 1)
	c.Text(face, 2, 2, 76, 20, "12%↓", 1)
	var out bytes.Buffer
	if err := c.WritePNG(&out); err != nil {
		t.Fatal(err)
	}
	picture, err := png.Decode(&out)
	if err != nil {
		t.Fatal(err)
	}
	alpha := func(x, y int) uint32 { _, _, _, a := picture.At(x, y).RGBA(); return a }
	if alpha(0, 0) != 0 || alpha(2, 2) > 0x4000 || alpha(6, 12) != 0xffff {
		t.Fatalf("outside %x, corner %x, inside %x", alpha(0, 0), alpha(2, 2), alpha(6, 12))
	}
	dark := 0
	for y := range 24 {
		for x := range 80 {
			if r, _, _, a := picture.At(x, y).RGBA(); a == 0xffff && r < 0x3000 {
				dark++
			}
		}
	}
	if dark < 60 {
		t.Fatalf("only %d dark pixels: the text is missing", dark)
	}
}

func TestDrawingOutsideIsSafe(t *testing.T) {
	face, _ := NewFace(true, 9)
	c := NewCanvas(20, 20, []RGB{{255, 255, 255}})
	c.Tile(-10, -10, 60, 60, 4, 1)
	c.Text(face, -10, 10, 60, 30, "outside", 1)
	c.Tile(0, 0, 5, 5, 1, 99)
}

func BenchmarkFrame(b *testing.B) {
	face, _ := NewFace(true, 16)
	for b.Loop() {
		c := NewCanvas(2560, 1440, []RGB{{160, 75, 255}, {63, 185, 80}})
		for y := range 40 {
			for x := range 25 {
				fill := 1 + (x+y)%2
				c.Tile(float64(x*100+4), float64(y*36+3), 92, 30, 7, fill)
				c.Text(face, float64(x*100+4), float64(y*36+3), 92, 30, "412M", fill)
			}
		}
		var out bytes.Buffer
		_ = c.WritePNG(&out)
		b.SetBytes(int64(out.Len()))
	}
}
