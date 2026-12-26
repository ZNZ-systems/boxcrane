package tui

import (
	"context"
	"errors"
	"strings"
	"sync"
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// A job is something that takes a while and says what it is doing: a pull, a
// build, bringing a project up. Its output appears as it happens. Leaving the
// output does not stop the job.
type job struct {
	title  string
	busy   string
	lines  []string
	cancel context.CancelFunc
	output chan string
	result *error
	follow bool // it only shows something, so closing the output ends it
}

type jobMsg struct {
	job   *job
	lines []string
	done  bool
	err   error
}

// startJob runs work in the background and shows its output in the main column.
func (m Model) startJob(title string, busy string, work func(ctx context.Context, emit func(string)) error) (tea.Model, tea.Cmd) {
	if m.job != nil && m.job.follow {
		m.job.cancel()
	}
	ctx, cancel := context.WithCancel(context.Background())
	j := &job{title: title, busy: busy, cancel: cancel, output: make(chan string, 256), result: new(error)}
	m.job = j
	m.stopStream()
	m.busy = busy
	m.err = nil
	m.bufferKind = bufOutput
	m.panelTitle = title
	m.panelBody = ""
	m.panelOffset = 0
	m.logFollow = true
	go func() {
		defer close(j.output)
		defer cancel()
		var mu sync.Mutex // several commands may report at once
		*j.result = work(ctx, func(line string) {
			mu.Lock()
			defer mu.Unlock()
			select {
			case j.output <- line:
			case <-ctx.Done():
			}
		})
	}()
	return m, j.read()
}

// read waits for output and returns everything that arrives shortly after.
func (j *job) read() tea.Cmd {
	return func() tea.Msg {
		line, ok := <-j.output
		if !ok {
			return jobMsg{job: j, done: true, err: *j.result}
		}
		lines := []string{line}
		window := time.After(logBatchWindow)
		for {
			select {
			case line, ok := <-j.output:
				if !ok {
					return jobMsg{job: j, lines: lines, done: true, err: *j.result}
				}
				lines = append(lines, line)
			case <-window:
				return jobMsg{job: j, lines: lines}
			}
		}
	}
}

func (m Model) handleJob(msg jobMsg) (tea.Model, tea.Cmd) {
	j := msg.job
	if m.job != j {
		// Replaced by a newer job. It still runs, so its output has to be read or it
		// would block, and its result still changes something.
		if msg.done {
			return m, m.refreshCmd()
		}
		return m, j.read()
	}
	j.lines = append(j.lines, msg.lines...)
	if len(j.lines) > maxLogLines {
		j.lines = j.lines[len(j.lines)-maxLogLines:]
	}
	shown := m.bufferKind == bufOutput && m.panelTitle == j.title
	if j.follow && !shown {
		j.cancel()
	}
	if msg.done && j.follow {
		m.job = nil
		m.busy = ""
	} else if msg.done {
		m.job = nil
		if m.busy == j.busy {
			m.busy = ""
		}
		switch {
		case errors.Is(msg.err, context.Canceled):
			j.lines = append(j.lines, "", "Stopped.")
			m.statusLine = "stopped " + strings.ToLower(j.title)
		case msg.err != nil:
			m.err = msg.err
			m.statusLine = msg.err.Error()
			j.lines = append(j.lines, "", errorStyle.Render("Failed: "+msg.err.Error()))
		default:
			m.statusLine = "done: " + strings.ToLower(j.title)
			if len(j.lines) == 0 {
				j.lines = []string{"Done."}
			}
		}
	}
	if shown {
		m.panelBody = strings.Join(j.lines, "\n")
		if m.logFollow {
			m.panelOffset = m.maxPanelOffset()
		}
	}
	if msg.done {
		return m, m.refreshCmd()
	}
	return m, j.read()
}
