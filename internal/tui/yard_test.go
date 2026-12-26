package tui

import (
	"bytes"
	"context"
	"image/png"
	"math"
	"strings"
	"testing"
	"time"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/lazycontainer/internal/demo"
)

// demoStudio runs the interface on the demo fleet with a clock the test owns.
func demoStudio(t *testing.T, width, height int) (*Studio, *demo.Client) {
	t.Helper()
	profile := lipgloss.ColorProfile()
	t.Cleanup(func() { lipgloss.SetColorProfile(profile) })
	client := demo.New()
	now := time.Now()
	s := NewStudio(client, Options{LoadProject: demo.Project, LoadActivity: demo.Activity}, width, height, now)
	client.Now = func() time.Time { return s.now }
	return s, client
}

func (s *Studio) run(seconds int) {
	for range seconds * 5 {
		s.Advance(200 * time.Millisecond)
	}
}

func TestYardChipsAreMemory(t *testing.T) {
	s, _ := demoStudio(t, 150, 42)
	s.Press("y")
	s.run(8)
	y := s.model.yard
	if len(y.bays) != 7 {
		t.Fatalf("%d stacks, want one for each running container", len(y.bays))
	}
	for _, bay := range y.bays {
		if want := bay.memory / y.unit; math.Abs(float64(len(bay.births))-want) > 1 {
			t.Errorf("%s has %d chips for %.1f units of memory", bay.name, len(bay.births), want)
		}
	}
}

func TestYardChipsNeverOverlap(t *testing.T) {
	for _, size := range [][2]int{{70, 24}, {110, 30}, {150, 42}, {260, 70}} {
		s, _ := demoStudio(t, size[0], size[1])
		s.Press("y")
		s.run(10)
		g, ok := s.model.yardGrid()
		if !ok {
			t.Fatalf("no yard at %v", size)
		}
		taken := map[[2]int]string{}
		for _, chip := range s.model.yard.scene(g) {
			if chip.y < yardRailRows || chip.width < 1 {
				continue // the crane
			}
			if chip.x < -0.01 || chip.x+chip.width > float64(g.width)+0.01 || chip.y+1 > float64(g.height)+0.01 {
				t.Fatalf("at %v a chip is outside the drawing: %+v in %dx%d", size, chip, g.width, g.height)
			}
			if chip.y != math.Trunc(chip.y) || chip.x != math.Trunc(chip.x) {
				continue // traffic, which moves in fractions of a cell
			}
			for x := range int(chip.width) {
				at := [2]int{int(chip.x) + x, int(chip.y)}
				if other, used := taken[at]; used {
					t.Fatalf("at %v chips %q and %q overlap", size, other, chip.label)
				}
				taken[at] = chip.label
			}
		}
	}
}

func TestYardFollowsTheFleet(t *testing.T) {
	s, client := demoStudio(t, 150, 42)
	s.Press("y")
	s.run(4)
	if err := client.Stop(context.Background(), "postgres"); err != nil {
		t.Fatal(err)
	}
	if err := client.Start(context.Background(), "migrate"); err != nil {
		t.Fatal(err)
	}
	s.run(4)
	if s.model.yard.bay("postgres") != nil || s.model.yard.bay("migrate") == nil {
		t.Fatal("the stacks do not match what is running")
	}
}

func TestYardKeys(t *testing.T) {
	s, _ := demoStudio(t, 150, 42)
	s.Press("y")
	s.run(2)
	s.Press("right", "right", "enter")
	if selected, _ := s.model.selectedContainer(); s.model.yard != nil || selected.Name() != "postgres" {
		t.Fatalf("enter should open the chosen container, got %q", selected.Name())
	}
	s.Press("y", " ")
	before := s.model.yard.clock
	s.run(1)
	if s.model.yard.clock != before {
		t.Fatal("space did not pause")
	}
	s.Press("esc")
	if s.model.yard != nil {
		t.Fatal("esc did not go back")
	}
}

func TestYardFrameFitsTheTerminal(t *testing.T) {
	for _, size := range [][2]int{{60, 12}, {60, 20}, {80, 24}, {150, 42}, {300, 90}} {
		s, _ := demoStudio(t, size[0], size[1])
		s.Press("y")
		s.run(3)
		lines := strings.Split(s.model.View(), "\n")
		if len(lines) > size[1] {
			t.Fatalf("%v: %d lines", size, len(lines))
		}
		for _, line := range lines {
			if w := ansi.StringWidth(line); w > size[0] {
				t.Fatalf("%v: a line is %d wide", size, w)
			}
		}
	}
}

func TestYardSendsImagesWhenTheTerminalCan(t *testing.T) {
	s, _ := demoStudio(t, 120, 36)
	s.model.graphics = Graphics{Images: true, CellSize: func() (int, int) { return 10, 20 }}
	s.Press("y")
	s.run(2)
	view := s.model.View()
	if !strings.Contains(view, "\x1b_Ga=T,f=100") {
		t.Fatal("no image was sent")
	}
	// The interface library cuts every line to the terminal's width. The picture
	// has no width, so it has to come through whole.
	for _, line := range strings.Split(view, "\n") {
		if ansi.Truncate(line, 120, "") != line {
			t.Fatal("cutting a line to width damages the image")
		}
	}
	s.Press("esc")
	if !strings.Contains(s.model.View(), "a=d,d=I") {
		t.Fatal("the image would stay on screen after leaving the Yard")
	}
}

func TestEmptyYard(t *testing.T) {
	s, client := demoStudio(t, 120, 36)
	_ = client.DeleteAllContainers(context.Background(), true)
	s.run(3)
	s.Press("y", "right", "enter")
	s.Press("y")
	s.run(1)
	if !strings.Contains(s.model.View(), "The yard is empty") {
		t.Fatal("an empty yard should say so")
	}
}

func TestStudioTakesPictures(t *testing.T) {
	s, _ := demoStudio(t, 100, 30)
	for _, keys := range [][]string{nil, {"y"}, {"esc", "?"}} {
		s.Press(keys...)
		s.run(2)
		var out bytes.Buffer
		if err := s.WritePNG(&out, 10, 20); err != nil {
			t.Fatal(err)
		}
		picture, err := png.Decode(&out)
		if err != nil || picture.Bounds().Dx() != 1000 || picture.Bounds().Dy() != 600 {
			t.Fatalf("after %v: %v %v", keys, picture.Bounds(), err)
		}
	}
}

func TestReopeningTheYardDoesNotSpeedItUp(t *testing.T) {
	s, _ := demoStudio(t, 150, 42)
	s.Press("y")
	old := s.model.yard
	s.Press("esc", "y")
	if _, cmd := s.model.handleYardTick(yardTickMsg{old, time.Now()}); cmd != nil {
		t.Fatal("a tick from the earlier Yard keeps going")
	}
	if _, cmd := s.model.handleYardTick(yardTickMsg{s.model.yard, time.Now()}); cmd == nil {
		t.Fatal("the current Yard stopped")
	}
}
