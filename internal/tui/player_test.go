package tui

import (
	"bytes"
	"context"
	"image"
	"sync"
	"testing"
	"time"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/boxcrane/internal/demo"
)

// play runs the demo in a Player and returns it with a way to wait for the last
// picture's text to contain something.
func play(t *testing.T) (*Player, func(string), chan struct{}) {
	t.Helper()
	profile := lipgloss.ColorProfile()
	now := time.Now()
	clock := now.Add(-20 * time.Second)
	client := demo.NewAt(func() time.Time { return clock })
	player := NewPlayer(client, Options{LoadProject: demo.Project, LoadActivity: demo.Activity})
	player.History(clock, now, func(at time.Time) { clock = at })
	client.Now = time.Now

	ctx, cancel := context.WithCancel(context.Background())
	var mu sync.Mutex
	text := ""
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		player.Run(ctx, func(*image.RGBA) {
			mu.Lock()
			defer mu.Unlock()
			text = ansi.Strip(player.model.View())
		})
	}()
	t.Cleanup(func() { cancel(); <-ended; lipgloss.SetColorProfile(profile); setTheme(themes[0]) })
	player.Resize(120, 36, 8, 17)
	return player, func(want string) {
		t.Helper()
		deadline := time.Now().Add(5 * time.Second)
		for time.Now().Before(deadline) {
			mu.Lock()
			found := bytes.Contains([]byte(squash(text)), []byte(want))
			mu.Unlock()
			if found {
				return
			}
			time.Sleep(5 * time.Millisecond)
		}
		mu.Lock()
		defer mu.Unlock()
		t.Fatalf("never saw %q:\n%s", want, text)
	}, ended
}

func TestPlayerRunsTheDemo(t *testing.T) {
	player, see, ended := play(t)
	see("api up")
	player.Key("l")
	see("INFO GET")
	player.Key("x")
	see("6/8")
	player.Key("ctrl+p")
	for _, letter := range "batch" {
		player.Key(string(letter))
	}
	see("Nothing matches")
	player.Key("esc")
	player.Key("y")
	see("1 chip =")
	player.Key("q")
	select {
	case <-ended:
	case <-time.After(5 * time.Second):
		t.Fatal("q did not end it")
	}
}

func TestPlayerTakesClicks(t *testing.T) {
	x, y := sidebarPoint(t, fleetLayoutOf(t), resourceContainers, 2)
	player, see, _ := play(t)
	see("api up")
	player.Click(x, y)
	see("postgres up")
}

// fleetLayoutOf is the demo's first screen at the size play uses.
func fleetLayoutOf(t *testing.T) Model {
	t.Helper()
	defer lipgloss.SetColorProfile(lipgloss.ColorProfile())
	return NewStudio(demo.New(), Options{LoadProject: demo.Project}, 120, 36, time.Now()).model
}

func TestPainterRedrawsOnlyWhatChanged(t *testing.T) {
	s, _ := demoStudio(t, 100, 30)
	var kept painter
	for _, keys := range [][]string{nil, {"down"}, {"y"}, {"right"}, {"esc"}, {"?"}, {"esc", "l"}} {
		s.Press(keys...)
		s.run(1)
		got, err := kept.paint(s.model, 8, 17)
		if err != nil {
			t.Fatal(err)
		}
		want, err := new(painter).paint(s.model, 8, 17)
		if err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(got.Pix, want.Pix) {
			t.Fatalf("after %v the reused picture differs from a new one", keys)
		}
	}
}
