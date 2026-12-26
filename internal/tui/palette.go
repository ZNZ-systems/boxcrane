package tui

import (
	"sort"
	"strings"
	"unicode"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
)

// The palette finds anything by typing a few letters of it: a container, an
// action on the selection, a section, a theme.

type paletteItem struct {
	label string
	note  string // what kind of thing it is, or the key that does the same
	run   func(Model) (tea.Model, tea.Cmd)
}

type palette struct {
	input  lineInput
	items  []paletteItem
	found  []paletteItem
	cursor int
	// theme is what to return to when browsing themes is cancelled.
	theme Theme
}

func (m Model) openPalette() (tea.Model, tea.Cmd) {
	p := &palette{items: m.paletteItems(), theme: theme}
	p.search()
	m.palette = p
	return m, nil
}

func (m Model) paletteItems() []paletteItem {
	press := func(key string) func(Model) (tea.Model, tea.Cmd) {
		return func(m Model) (tea.Model, tea.Cmd) { return m.handleKey(keyMsgFor(key)) }
	}
	var items []paletteItem

	// Actions on the selection first: it is what people look at when they open
	// this.
	if _, actions := m.actionMenuItems(); len(actions) > 0 {
		subject := m.selectionTitle()
		if c, ok := m.focusedContainer(); ok {
			subject = c.Name()
		} else if image, ok := m.selectedImage(); ok && m.active == resourceImages {
			subject = shortImageRef(image.Name())
		}
		aimed := m.selectedTarget()
		for _, action := range actions {
			label := action.label
			if subject != "" {
				label = subject + ": " + strings.ToLower(label[:1]) + label[1:]
			}
			items = append(items, paletteItem{label: label, note: action.key, run: func(m Model) (tea.Model, tea.Cmd) {
				if !m.aim(aimed) {
					return m, nil
				}
				return m.handleKey(keyMsgFor(action.key))
			}})
		}
	}
	for _, index := range m.filteredContainerIndexes() {
		c := m.containers[index]
		items = append(items, paletteItem{label: c.Name(), note: c.State(), run: func(m Model) (tea.Model, tea.Cmd) {
			m.goToResource(resourceContainers)
			m.aim(target{resourceContainers, c.Name()})
			cmd := m.ensureMainPanelCmd()
			return m, cmd
		}})
	}
	for _, s := range sections {
		items = append(items, paletteItem{label: "Go to " + s.title, note: string(rune('1' + int(s.kind))), run: func(m Model) (tea.Model, tea.Cmd) {
			m.goToResource(s.kind)
			cmd := m.ensureMainPanelCmd()
			return m, cmd
		}})
	}
	for _, action := range []struct{ label, key string }{
		{"Open the Yard", "y"}, {"Find in the main column", "ctrl+f"}, {"Filter the lists", "/"},
		{"Pull an image", "a"}, {"Build an image", "b"}, {"Run a container command", ":"},
		{"Pause or resume live updates", "u"}, {"Refresh now", "r"}, {"Open the config file", "o"}, {"Show all keys", "?"}, {"Quit", "q"},
	} {
		items = append(items, paletteItem{label: action.label, note: action.key, run: press(action.key)})
	}
	for _, name := range ThemeNames() {
		items = append(items, paletteItem{label: "Theme: " + name, note: "theme", run: func(m Model) (tea.Model, tea.Cmd) {
			applyTheme(name, "", "")
			m.statusLine = "theme " + name
			if m.saveTheme != nil {
				if err := m.saveTheme(name); err != nil {
					m.err = err
					m.statusLine = "the theme could not be saved: " + err.Error()
				}
			}
			return m, nil
		}})
	}
	for _, command := range m.customCommands {
		items = append(items, paletteItem{label: command.Name, note: "your command", run: func(m Model) (tea.Model, tea.Cmd) {
			next, cmd, err := m.submitPrompt(promptCustomCommand, "", command.Name)
			if err != nil {
				m.err, m.statusLine = err, err.Error()
				return m, nil
			}
			return next, cmd
		}})
	}
	return items
}

// search ranks the items against what has been typed.
func (p *palette) search() {
	query := strings.TrimSpace(p.input.String())
	p.cursor = 0
	if query == "" {
		p.found = p.items
		return
	}
	type scored struct {
		item  paletteItem
		score int
	}
	var hits []scored
	for _, item := range p.items {
		if score, ok := fuzzyScore(query, item.label); ok {
			hits = append(hits, scored{item, score})
		}
	}
	sort.SliceStable(hits, func(i, j int) bool { return hits[i].score > hits[j].score })
	p.found = p.found[:0:0]
	for _, hit := range hits {
		p.found = append(p.found, hit.item)
	}
}

// fuzzyScore reports whether the letters of query appear in text in order, and
// how good a match it is. Runs of letters and starts of words count for more.
func fuzzyScore(query string, text string) (int, bool) {
	wanted := []rune(strings.ToLower(query))
	letters := []rune(strings.ToLower(text))
	score, at, streak := 0, 0, 0
	for _, want := range wanted {
		if want == ' ' {
			streak = 0
			continue
		}
		found := -1
		// Prefer the start of a word over the next letter that happens to fit.
		for i := at; i < len(letters); i++ {
			if letters[i] != want {
				continue
			}
			if i == at && streak > 0 {
				found = i
				break
			}
			start := i == 0 || !unicode.IsLetter(letters[i-1]) && !unicode.IsDigit(letters[i-1])
			if start {
				found = i
				break
			}
			if found < 0 {
				found = i
			}
		}
		if found < 0 {
			return 0, false
		}
		switch {
		case found == at && streak > 0:
			streak++
			score += 6 + streak
		case found == 0:
			streak = 1
			score += 12
		case !unicode.IsLetter(letters[found-1]) && !unicode.IsDigit(letters[found-1]):
			streak = 1
			score += 9
		default:
			streak = 1
			score -= found - at
		}
		at = found + 1
	}
	return score*8 - len(letters), true
}

func (m Model) handlePaletteKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	p := m.palette
	switch msg.String() {
	case "ctrl+c":
		m.stopStream()
		return m, tea.Quit
	case "esc", "ctrl+p":
		setTheme(p.theme)
		m.palette = nil
		return m, nil
	case "up", "ctrl+k":
		p.cursor = max(p.cursor-1, 0)
	case "down", "ctrl+j", "tab":
		p.cursor = min(p.cursor+1, max(len(p.found)-1, 0))
	case "enter":
		if len(p.found) == 0 {
			return m, nil
		}
		item := p.found[p.cursor]
		setTheme(p.theme)
		m.palette = nil
		return item.run(m)
	default:
		if p.input.handle(msg) {
			p.search()
		}
	}
	// Themes are worth seeing before choosing one.
	preview := p.theme
	if len(p.found) > 0 {
		if name, ok := strings.CutPrefix(p.found[p.cursor].label, "Theme: "); ok {
			preview, _ = themeByName(name)
		}
	}
	if theme.Name != preview.Name || theme.Accent != preview.Accent || theme.Surface != preview.Surface {
		setTheme(preview)
	}
	return m, nil
}

func (m Model) renderPalette(base string) string {
	p := m.palette
	width := clamp(m.width*3/5, 50, 80)
	inner := m.popupInner(width)
	height := clamp(m.height-12, 3, 12)
	lines := []string{keyHintStyle.Render("❯ ") + p.input.view(inner-2), ""}
	start := visibleStart(p.cursor, height, len(p.found))
	for i := start; i < start+height; i++ {
		if i >= len(p.found) {
			if i == 0 {
				lines = append(lines, mutedStyle.Render("Nothing matches"))
				continue
			}
			lines = append(lines, "")
			continue
		}
		item := p.found[i]
		label, marker := mutedStyle.Render(item.label), "  "
		if i == p.cursor {
			label, marker = strongStyle.Render(item.label), strongStyle.Render("▸ ")
		}
		note := faintStyle.Render(item.note)
		label = truncate(marker+label, inner-cellWidth(note)-2)
		lines = append(lines, label+strings.Repeat(" ", max(inner-cellWidth(label)-cellWidth(ansi.Strip(note)), 1))+note)
	}
	if len(p.found) > 0 && strings.HasPrefix(p.found[p.cursor].label, "Theme: ") {
		return m.popupOver(base, "What do you want to do?", lines, width) // show the theme at work
	}
	return m.popup(base, "What do you want to do?", lines, width)
}
