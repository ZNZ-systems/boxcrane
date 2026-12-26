package tui

import (
	"context"
	"errors"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
)

func jobModel(t *testing.T, work func(context.Context, func(string)) error) (tea.Model, tea.Cmd) {
	t.Helper()
	return fleetModel(t, 120, 30).startJob("Pull nginx", "pulling nginx", work)
}

func TestJobKeepsRunningWhenItsOutputIsClosed(t *testing.T) {
	next := make(chan string)
	model, cmd := jobModel(t, func(_ context.Context, emit func(string)) error {
		for line := range next {
			emit(line)
		}
		return nil
	})
	next <- "layer 1"
	model, cmd = model.Update(cmd())
	if !strings.Contains(model.View(), "layer 1") || !strings.Contains(model.View(), "pulling nginx") {
		t.Fatalf("live output is missing:\n%s", model.View())
	}
	model, _ = model.Update(tea.KeyMsg{Type: tea.KeyEsc})
	next <- "layer 2"
	model, cmd = model.Update(cmd())
	if view := model.View(); strings.Contains(view, "layer") || !strings.Contains(view, "pulling nginx") {
		t.Fatalf("after esc the job should continue out of sight:\n%s", view)
	}
	close(next)
	model, cmd = model.Update(cmd())
	if state := model.(Model); state.job != nil || state.busy != "" || cmd == nil {
		t.Fatalf("the job did not end cleanly: busy %q", state.busy)
	}
}

func TestJobCanBeStopped(t *testing.T) {
	model, cmd := jobModel(t, func(ctx context.Context, emit func(string)) error {
		emit("working")
		<-ctx.Done()
		return ctx.Err()
	})
	model, cmd = model.Update(cmd())
	model, _ = model.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'x'}})
	model, _ = model.Update(cmd())
	if state := model.(Model); state.job != nil || state.err != nil || !strings.Contains(model.View(), "Stopped.") {
		t.Fatalf("stopping looks like a failure: %v\n%s", state.err, model.View())
	}
}

func TestJobFailureStaysOnScreen(t *testing.T) {
	model, cmd := jobModel(t, func(_ context.Context, emit func(string)) error {
		emit("step 1")
		return errors.New("no space left")
	})
	for cmd != nil && model.(Model).job != nil {
		model, cmd = model.Update(cmd())
	}
	if view := model.View(); !strings.Contains(view, "step 1") || !strings.Contains(view, "Failed: no space left") {
		t.Fatalf("the failure or what led to it is missing:\n%s", view)
	}
}

func TestClosingFollowedLogsStopsThem(t *testing.T) {
	stopped := make(chan struct{})
	model, cmd := jobModel(t, func(ctx context.Context, emit func(string)) error {
		emit("a line")
		<-ctx.Done()
		close(stopped)
		return ctx.Err()
	})
	model.(Model).job.follow = true
	model, cmd = model.Update(cmd())
	model, _ = model.Update(tea.KeyMsg{Type: tea.KeyEsc})
	<-stopped
	model, _ = model.Update(cmd())
	if state := model.(Model); state.job != nil || state.busy != "" || state.err != nil {
		t.Fatalf("left behind: busy %q, err %v", state.busy, state.err)
	}
}

func TestReplacedJobRunsToItsEnd(t *testing.T) {
	finished := make(chan struct{})
	first, firstCmd := jobModel(t, func(_ context.Context, emit func(string)) error {
		for range 5000 {
			emit("line")
		}
		close(finished)
		return nil
	})
	model, _ := first.(Model).startJob("Pull redis", "pulling redis", func(ctx context.Context, _ func(string)) error {
		<-ctx.Done()
		return nil
	})
	defer model.(Model).job.cancel()
	for cmd := firstCmd; ; {
		msg, ok := cmd().(jobMsg)
		if !ok {
			t.Fatal("the first job is no longer read")
		}
		model, cmd = model.Update(msg)
		if msg.done {
			break
		}
	}
	<-finished
	if model.(Model).job.title != "Pull redis" {
		t.Fatal("the first job ended the second")
	}
}
