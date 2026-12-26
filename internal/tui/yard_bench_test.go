package tui

import (
	"testing"
	"time"

	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/lazycontainer/internal/demo"
)

func benchYard(images bool) *Studio {
	s := NewStudio(demo.New(), Options{Graphics: Graphics{Images: images, CellSize: func() (int, int) { return 16, 34 }}}, 150, 42, time.Now())
	s.Press("y")
	for range 30 {
		s.Advance(100 * time.Millisecond)
	}
	return s
}

func BenchmarkYardImageFrame(b *testing.B) {
	s := benchYard(true)
	for b.Loop() {
		s.model.advanceYard(s.now.Add(80 * time.Millisecond))
		_ = s.model.View()
	}
}

func BenchmarkYardCellFrame(b *testing.B) {
	s := benchYard(false)
	for b.Loop() {
		s.model.advanceYard(s.now.Add(80 * time.Millisecond))
		_ = s.model.View()
	}
}

func BenchmarkTruncateImageLine(b *testing.B) {
	s := benchYard(true)
	g, _ := s.model.yardGrid()
	line := s.model.yardImage(g)
	b.SetBytes(int64(len(line)))
	for b.Loop() {
		_ = ansi.Truncate(line, 150, "")
	}
}

func BenchmarkMainScreen(b *testing.B) {
	s := benchYard(false)
	s.Press("esc")
	for b.Loop() {
		_ = s.model.View()
	}
}
