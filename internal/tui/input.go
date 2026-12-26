package tui

import (
	"os"
	"path/filepath"
	"sort"
	"strings"
	"unicode"

	tea "github.com/charmbracelet/bubbletea"
)

// lineInput is a single-line text editor with the usual readline keys. The
// cursor is stored as its distance from the end of the text, so replacing the
// text (a default value, a history entry) naturally leaves the cursor at the
// end.
type lineInput struct {
	text []rune
	back int // runes between the cursor and the end of text
}

func newLineInput(value string) lineInput {
	return lineInput{text: []rune(value)}
}

func (l lineInput) String() string { return string(l.text) }

func (l lineInput) cursor() int {
	return clamp(len(l.text)-l.back, 0, len(l.text))
}

func (l *lineInput) set(before []rune, after []rune) {
	text := make([]rune, 0, len(before)+len(after))
	text = append(text, before...)
	text = append(text, after...)
	l.text = text
	l.back = len(after)
}

// insert adds typed or pasted text at the cursor. Newlines become spaces so a
// multi-line paste cannot submit or break a one-line field.
func (l *lineInput) insert(value []rune) {
	at := l.cursor()
	before := append([]rune(nil), l.text[:at]...)
	for _, r := range value {
		if r == '\n' || r == '\r' || r == '\t' {
			r = ' '
		}
		if unicode.IsControl(r) {
			continue
		}
		before = append(before, r)
	}
	l.set(before, l.text[at:])
}

// wordLeft is the index of the start of the word before the cursor.
func (l lineInput) wordLeft() int {
	i := l.cursor()
	for i > 0 && unicode.IsSpace(l.text[i-1]) {
		i--
	}
	for i > 0 && !unicode.IsSpace(l.text[i-1]) {
		i--
	}
	return i
}

func (l lineInput) wordRight() int {
	i := l.cursor()
	for i < len(l.text) && unicode.IsSpace(l.text[i]) {
		i++
	}
	for i < len(l.text) && !unicode.IsSpace(l.text[i]) {
		i++
	}
	return i
}

// handle applies an editing key and reports whether it consumed it.
func (l *lineInput) handle(msg tea.KeyMsg) bool {
	at := l.cursor()
	switch msg.String() {
	case "backspace", "ctrl+h":
		if at > 0 {
			l.set(l.text[:at-1], l.text[at:])
		}
		return true
	case "delete", "ctrl+d":
		if at < len(l.text) {
			l.set(l.text[:at], l.text[at+1:])
		}
		return true
	case "left", "ctrl+b":
		l.back = clamp(l.back+1, 0, len(l.text))
		return true
	case "right", "ctrl+f":
		l.back = clamp(l.back-1, 0, len(l.text))
		return true
	case "home", "ctrl+a":
		l.back = len(l.text)
		return true
	case "end", "ctrl+e":
		l.back = 0
		return true
	case "alt+left", "alt+b", "ctrl+left":
		l.back = len(l.text) - l.wordLeft()
		return true
	case "alt+right", "alt+f", "ctrl+right":
		l.back = len(l.text) - l.wordRight()
		return true
	case "ctrl+w", "alt+backspace":
		l.set(l.text[:l.wordLeft()], l.text[at:])
		return true
	case "ctrl+u":
		l.set(nil, l.text[at:])
		return true
	case "ctrl+k":
		l.set(l.text[:at], nil)
		return true
	}
	// Bubble Tea reports a lone space as KeySpace, not KeyRunes.
	if msg.Type == tea.KeyRunes || msg.Type == tea.KeySpace {
		if msg.Alt {
			return false
		}
		l.insert(msg.Runes)
		return true
	}
	return false
}

// view renders the text with a block cursor, scrolled so the cursor is always
// visible within width columns.
func (l lineInput) view(width int) string {
	if width < 2 {
		width = 2
	}
	at := l.cursor()
	start := 0
	for start < at && cellWidth(string(l.text[start:at])) > width-1 {
		start++
	}
	under := " "
	var after []rune
	if at < len(l.text) {
		under = string(l.text[at])
		after = l.text[at+1:]
	}
	line := string(l.text[start:at]) + cursorStyle.Render(under)
	room := width - cellWidth(line)
	for len(after) > 0 && cellWidth(string(after)) > room {
		after = after[:len(after)-1]
	}
	return line + string(after)
}

// completePath extends the path under the cursor to the longest unambiguous
// match on disk and returns the candidates when there is more than one.
func (l *lineInput) completePath() []string {
	at := l.cursor()
	start := l.wordLeft()
	if at > 0 && unicode.IsSpace(l.text[at-1]) {
		start = at
	}
	word := string(l.text[start:at])
	if strings.HasPrefix(word, ":") { // a path inside the selected container
		return nil
	}
	lookup := word
	if word == "~" || strings.HasPrefix(word, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			lookup = home + word[1:]
		}
	}
	dir, prefix := filepath.Split(lookup)
	readDir := dir
	if readDir == "" {
		readDir = "."
	}
	entries, err := os.ReadDir(readDir)
	if err != nil {
		return nil
	}
	var names []string
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasPrefix(name, prefix) || (prefix == "" && strings.HasPrefix(name, ".")) {
			continue
		}
		if entry.IsDir() {
			name += "/"
		}
		names = append(names, name)
	}
	if len(names) == 0 {
		return nil
	}
	sort.Strings(names)
	common := names[0]
	for _, name := range names[1:] {
		for !strings.HasPrefix(name, common) {
			common = common[:len(common)-1]
		}
	}
	if len(common) > len(prefix) {
		// Escape spaces so the shell-style splitter keeps the path in one piece.
		l.insert([]rune(strings.ReplaceAll(common[len(prefix):], " ", `\ `)))
	}
	if len(names) == 1 {
		return nil
	}
	return names
}
