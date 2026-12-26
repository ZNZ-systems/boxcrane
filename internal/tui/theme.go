package tui

import (
	"strings"

	"github.com/charmbracelet/lipgloss"
)

// Theme is a complete colour scheme. Every colour on screen comes from here, so
// adding a theme means adding one entry to themes and nothing else.
type Theme struct {
	Name  string
	Light bool

	Text    string // primary text
	Muted   string // labels, secondary text
	Faint   string // borders, rules, inactive marks
	Surface string // background of the selected row
	Ink     string // text on top of a filled colour

	Accent string
	OK     string
	Warn   string
	Error  string

	Memory  string // chart colours
	Receive string
	Send    string
	Disk    string

	// Series colours identify containers. A container keeps its colour
	// everywhere it appears.
	Series []string
}

var themes = []Theme{
	{
		Name: "harbor",
		Text: "#f0f1f3", Muted: "#7d828a", Faint: "#43474e", Surface: "#1c1e22", Ink: "#000000",
		Accent: "#f0f1f3", OK: "#3fb950", Warn: "#ffb000", Error: "#ff3b4e",
		Memory: "#a04bff", Receive: "#39c5cf", Send: "#ffb000", Disk: "#3fb950",
		Series: []string{"#a04bff", "#3fb950", "#ffb000", "#39c5cf", "#ff6a3d", "#4c8dff", "#ff5fb4", "#b8e04a", "#8fa3ff", "#e0c46c"},
	},
	{
		Name: "harbor-light", Light: true,
		Text: "#16181b", Muted: "#6b7078", Faint: "#b4b9c0", Surface: "#eceef1", Ink: "#ffffff",
		Accent: "#16181b", OK: "#1a7f37", Warn: "#9a6700", Error: "#cf222e",
		Memory: "#7a28e0", Receive: "#0e7c86", Send: "#9a6700", Disk: "#1a7f37",
		Series: []string{"#7a28e0", "#1a7f37", "#9a6700", "#0e7c86", "#cf222e", "#0a58d0", "#b5287e", "#5a7a00", "#bc4c00", "#4a5bd0"},
	},
	{
		Name: "catppuccin",
		Text: "#cdd6f4", Muted: "#7f849c", Faint: "#45475a", Surface: "#313244", Ink: "#11111b",
		Accent: "#89b4fa", OK: "#a6e3a1", Warn: "#fab387", Error: "#f38ba8",
		Memory: "#cba6f7", Receive: "#89dceb", Send: "#f5c2e7", Disk: "#f9e2af",
		Series: []string{"#89b4fa", "#fab387", "#a6e3a1", "#cba6f7", "#f9e2af", "#f38ba8", "#94e2d5", "#b4befe", "#eba0ac", "#f5c2e7"},
	},
	{
		Name: "tokyonight",
		Text: "#c0caf5", Muted: "#737aa2", Faint: "#3b4261", Surface: "#283457", Ink: "#15161e",
		Accent: "#7aa2f7", OK: "#9ece6a", Warn: "#e0af68", Error: "#f7768e",
		Memory: "#bb9af7", Receive: "#7dcfff", Send: "#ff9e64", Disk: "#e0af68",
		Series: []string{"#7aa2f7", "#ff9e64", "#9ece6a", "#bb9af7", "#e0af68", "#f7768e", "#73daca", "#7dcfff", "#b4f9f8", "#c0caf5"},
	},
	{
		Name: "gruvbox",
		Text: "#ebdbb2", Muted: "#a89984", Faint: "#504945", Surface: "#3c3836", Ink: "#1d2021",
		Accent: "#fabd2f", OK: "#b8bb26", Warn: "#fe8019", Error: "#fb4934",
		Memory: "#d3869b", Receive: "#83a598", Send: "#fe8019", Disk: "#fabd2f",
		Series: []string{"#83a598", "#fe8019", "#b8bb26", "#d3869b", "#fabd2f", "#fb4934", "#8ec07c", "#d5c4a1", "#98971a", "#cc241d"},
	},
	{
		Name: "nord",
		Text: "#e5e9f0", Muted: "#8792a8", Faint: "#434c5e", Surface: "#3b4252", Ink: "#242933",
		Accent: "#88c0d0", OK: "#a3be8c", Warn: "#ebcb8b", Error: "#bf616a",
		Memory: "#b48ead", Receive: "#81a1c1", Send: "#d08770", Disk: "#ebcb8b",
		Series: []string{"#88c0d0", "#d08770", "#a3be8c", "#b48ead", "#ebcb8b", "#bf616a", "#8fbcbb", "#81a1c1", "#5e81ac", "#d8dee9"},
	},
	{
		Name: "dracula",
		Text: "#f8f8f2", Muted: "#8390b7", Faint: "#44475a", Surface: "#44475a", Ink: "#191a21",
		Accent: "#bd93f9", OK: "#50fa7b", Warn: "#ffb86c", Error: "#ff5555",
		Memory: "#ff79c6", Receive: "#8be9fd", Send: "#ffb86c", Disk: "#f1fa8c",
		Series: []string{"#8be9fd", "#ffb86c", "#50fa7b", "#bd93f9", "#f1fa8c", "#ff5555", "#ff79c6", "#6272a4", "#69ff94", "#d6acff"},
	},
	{
		Name: "rosepine",
		Text: "#e0def4", Muted: "#908caa", Faint: "#403d52", Surface: "#312e45", Ink: "#191724",
		Accent: "#c4a7e7", OK: "#9ccfd8", Warn: "#f6c177", Error: "#eb6f92",
		Memory: "#c4a7e7", Receive: "#9ccfd8", Send: "#ebbcba", Disk: "#f6c177",
		Series: []string{"#9ccfd8", "#f6c177", "#c4a7e7", "#eb6f92", "#ebbcba", "#31748f", "#a3be8c", "#908caa", "#e0def4", "#b4637a"},
	},
	{
		// Uses the terminal's own 16 colours, so it matches whatever is set there.
		Name: "terminal",
		Text: "", Muted: "8", Faint: "8", Surface: "0", Ink: "0",
		Accent: "12", OK: "10", Warn: "11", Error: "9",
		Memory: "13", Receive: "14", Send: "13", Disk: "11",
		Series: []string{"12", "11", "10", "13", "14", "9", "4", "3", "2", "5"},
	},
}

// ThemeNames lists the built-in themes in display order.
func ThemeNames() []string {
	names := make([]string, len(themes))
	for i, t := range themes {
		names[i] = t.Name
	}
	return names
}

func themeByName(name string) (Theme, bool) {
	name = strings.ToLower(strings.TrimSpace(name))
	for _, t := range themes {
		if t.Name == name {
			return t, true
		}
	}
	return Theme{}, false
}

// lightTerminal is what the terminal said about its background.
var lightTerminal bool

// SetLightTerminal chooses which default theme fits the terminal.
func SetLightTerminal(light bool) {
	lightTerminal = light
	lipgloss.SetHasDarkBackground(!light)
}

func defaultTheme() Theme {
	if lightTerminal {
		return themes[1]
	}
	return themes[0]
}

// theme is the active scheme. Styles below are derived from it by setTheme.
var theme Theme

var (
	textStyle        lipgloss.Style
	strongStyle      lipgloss.Style
	mutedStyle       lipgloss.Style
	faintStyle       lipgloss.Style
	accentStyle      lipgloss.Style
	runningStyle     lipgloss.Style
	stoppedStyle     lipgloss.Style
	errorStyle       lipgloss.Style
	keyHintStyle     lipgloss.Style
	brandStyle       lipgloss.Style
	cursorStyle      lipgloss.Style
	backdropStyle    lipgloss.Style
	searchMatchStyle lipgloss.Style
)

func init() { setTheme(themes[0]) }

func setTheme(t Theme) {
	theme = t
	color := func(value string) lipgloss.TerminalColor {
		if value == "" {
			return lipgloss.NoColor{}
		}
		return lipgloss.Color(value)
	}
	fg := func(value string) lipgloss.Style { return lipgloss.NewStyle().Foreground(color(value)) }

	textStyle = fg(t.Text)
	strongStyle = fg(t.Text).Bold(true)
	mutedStyle = fg(t.Muted)
	faintStyle = fg(t.Faint)
	accentStyle = fg(t.Accent)
	runningStyle = fg(t.OK)
	stoppedStyle = fg(t.Warn)
	errorStyle = fg(t.Error)
	keyHintStyle = fg(t.Text).Bold(true)
	brandStyle = fg(t.Text).Bold(true)
	cursorStyle = lipgloss.NewStyle().Reverse(true)
	backdropStyle = fg(t.Faint)
	searchMatchStyle = fg(t.Ink).Background(color(t.Warn))
	clearColorCache()
}

// applyTheme sets the scheme and colour overrides from config. An unknown or
// empty name picks the default for the terminal background.
func applyTheme(name string, activeColor string, selectedBg string) {
	t, ok := themeByName(name)
	if !ok {
		t = defaultTheme()
	}
	if value := strings.TrimSpace(activeColor); value != "" {
		t.Accent = value
	}
	if value := strings.TrimSpace(selectedBg); value != "" {
		t.Surface = value
	}
	setTheme(t)
}

// chip renders a short label as a filled tile. The ink is whichever of black or
// white reads better on the fill.
func chip(label string, color string) string {
	fill := parseColor(color)
	grid := newCanvas(cellWidth(label)+2, 1)
	grid.text(0, 0, " "+label+" ", inkFor(fill), fill, true)
	return grid.lines()[0]
}

func inkFor(fill rgb) rgb {
	if fill.luminance() > 0.45 {
		return newRGB(0, 0, 0)
	}
	return newRGB(255, 255, 255)
}

// onSurface puts a styled line on the selection background, padded to width.
// Each style reset inside the line would otherwise clear the background too.
func onSurface(line string, width int) string {
	background := parseColor(theme.Surface).sequence(true)
	if background == "" {
		return padRight(line, width)
	}
	seq := "\x1b[" + background + "m"
	return seq + strings.ReplaceAll(padRight(line, width), "\x1b[0m", "\x1b[0m"+seq) + "\x1b[0m"
}

// seriesSlot is a name's preferred identity colour. It depends only on the name,
// so a container usually looks the same from one day to the next.
func seriesSlot(name string) int {
	hash := uint32(2166136261)
	for i := 0; i < len(name); i++ {
		hash = (hash ^ uint32(name[i])) * 16777619
	}
	return int((hash ^ hash>>15) % 1000)
}

// assignColors gives every name a slot, moving to the next free one when two
// names want the same colour. Slots already handed out never change.
func assignColors(slots map[string]int, names []string) {
	count := len(theme.Series)
	if count == 0 {
		return
	}
	taken := map[int]int{}
	for _, name := range names {
		if slot, ok := slots[name]; ok {
			taken[slot%count]++
		}
	}
	for _, name := range names {
		if _, ok := slots[name]; ok {
			continue
		}
		slot, best := seriesSlot(name)%count, -1
		for i := range count {
			candidate := (slot + i) % count
			if best < 0 || taken[candidate] < taken[best] {
				best = candidate
			}
		}
		slots[name] = best
		taken[best]++
	}
}

// colorOf is the identity colour of a container.
func (m Model) colorOf(name string) string {
	if len(theme.Series) == 0 {
		return theme.Accent
	}
	if slot, ok := m.colorSlots[name]; ok {
		return theme.Series[slot%len(theme.Series)]
	}
	return theme.Series[seriesSlot(name)%len(theme.Series)]
}

// lipglossFg is a plain foreground style for a theme colour.
func lipglossFg(value string) lipgloss.Style {
	return lipgloss.NewStyle().Foreground(lipgloss.Color(value))
}
