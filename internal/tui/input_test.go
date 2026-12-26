package tui

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// typeKeys sends text the way a terminal does: one key at a time, with a space
// arriving as KeySpace.
func typeKeys(model tea.Model, text string) tea.Model {
	for _, r := range text {
		msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{r}}
		if r == ' ' {
			msg.Type = tea.KeySpace
		}
		model, _ = model.Update(msg)
	}
	return model
}

func TestTypedSpacesReachTheRunPrompt(t *testing.T) {
	client := &fakeClient{}
	var model tea.Model = New(client)
	model, _ = model.Update(tea.WindowSizeMsg{Width: 120, Height: 40})
	model, _ = model.Update(snapshotMsg{images: []containercli.Image{{Configuration: containercli.ImageConfiguration{Name: "nginx:alpine"}}}})
	model = typeKeys(model, "3R")
	model = typeKeys(model, "name=web p=8080:80")
	_, cmd := model.Update(tea.KeyMsg{Type: tea.KeyEnter})
	if cmd == nil {
		t.Fatal("prompt did not submit")
	}
	cmd()
	if client.runOptions.Name != "web" {
		t.Fatalf("name = %q, want web", client.runOptions.Name)
	}
	if got := strings.Join(client.runOptions.Flags, " "); got != "--publish 8080:80" {
		t.Fatalf("flags = %q", got)
	}
}

func TestInvalidPromptInputKeepsWhatWasTyped(t *testing.T) {
	var model tea.Model = New(&fakeClient{})
	model, _ = model.Update(tea.WindowSizeMsg{Width: 120, Height: 40})
	model, _ = model.Update(snapshotMsg{images: []containercli.Image{{Configuration: containercli.ImageConfiguration{Name: "nginx:alpine"}}}})
	model = typeKeys(model, "3R")
	model = typeKeys(model, "name=web FOO=bar")
	model, cmd := model.Update(tea.KeyMsg{Type: tea.KeyEnter})
	if cmd != nil {
		t.Fatal("invalid input was submitted")
	}
	view := ansi.Strip(model.View())
	if !strings.Contains(view, "name=web FOO=bar") || !strings.Contains(view, "e=FOO=bar") {
		t.Fatalf("expected the input and a fix to be shown, got:\n%s", view)
	}
}

func TestFilterNarrowsWhileTypingAndEscRestores(t *testing.T) {
	var model tea.Model = New(&fakeClient{})
	model, _ = model.Update(tea.WindowSizeMsg{Width: 120, Height: 40})
	model, _ = model.Update(snapshotMsg{images: []containercli.Image{
		{Configuration: containercli.ImageConfiguration{Name: "nginx:alpine"}},
		{Configuration: containercli.ImageConfiguration{Name: "redis:7"}},
	}})
	model = typeKeys(model, "/red")
	if got := len(model.(Model).filteredImageIndexes()); got != 1 {
		t.Fatalf("filter matched %d images while typing, want 1", got)
	}
	model, _ = model.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if got := len(model.(Model).filteredImageIndexes()); got != 2 {
		t.Fatalf("esc left %d images, want 2", got)
	}
}

func TestLineInputEditing(t *testing.T) {
	key := func(kind tea.KeyType) tea.KeyMsg { return tea.KeyMsg{Type: kind} }
	tests := []struct {
		name string
		text string
		keys []tea.KeyMsg
		want string
	}{
		{"backspace removes a whole rune", "café", []tea.KeyMsg{key(tea.KeyBackspace)}, "caf"},
		{"insert in the middle", "ac", []tea.KeyMsg{key(tea.KeyLeft), {Type: tea.KeyRunes, Runes: []rune("b")}}, "abc"},
		{"delete word", "run web now", []tea.KeyMsg{key(tea.KeyCtrlW)}, "run web "},
		{"kill to start", "abc", []tea.KeyMsg{key(tea.KeyLeft), key(tea.KeyCtrlU)}, "c"},
		{"kill to end", "abc", []tea.KeyMsg{key(tea.KeyHome), key(tea.KeyCtrlK)}, ""},
		{"paste flattens newlines", "", []tea.KeyMsg{{Type: tea.KeyRunes, Runes: []rune("a\nb"), Paste: true}}, "a b"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			input := newLineInput(tt.text)
			for _, msg := range tt.keys {
				if !input.handle(msg) {
					t.Fatalf("key %q was not handled", msg.String())
				}
			}
			if input.String() != tt.want {
				t.Fatalf("got %q, want %q", input.String(), tt.want)
			}
		})
	}
}

func TestLineInputKeepsCursorVisible(t *testing.T) {
	input := newLineInput(strings.Repeat("x", 50) + "END")
	view := ansi.Strip(input.view(10))
	if cellWidth(view) > 10 || !strings.Contains(view, "END") {
		t.Fatalf("view = %q", view)
	}
}

func TestCompletePath(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{"site.conf", "site.css", "readme"} {
		if err := os.WriteFile(filepath.Join(dir, name), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	input := newLineInput(dir + "/r")
	if more := input.completePath(); more != nil || !strings.HasSuffix(input.String(), "/readme") {
		t.Fatalf("single match: %q %v", input.String(), more)
	}
	input = newLineInput(dir + "/s")
	if more := input.completePath(); len(more) != 2 || !strings.HasSuffix(input.String(), "/site.c") {
		t.Fatalf("shared prefix: %q %v", input.String(), more)
	}
}

func TestSanitizeLine(t *testing.T) {
	tests := map[string]string{
		"plain text":                        "plain text",
		"\x1b[31mred\x1b[0m":                "\x1b[31mred\x1b[0m\x1b[0m",
		"\x1b[2Jcleared":                    "cleared",
		"\x1b]0;evil title\x07ok":           "ok",
		"10%\r50%\r100%":                    "100%",
		"tab\there":                         "tab    here",
		"bell\a":                            "bell",
		"日本語 naïve":                         "日本語 naïve",
		"\x1b[10;10Hmoved\x1b[1mbold\x1b[m": "movedbold",
	}
	for input, want := range tests {
		got := sanitizeLine(input)
		if strings.Contains(want, "\x1b") {
			if got != want {
				t.Errorf("sanitizeLine(%q) = %q, want %q", input, got, want)
			}
		} else if ansi.Strip(got) != want {
			t.Errorf("sanitizeLine(%q) = %q, want %q", input, got, want)
		}
		if strings.Contains(got, "\x1b[2J") || strings.Contains(got, "\x1b]") || strings.Contains(got, "\a") {
			t.Errorf("sanitizeLine(%q) kept a control sequence: %q", input, got)
		}
	}
}

func TestPlaceOverlayKeepsSurroundingCells(t *testing.T) {
	base := "aaaaaaaa\n日本語日本\nbbbbbbbb"
	got := strings.Split(ansi.Strip(placeOverlay(base, "XX\nYY", 3, 0)), "\n")
	if got[0] != "aaaXXaaa" || got[2] != "bbbbbbbb" {
		t.Fatalf("overlay damaged neighbours: %q", got)
	}
}
