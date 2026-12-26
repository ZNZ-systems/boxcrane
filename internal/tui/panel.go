package tui

import (
	"regexp"
	"strings"
	"unicode"

	"github.com/charmbracelet/x/ansi"
)

// panelContent is the body of the main column. Lines may be many (a log), so
// styling that depends only on the line itself is deferred until it is visible.
type panelContent struct {
	lines []string
	style func(string) string
}

// window returns the visible lines, styled, with search matches marked. A match
// past the right edge scrolls its line sideways so it can be seen.
func (p panelContent) window(width int, height int, offset *int, find search) []string {
	*offset = clamp(*offset, 0, max(len(p.lines)-height, 0))
	visible := make([]string, height)
	for i := range visible {
		if *offset+i >= len(p.lines) {
			break
		}
		line := p.lines[*offset+i]
		shift := 0
		if find.query != "" {
			plain := ansi.Strip(line)
			if ranges := findAll(plain, find.query); len(ranges) > 0 {
				if end := cellWidth(plain[:ranges[0][1]]); end > width {
					shift = min(end-width/2, cellWidth(plain)-width+1)
				}
			}
		}
		if p.style != nil {
			line = p.style(line)
		}
		line = find.highlight(line)
		if shift > 0 {
			line = faintStyle.Render("…") + ansi.TruncateLeft(line, shift+1, "")
		}
		visible[i] = truncate(line, width)
	}
	return visible
}

// panel builds the content for the current tab or command output.
func (m Model) panel(width int, height int) panelContent {
	if m.bufferKind == bufOutput {
		return panelContent{lines: splitLines(m.panelBody)}
	}
	if s := sectionFor(m.active); !s.single && s.count(m) == 0 {
		lines := wrapText(m.emptyMessage(s), min(width, 72))
		for i, line := range lines {
			lines[i] = mutedStyle.Render(line)
		}
		return panelContent{lines: lines}
	}
	switch m.activeMainTab() {
	case tabConfig:
		if container, ok := m.focusedContainer(); ok {
			return panelContent{lines: m.containerOverview(container, width, height)}
		}
	case tabLogs:
		if container, ok := m.focusedContainer(); ok && isSandbox(container) {
			return panelContent{lines: m.sandboxCommands(container.Name(), width)}
		}
		if len(m.logLines) == 0 {
			_, message := m.logsTabContent()
			return panelContent{lines: []string{mutedStyle.Render(message)}}
		}
		return panelContent{lines: m.logLines, style: styleLogLine}
	case tabStats:
		return panelContent{lines: m.statsLines(width, height)}
	case tabInspect:
		if m.bufferKind == bufTab {
			return panelContent{lines: splitLines(m.panelBody), style: styleJSONLine}
		}
	case tabTop:
		if m.bufferKind == bufTab {
			return panelContent{lines: styleTable(splitLines(m.panelBody))}
		}
	}
	_, body := m.tabContent(effectiveNow(m.lastUpdated))
	return panelContent{lines: styleDetails(strings.Split(body, "\n"), width)}
}

func (m Model) panelPageSize() int {
	if l, ok := m.layout(); ok {
		return l.textH
	}
	return 1
}

func (m Model) maxPanelOffset() int {
	l, ok := m.layout()
	if !ok {
		return 0
	}
	return max(len(m.panel(l.mainW, l.textH).lines)-l.textH, 0)
}

func (m *Model) clampPanelOffset() {
	m.panelOffset = clamp(m.panelOffset, 0, m.maxPanelOffset())
}

var detailPair = regexp.MustCompile(`^  ([A-Za-z][A-Za-z0-9 ./_-]{0,28}):\s+(.*)$`)

// styleDetails turns "  Label:  value" text into two quiet columns: grey labels,
// bright values. Long values wrap under themselves instead of being cut, since
// the end of a digest or a command line is often the part that matters.
func styleDetails(lines []string, width int) []string {
	labelWidth := 0
	for _, line := range lines {
		if pair := detailPair.FindStringSubmatch(line); pair != nil {
			labelWidth = max(labelWidth, len(pair[1]))
		}
	}
	out := make([]string, 0, len(lines))
	for i, line := range lines {
		pair := detailPair.FindStringSubmatch(line)
		switch {
		case pair != nil:
			value := strings.TrimSpace(pair[2])
			valueWidth := max(width-labelWidth-3, 8)
			style := textStyle
			if value == "-" || value == "" {
				value, style = "–", faintStyle
			}
			for n, part := range wrapText(value, valueWidth) {
				label := pair[1]
				if n > 0 {
					label = ""
				}
				out = append(out, mutedStyle.Render(padRight(label, labelWidth))+"   "+style.Render(part))
			}
		case strings.TrimSpace(line) == "":
			out = append(out, "")
		case !strings.HasPrefix(line, " "):
			// The first heading repeats the title above it.
			if i == 0 && len(lines) > 1 {
				continue
			}
			out = append(out, faintStyle.Render(line))
		default:
			out = append(out, textStyle.Render(truncate(strings.TrimPrefix(line, "  "), width)))
		}
	}
	return out
}

// styleTable keeps the header row of command output quiet and the rows plain.
func styleTable(lines []string) []string {
	if len(lines) > 1 {
		lines[0] = faintStyle.Render(lines[0])
	}
	return lines
}

// wrapText breaks a value at spaces where it can and mid-word where it must.
func wrapText(value string, width int) []string {
	if width < 1 {
		width = 1
	}
	return strings.Split(ansi.Wrap(value, width, " "), "\n")
}

var logLevel = regexp.MustCompile(`(?i)\b(error|err|fatal|panic|critical|crit|exception|warn|warning)\b`)

// styleLogLine picks out problems and leaves everything else alone. Lines that
// bring their own colours keep them.
func styleLogLine(line string) string { return logStyler()(line) }

// logStyler is styleLogLine with the colours of this moment, for use outside the
// interface's own goroutine, where the theme may change at any time.
func logStyler() func(string) string {
	plain, warning, problem := textStyle, stoppedStyle, errorStyle
	return func(line string) string {
		if line == "" || strings.Contains(line, "\x1b") {
			return line
		}
		match := logLevel.FindString(line)
		switch {
		case match == "":
			return plain.Render(line)
		case strings.HasPrefix(strings.ToLower(match), "warn"):
			return warning.Render(line)
		default:
			return problem.Render(line)
		}
	}
}

// styleJSONLine colours one line of pretty-printed JSON: keys step back, values
// stand out, punctuation nearly disappears.
func styleJSONLine(line string) string {
	var out strings.Builder
	for i := 0; i < len(line); {
		switch c := line[i]; {
		case c == '"':
			end := i + 1
			for end < len(line) && line[end] != '"' {
				if line[end] == '\\' {
					end++
				}
				end++
			}
			end = min(end+1, len(line))
			token := line[i:end]
			if rest := strings.TrimLeft(line[end:], " "); strings.HasPrefix(rest, ":") {
				out.WriteString(mutedStyle.Render(token))
			} else {
				out.WriteString(textStyle.Render(token))
			}
			i = end
		case unicode.IsDigit(rune(c)) || c == '-' || unicode.IsLetter(rune(c)):
			end := i
			for end < len(line) && !strings.ContainsRune(",]} ", rune(line[end])) {
				end++
			}
			end = max(end, i+1)
			out.WriteString(lipglossFg(theme.Receive).Render(line[i:end]))
			i = end
		case c == ' ':
			out.WriteByte(' ')
			i++
		default:
			out.WriteString(faintStyle.Render(string(c)))
			i++
		}
	}
	return out.String()
}
