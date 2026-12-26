package tui

import (
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

func TestSandboxShowsWhoWhyAndWhatRan(t *testing.T) {
	now := time.Now()
	c := testContainerWithState("sbx-calm-otter", "alpine", "running")
	c.Configuration.Labels = map[string]string{
		"dev.lazycontainer.sandbox": "true", "dev.lazycontainer.owner": "claude-code",
		"dev.lazycontainer.purpose": "fix the tests", "dev.lazycontainer.expires": now.Add(30 * time.Minute).UTC().Format(time.RFC3339),
	}
	var model tea.Model = New(&fakeClient{})
	model, _ = model.Update(tea.WindowSizeMsg{Width: 140, Height: 40})
	model, _ = model.Update(snapshotMsg{
		system: containercli.SystemStatus{Status: "running"}, containers: []containercli.Container{c}, updated: now,
		activity: []ops.Activity{
			{Sandbox: "sbx-calm-otter", Command: "go test ./...", ExitCode: 1, DurationMs: 2300, Time: now},
			{Sandbox: "another", Command: "not this one", Time: now},
		},
	})
	view := squash(model.View())
	for _, want := range []string{"by claude-code", "gone in 30m", "For fix the tests", "1 2.3s go test ./...", "Commands"} {
		if !strings.Contains(view, want) {
			t.Errorf("missing %q", want)
		}
	}
	if strings.Contains(view, "not this one") {
		t.Error("shows another sandbox's commands")
	}
	model, cmd := model.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'l'}})
	if cmd != nil || !strings.Contains(squash(model.View()), "go test ./...") {
		t.Fatalf("the Commands tab should list commands without following logs:\n%s", model.View())
	}
}
