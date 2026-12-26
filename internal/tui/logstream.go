package tui

import (
	"bufio"
	"context"
	"os/exec"
	"strings"
	"sync"
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// maxLogLines bounds the in-memory streamed log buffer.
const maxLogLines = 5000

// logStream owns a running `… logs --follow` process and the channel its output
// lines are delivered on. Each stream is tagged with a generation so stale
// messages from a previous stream are dropped after the user moves on.
type logStream struct {
	gen  int
	ch   chan string
	stop func()
}

// logStreamMsg carries a batch of streamed log lines, or a terminal done/err
// marker.
type logStreamMsg struct {
	gen   int
	lines []string
	done  bool
	err   error
}

// logBatchWindow is how long to gather lines before redrawing. A container that
// logs thousands of lines a second then costs a few dozen redraws, not
// thousands.
const logBatchWindow = 25 * time.Millisecond

// startStream starts cmd, pipes its combined stdout+stderr through a scanner,
// and returns a handle plus the initial read command. The caller is responsible
// for invoking the handle's stop func when the stream is no longer needed.
func startStream(gen int, cmd *exec.Cmd) (*logStream, tea.Cmd) {
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, doneStreamCmd(gen, err)
	}
	cmd.Stderr = cmd.Stdout
	if err := cmd.Start(); err != nil {
		return nil, doneStreamCmd(gen, err)
	}

	ch := make(chan string, 1024)
	quit := make(chan struct{})
	go func() {
		scanner := bufio.NewScanner(stdout)
		scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
		defer close(ch)
		// Always reap the process, including when the reader has gone away.
		defer func() { _ = cmd.Wait() }()
		for scanner.Scan() {
			select {
			case ch <- sanitizeLine(scanner.Text()):
			case <-quit:
				return
			}
		}
	}()

	var once sync.Once
	stop := func() {
		once.Do(func() {
			close(quit)
			if cmd.Process != nil {
				_ = cmd.Process.Kill()
			}
		})
	}
	return &logStream{gen: gen, ch: ch, stop: stop}, readStream(gen, ch)
}

// lineFollower is a client that follows logs itself. The demo does, so that it
// also works where no process can be started, such as in a browser.
type lineFollower interface {
	FollowLines(ctx context.Context, name string, emit func(string))
}

// openLogs follows the logs of name, through the client if it can and through
// the process that start returns otherwise.
func (m Model) openLogs(gen int, name string, start func() (*exec.Cmd, error)) (*logStream, tea.Cmd, error) {
	if follower, ok := m.client.(lineFollower); ok {
		ctx, cancel := context.WithCancel(context.Background())
		ch := make(chan string, 1024)
		go func() {
			defer close(ch)
			follower.FollowLines(ctx, name, func(line string) {
				select {
				case ch <- sanitizeLine(line):
				case <-ctx.Done():
				}
			})
		}()
		return &logStream{gen: gen, ch: ch, stop: cancel}, readStream(gen, ch), nil
	}
	cmd, err := start()
	if err != nil || cmd == nil {
		return nil, nil, err
	}
	stream, read := startStream(gen, cmd)
	return stream, read, nil
}

// readStream returns a command that waits for output on ch and returns every line
// that arrives within the batch window.
func readStream(gen int, ch chan string) tea.Cmd {
	return func() tea.Msg {
		line, ok := <-ch
		if !ok {
			return logStreamMsg{gen: gen, done: true}
		}
		lines := []string{line}
		window := time.After(logBatchWindow)
		for len(lines) < maxLogLines {
			select {
			case line, ok := <-ch:
				if !ok {
					return logStreamMsg{gen: gen, lines: lines}
				}
				lines = append(lines, line)
			case <-window:
				return logStreamMsg{gen: gen, lines: lines}
			}
		}
		return logStreamMsg{gen: gen, lines: lines}
	}
}

func doneStreamCmd(gen int, err error) tea.Cmd {
	return func() tea.Msg {
		return logStreamMsg{gen: gen, done: true, err: err}
	}
}

// ensureMainPanelCmd reconciles the main panel's asynchronous content with the
// current selection and tab: it starts/refreshes the log stream on the Logs
// tab, tears the stream down elsewhere, and lazily fetches one-shot tabs.
func (m *Model) ensureMainPanelCmd() tea.Cmd {
	if m.bufferKind == bufOutput {
		m.stopStream()
		return nil
	}
	container, ok := m.focusedContainer()
	if m.activeMainTab() == tabLogs && !(ok && isSandbox(container)) {
		return m.ensureStreamCmd()
	}
	m.stopStream()
	return m.ensureBufferCmd()
}

// stopStream tears down any running log stream.
func (m *Model) stopStream() {
	if m.stream != nil {
		m.stream.stop()
		m.stream = nil
	}
	m.logKey = ""
}

// ensureStreamCmd starts (or restarts) the follow stream for the currently
// selected log resource when needed.
func (m *Model) ensureStreamCmd() tea.Cmd {
	key := m.currentBufferKey(tabLogs)
	if key == "" {
		m.stopStream()
		m.logLines = nil
		return nil
	}
	if m.stream != nil && m.logKey == key {
		return nil
	}
	return m.startLogStreamCmd(key)
}

func (m *Model) startLogStreamCmd(key string) tea.Cmd {
	m.stopStream()
	m.logKey = key
	stream, read, err := m.openLogs(m.streamGen+1, m.fetchTargetName(), func() (*exec.Cmd, error) {
		_, cmd, err := m.followLogsCommandForSelection()
		return cmd, err
	})
	if err != nil {
		m.logLines = []string{"Logs unavailable: " + err.Error()}
		return nil
	}
	m.logLines = nil
	if read == nil {
		return nil
	}
	m.streamGen++
	m.logFollow = true
	m.panelOffset = 0
	m.stream = stream
	if stream == nil {
		m.logKey = ""
	}
	return read
}

// handleLogStream appends a streamed line (or handles stream termination),
// keeping the view pinned to the bottom while autoscroll is enabled.
func (m Model) handleLogStream(msg logStreamMsg) (tea.Model, tea.Cmd) {
	if m.stream == nil || msg.gen != m.streamGen {
		return m, nil
	}
	if msg.done {
		if msg.err != nil {
			m.statusLine = "log stream error: " + msg.err.Error()
		}
		return m, nil
	}
	m.logLines = append(m.logLines, msg.lines...)
	if len(m.logLines) > maxLogLines {
		m.logLines = m.logLines[len(m.logLines)-maxLogLines:]
	}
	if m.logFollow {
		m.panelOffset = m.maxPanelOffset()
	}
	return m, readStream(msg.gen, m.stream.ch)
}

// logsTabContent renders the streamed log buffer for the Logs tab.
func (m Model) logsTabContent() (string, string) {
	title := "Logs"
	if m.active == resourceSystem {
		title = "System logs"
	} else if name := m.fetchTargetName(); name != "" {
		title = "Logs " + name
	}
	if len(m.logLines) == 0 {
		return title, "Following logs… (waiting for output)"
	}
	return title, strings.Join(m.logLines, "\n")
}
