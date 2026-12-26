package tui

import (
	"fmt"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

func key(kind tea.KeyType) tea.KeyMsg { return tea.KeyMsg{Type: kind} }

func TestPaletteFindsThings(t *testing.T) {
	defer setTheme(themes[0])
	for query, want := range map[string]string{
		"batch":   "batch",
		"api log": "api: logs",
		"apish":   "api: open a shell",
		"yard":    "Open the Yard",
		"goto im": "Go to Images",
		"nord":    "Theme: nord",
		"stop":    "api: stop",
		"sys":     "Go to System",
		"pull":    "Pull an image",
		"tokyo":   "Theme: tokyonight",
	} {
		model, _ := fleetModel(t, 120, 40).Update(key(tea.KeyCtrlP))
		model = typeKeys(model, query)
		if found := model.(Model).palette.found; len(found) == 0 || found[0].label != want {
			first := "nothing"
			if len(found) > 0 {
				first = found[0].label
			}
			t.Errorf("%q found %q, want %q", query, first, want)
		}
	}
}

func TestPaletteRunsWhatItFinds(t *testing.T) {
	defer setTheme(themes[0])
	model, _ := fleetModel(t, 120, 40).Update(key(tea.KeyCtrlP))
	model, _ = typeKeys(model, "batch").Update(key(tea.KeyEnter))
	if c, _ := model.(Model).selectedContainer(); c.Name() != "batch" || model.(Model).palette != nil {
		t.Fatalf("selected %q", c.Name())
	}
	saved := ""
	state := model.(Model)
	state.saveTheme = func(name string) error { saved = name; return nil }
	model, _ = state.Update(key(tea.KeyCtrlP))
	model = typeKeys(model, "gruv")
	if theme.Name != "gruvbox" {
		t.Fatal("the theme is not previewed")
	}
	cancelled, _ := model.Update(key(tea.KeyEsc))
	if theme.Name != "harbor" || cancelled.(Model).palette != nil {
		t.Fatalf("cancelling kept %s", theme.Name)
	}
	model, _ = state.Update(key(tea.KeyCtrlP))
	if _, _ = typeKeys(model, "gruv").Update(key(tea.KeyEnter)); theme.Name != "gruvbox" || saved != "gruvbox" {
		t.Fatalf("theme %s, saved %q", theme.Name, saved)
	}
}

func TestSearchFindsHighlightsAndSteps(t *testing.T) {
	m := withTab(fleetModel(t, 100, 30), resourceContainers, tabLogs)
	m.stream = &logStream{stop: func() {}}
	for i := range 300 {
		line := fmt.Sprintf("line %d fine", i)
		if i == 50 || i == 200 {
			line = fmt.Sprintf("line %d TIMEOUT from upstream", i)
		}
		m.logLines = append(m.logLines, line)
	}
	m.panelOffset = m.maxPanelOffset()
	var model tea.Model = m
	model, _ = model.Update(key(tea.KeyCtrlF))
	model = typeKeys(model, "timeout")
	if view := ansi.Strip(model.View()); !strings.Contains(view, "line 200 TIMEOUT") || !strings.Contains(view, "2 lines") {
		t.Fatalf("did not jump to the newest match:\n%s", view)
	}
	model, _ = model.Update(key(tea.KeyEnter))
	model = typeKeys(model, "n")
	if !strings.Contains(ansi.Strip(model.View()), "line 50 TIMEOUT") {
		t.Fatal("n did not go to the older match")
	}
	model = typeKeys(model, "N")
	if !strings.Contains(ansi.Strip(model.View()), "line 200 TIMEOUT") {
		t.Fatal("N did not come back")
	}
	model, _ = model.Update(key(tea.KeyEsc))
	if model.(Model).search.query != "" {
		t.Fatal("esc did not clear the search")
	}
}

func TestHighlightKeepsTheText(t *testing.T) {
	for _, line := range []string{"plain error here", "\x1b[31mred error\x1b[0m tail", "日本 error 語 error", "no match", "ERROR İ error"} {
		if got := ansi.Strip((search{query: "error"}).highlight(line)); got != ansi.Strip(line) {
			t.Errorf("highlighting changed %q to %q", ansi.Strip(line), got)
		}
	}
	if (search{query: "Error"}).matches("error") {
		t.Error("a capital letter should make the search exact")
	}
}

func TestMatchPastTheEdgeIsShown(t *testing.T) {
	content := panelContent{lines: []string{strings.Repeat("x", 300) + "NEEDLE" + strings.Repeat("y", 50)}}
	offset := 0
	if got := content.window(60, 1, &offset, search{query: "needle"})[0]; !strings.Contains(ansi.Strip(got), "NEEDLE") || cellWidth(got) > 60 {
		t.Fatalf("got %q (%d wide)", ansi.Strip(got), cellWidth(got))
	}
}

func TestChoicesAimAtWhatTheyWereOpenedFor(t *testing.T) {
	for name, open := range map[string]tea.KeyMsg{"palette": key(tea.KeyCtrlP), "menu": {Type: tea.KeySpace, Runes: []rune{' '}}} {
		client := &fakeClient{}
		base := fleetModel(t, 120, 40)
		base.client = client
		base.containers = []containercli.Container{testContainerWithState("doomed", "x", "running"), testContainerWithState("web", "x", "running")}
		model, _ := base.Update(open)
		if name == "palette" {
			model = typeKeys(model, "doomed stop")
		}
		// It disappears while the choice is on screen.
		model, _ = model.Update(snapshotMsg{system: base.system, containers: []containercli.Container{testContainerWithState("web", "x", "running")}})
		final := key(tea.KeyEnter)
		if name == "menu" {
			final = tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'x'}}
		}
		model, _ = model.Update(final)
		if state := model.(Model); state.busy != "" || !strings.Contains(state.statusLine, "doomed is gone") {
			t.Errorf("%s: acted on another container: busy %q, status %q", name, state.busy, state.statusLine)
		}
	}
}
