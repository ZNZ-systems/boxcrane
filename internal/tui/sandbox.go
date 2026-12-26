package tui

import (
	"fmt"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

func isSandbox(c containercli.Container) bool {
	_, ok := ops.SandboxOf(c)
	return ok
}

// tabLabel names a tab. A sandbox's own process prints nothing, so its log tab
// shows the commands that ran in it instead.
func (m Model) tabLabel(t mainTab) string {
	if t == tabLogs {
		if c, ok := m.focusedContainer(); ok && isSandbox(c) {
			return "Commands"
		}
	}
	return t.label()
}

func (m Model) activityOf(name string) []ops.Activity {
	var out []ops.Activity
	for _, entry := range m.activity {
		if entry.Sandbox == name {
			out = append(out, entry)
		}
	}
	return out
}

// sandboxCommands lists what ran in a sandbox: when, how it ended, how long it
// took, and the command.
func (m Model) sandboxCommands(name string, width int) []string {
	entries := m.activityOf(name)
	if len(entries) == 0 {
		return []string{mutedStyle.Render("Nothing has run in this sandbox yet.")}
	}
	lines := make([]string, 0, len(entries))
	for _, entry := range entries {
		mark := runningStyle.Render(padRight("ok", 4))
		if entry.ExitCode != 0 {
			mark = errorStyle.Render(padRight(fmt.Sprint(entry.ExitCode), 4))
		}
		lines = append(lines, truncate(
			faintStyle.Render(entry.Time.Local().Format("15:04:05"))+"  "+mark+
				mutedStyle.Render(padLeft(shortDuration(time.Duration(entry.DurationMs)*time.Millisecond), 6))+"  "+
				textStyle.Render(sanitizeLine(entry.Command)), width))
	}
	return lines
}

func shortDuration(d time.Duration) string {
	switch {
	case d < time.Second:
		return fmt.Sprintf("%dms", d.Milliseconds())
	case d < time.Minute:
		return fmt.Sprintf("%.1fs", d.Seconds())
	case d < time.Hour:
		return fmt.Sprintf("%dm", int(d.Minutes()))
	default:
		return fmt.Sprintf("%dh", int(d.Hours()))
	}
}

func timeLeft(label ops.SandboxLabel, now time.Time) string {
	expires, err := time.Parse(time.RFC3339, label.ExpiresAt)
	if err != nil {
		return ""
	}
	left := max(expires.Sub(now), 0)
	if left > time.Minute {
		// Labels carry whole seconds, so rounding down would show 29m for 30.
		return shortDuration(left.Round(time.Minute))
	}
	return shortDuration(left.Round(time.Second))
}
