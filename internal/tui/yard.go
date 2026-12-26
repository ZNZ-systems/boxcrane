package tui

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// The Yard shows the fleet as a container port. Every running container is a
// stack of chips in its own colour:
//
//   - each chip is a fixed amount of memory, the same for every stack
//   - white chips are CPU at work, as a share of the CPUs the container has
//   - chips passing underneath are network traffic, in and out
//   - the crane hangs over the selected container, and drops new chips in
//
// This file decides what is where. yard_draw.go puts it on screen.

const (
	yardFrame    = time.Second / 12
	yardGap      = 3 // columns between stacks
	yardMinBay   = 10
	yardMaxBay   = 27
	yardDrop     = 0.45  // seconds a chip takes to land
	yardStagger  = 0.010 // seconds between one chip and the next
	yardRailRows = 3     // rows the crane needs above the tallest stack
)

// yardTickMsg belongs to one opening of the Yard, so ticks left over from an
// earlier one end there.
type yardTickMsg struct {
	yard *yard
	at   time.Time
}

type yardBay struct {
	name    string
	color   int // index into theme.Series
	cpus    float64
	cpu     float64
	memory  float64
	receive float64
	send    float64
	facts   []string // what chips can say

	births []float64 // when each chip was dropped, bottom chip first
	seen   bool
}

type yard struct {
	open   bool
	paused bool
	clock  float64 // seconds of animation, which stands still while paused
	last   time.Time
	bays   []*yardBay
	unit   float64 // bytes of memory per chip
	cursor string
	first  int // leftmost visible bay
	crane  float64
	arrive float64 // when the crane last had a new chip to drop

	frame int // alternates image ids so a new frame replaces the old without a gap
}

func (y *yard) tick() tea.Cmd {
	return tea.Tick(yardFrame, func(t time.Time) tea.Msg { return yardTickMsg{y, t} })
}

func (m Model) openYard() (tea.Model, tea.Cmd) {
	m.stopStream()
	y := &yard{open: true, last: time.Now()}
	if c, ok := m.focusedContainer(); ok {
		y.cursor = c.Name()
	}
	m.yard = y
	m.syncYard()
	return m, y.tick()
}

func (m Model) closeYard() (tea.Model, tea.Cmd) {
	m.yard = nil
	cmd := m.ensureMainPanelCmd()
	return m, cmd
}

func (m Model) handleYardTick(msg yardTickMsg) (tea.Model, tea.Cmd) {
	if m.yard == nil || m.yard != msg.yard {
		return m, nil
	}
	m.advanceYard(msg.at)
	return m, m.yard.tick()
}

// advanceYard moves the scene to a moment in time.
func (m *Model) advanceYard(at time.Time) {
	y := m.yard
	step := math.Min(math.Max(at.Sub(y.last).Seconds(), 0), 0.25)
	y.last = at
	y.frame++
	if y.paused {
		return
	}
	y.clock += step
	m.syncYard()
	if grid, ok := m.yardGrid(); ok {
		if target, ok := grid.center(y.cursor); ok {
			if y.crane == 0 {
				y.crane = target
			}
			y.crane += (target - y.crane) * (1 - math.Exp(-step*7))
		}
	}
}

// syncYard matches the stacks to the containers that run now.
func (m *Model) syncYard() {
	y := m.yard
	for _, bay := range y.bays {
		bay.seen = false
	}
	for _, c := range m.containers {
		if c.State() != "running" {
			continue
		}
		bay := y.bay(c.Name())
		if bay == nil {
			bay = &yardBay{name: c.Name()}
			y.bays = append(y.bays, bay)
		}
		bay.seen = true
		bay.color = m.colorSlots[c.Name()] % max(len(theme.Series), 1)
		bay.cpus = max(float64(c.Configuration.Resources.CPUs), 1)
		if sample, ok := m.latestStatSample(c.Name()); ok {
			bay.cpu, bay.memory = sample.cpuPercent, sample.memoryBytes
			bay.receive, bay.send = sample.receiveRate, sample.sendRate
		}
		bay.facts = yardFacts(c, bay)
	}
	kept := y.bays[:0]
	for _, bay := range y.bays {
		if bay.seen {
			kept = append(kept, bay)
		}
	}
	y.bays = kept
	sort.SliceStable(y.bays, func(i, j int) bool { return y.bays[i].name < y.bays[j].name })
	if y.bay(y.cursor) == nil && len(y.bays) > 0 {
		y.cursor = y.bays[0].name
	}

	grid, ok := m.yardGrid()
	if !ok {
		return
	}
	y.chooseUnit(grid)
	for _, bay := range y.bays {
		want := 0
		if bay.memory > 0 {
			want = clamp(int(math.Round(bay.memory/y.unit)), 1, len(yardSlots(bay.name, grid.bayWidth, grid.levels)))
		}
		if have := len(bay.births); have > want {
			bay.births = bay.births[:want]
		} else {
			for i := have; i < want; i++ {
				bay.births = append(bay.births, y.clock+float64(i-have)*yardStagger)
				y.arrive = y.clock
			}
		}
	}
}

func (y *yard) bay(name string) *yardBay {
	for _, bay := range y.bays {
		if bay.name == name {
			return bay
		}
	}
	return nil
}

// chooseUnit picks how much memory one chip stands for: the smallest round
// amount that lets the biggest container fit. It holds on to its choice until
// the stacks clearly outgrow or undershoot it, so they do not all jump at once.
func (y *yard) chooseUnit(grid yardGrid) {
	biggest := 0.0
	for _, bay := range y.bays {
		biggest = math.Max(biggest, bay.memory)
	}
	if biggest == 0 {
		y.unit = max(y.unit, 1<<20)
		return
	}
	capacity := float64(len(yardSlots("", grid.bayWidth, grid.levels)))
	if chips := biggest / max(y.unit, 1); y.unit > 0 && chips <= capacity*0.95 && chips >= capacity*0.3 {
		return
	}
	y.unit = 1 << 14
	for biggest/y.unit > capacity*0.8 {
		y.unit *= 2
	}
}

func yardFacts(c containercli.Container, bay *yardBay) []string {
	short := func(bytes float64) string {
		return strings.Replace(strings.TrimSuffix(compactBytes(bytes), "B"), " ", "", 1)
	}
	name := bay.name
	facts := []string{name, fmt.Sprintf("%.0f%%", bay.cpu), short(bay.memory), "↓", "↑", "·"}
	if parts := strings.FieldsFunc(name, func(r rune) bool { return r == '-' || r == '_' }); len(parts) > 1 {
		facts = append(facts, parts...)
	}
	for _, port := range c.Configuration.PublishedPorts {
		facts = append(facts, fmt.Sprintf(":%d", port.HostPort))
	}
	if bay.receive >= 1000 {
		facts = append(facts, "↓"+short(bay.receive))
	}
	if bay.send >= 1000 {
		facts = append(facts, "↑"+short(bay.send))
	}
	if ip := c.IP(); ip != "" {
		facts = append(facts, ip[strings.LastIndexByte(ip, '.'):])
	}
	return facts
}

// yardGrid is where stacks stand, in terminal cells.
type yardGrid struct {
	x, y          int // top left of the drawing on screen
	width, height int
	levels        int // rows of chips
	bayWidth      int
	left          int // column of the first visible stack inside the drawing
	names         []string
}

func (m Model) yardGrid() (yardGrid, bool) {
	l, ok := m.layout()
	if !ok || m.yard == nil {
		return yardGrid{}, false
	}
	g := yardGrid{x: l.padX, width: m.width - 2*l.padX, y: l.headerY + 2}
	// Below the stacks: a gap, the traffic lane, a gap, two lines of names and a
	// gap above the footer.
	g.height = l.footerY - g.y - 4
	g.levels = g.height - yardRailRows - 2
	if g.levels < 3 {
		return yardGrid{}, false
	}
	count := len(m.yard.bays)
	if count == 0 {
		return g, true
	}
	visible := min(count, max((g.width+yardGap)/(yardMinBay+yardGap), 1))
	g.bayWidth = clamp((g.width-(visible-1)*yardGap)/visible, yardMinBay, yardMaxBay)
	first := clamp(m.yard.first, 0, count-visible)
	for i, bay := range m.yard.bays {
		if bay.name == m.yard.cursor {
			first = clamp(first, i-visible+1, i)
		}
	}
	m.yard.first = first
	for _, bay := range m.yard.bays[first : first+visible] {
		g.names = append(g.names, bay.name)
	}
	g.left = (g.width - visible*g.bayWidth - (visible-1)*yardGap) / 2
	return g, true
}

func (g yardGrid) bayX(i int) int { return g.left + i*(g.bayWidth+yardGap) }

func (g yardGrid) center(name string) (float64, bool) {
	for i, other := range g.names {
		if other == name {
			return float64(g.bayX(i)) + float64(g.bayWidth)/2, true
		}
	}
	return 0, false
}

// yardSlot is a place a chip can stand, in cells from the stack's bottom left.
type yardSlot struct {
	x, width, level int
	seed            uint32
}

type yardSlotKey struct {
	name          string
	width, levels int
}

var yardSlotCache = map[yardSlotKey][]yardSlot{}

// yardSlots splits a stack into chips of uneven widths, bottom row first. The
// arrangement depends only on the name, so a stack always looks like itself.
func yardSlots(name string, width int, levels int) []yardSlot {
	key := yardSlotKey{name, width, levels}
	if slots, ok := yardSlotCache[key]; ok {
		return slots
	}
	if len(yardSlotCache) > 256 {
		clear(yardSlotCache)
	}
	seed := mixBits(uint32(seriesSlot(name))*2654435761 + uint32(len(name)))
	var slots []yardSlot
	for level := range levels {
		var row []yardSlot
		for x := 0; x < width; {
			seed = mixBits(seed + 0x9e3779b9)
			w := 4 + int(seed%5) // chips are 4 to 8 cells including the gap
			if rest := width - x - w; rest < 4 {
				w = width - x
				if w > 9 {
					w /= 2
				}
			}
			row = append(row, yardSlot{x: x, width: w, level: level, seed: seed})
			x += w
		}
		// Fill each row in its own order, so the top edge is ragged.
		sort.Slice(row, func(i, j int) bool { return mixBits(row[i].seed) < mixBits(row[j].seed) })
		slots = append(slots, row...)
	}
	yardSlotCache[key] = slots
	return slots
}

func mixBits(v uint32) uint32 {
	v ^= v >> 16
	v *= 0x45d9f3b
	v ^= v >> 16
	v *= 0x45d9f3b
	return v ^ v>>16
}

// Fill numbers shared by both ways of drawing. Series colours follow yardSeries.
const (
	yardDim    = 1
	yardWhite  = 2
	yardSteel  = 3
	yardSeries = 4
)

// yardChip is one thing to draw, in cells. Positions are fractional because
// chips move smoothly where the terminal allows it.
type yardChip struct {
	x, y, width, height float64
	fill                int
	label               string
}

// scene lists everything in the drawing, back to front.
func (y *yard) scene(g yardGrid) []yardChip {
	var empty, chips []yardChip
	t := y.clock
	ground := float64(yardRailRows + g.levels - 1)

	for i, name := range g.names {
		bay := y.bay(name)
		left := float64(g.bayX(i))
		slots := yardSlots(name, g.bayWidth, g.levels)
		working := math.Min(bay.cpu/(100*bay.cpus), 1)
		for n, slot := range slots {
			chip := yardChip{x: left + float64(slot.x), y: ground - float64(slot.level), width: float64(slot.width), height: 1}
			if n >= len(bay.births) {
				if slot.seed%100 < 26 {
					chip.fill = yardDim
					empty = append(empty, chip)
				}
				continue
			}
			age := t - bay.births[n]
			if age < 0 {
				continue
			}
			if age < yardDrop {
				fall := 1 - age/yardDrop
				chip.y -= fall * fall * (chip.y - 1) // from the crane down
			}
			chip.fill = yardSeries + bay.color
			// Each chip wanders between working and resting at its own pace; the
			// share working at any moment is the container's load.
			if age > yardDrop && flicker(slot.seed, t*1.6) < working {
				chip.fill = yardWhite
			}
			chip.label = yardLabel(bay.facts, slot, t)
			chips = append(chips, chip)
		}
		chips = append(chips, y.traffic(bay, left, ground+2, float64(g.bayWidth), t)...)
	}
	// Empty places go first, so falling chips pass in front of them.
	return append(append(empty, chips...), y.craneChips(g, t)...)
}

// flicker is noise from 0 to 1 that changes gradually with time.
func flicker(seed uint32, t float64) float64 {
	t += float64(seed%97) / 97
	step := math.Floor(t)
	value := func(n float64) float64 { return float64(mixBits(seed^uint32(int64(n))*2654435761)%10000) / 10000 }
	f := t - step
	f = f * f * (3 - 2*f)
	return value(step)*(1-f) + value(step+1)*f
}

// yardLabel picks something that fits on the chip, and changes it now and then.
func yardLabel(facts []string, slot yardSlot, t float64) string {
	room := slot.width - 2
	if room < 1 {
		return ""
	}
	turn := uint32(t/9 + float64(slot.seed%50)/50)
	pick := mixBits(slot.seed + turn*7919)
	// Most chips say something specific. A few just carry an arrow.
	plain := ""
	for i := range uint32(len(facts)) {
		fact := facts[(pick+i)%uint32(len(facts))]
		switch size := cellWidth(fact); {
		case size > room:
		case size > 1 || pick>>8%5 == 0:
			return fact
		case plain == "":
			plain = fact
		}
	}
	return plain
}

// traffic is the lane under a stack. More chips, moving faster, mean more bytes.
func (y *yard) traffic(bay *yardBay, left, row, width, t float64) []yardChip {
	var chips []yardChip
	// Incoming on the left half and outgoing on the right, so they never collide.
	half := width / 2
	lane := func(rate float64, label string, from float64, direction float64) {
		if rate < 200 {
			return
		}
		const w = 3
		size := math.Min(math.Log10(rate)-2, 5) // 100 B/s is 0, 10 MB/s is 5
		count := clamp(1+int(size/2), 1, max(int(half/(w+1)), 1))
		speed := (1.5 + size*1.4) * direction
		for i := range count {
			at := math.Mod(t*speed+float64(i)*half/float64(count), half)
			if at < 0 {
				at += half
			}
			if at > half-w {
				continue // between one end of the lane and the other
			}
			chips = append(chips, yardChip{x: from + at, y: row, width: w, height: 1, fill: yardSeries + bay.color, label: label})
		}
	}
	lane(bay.receive, "↓", left, -1)
	lane(bay.send, "↑", left+half, 1)
	return chips
}

func (y *yard) craneChips(g yardGrid, t float64) []yardChip {
	if len(g.names) == 0 {
		return nil
	}
	x := y.crane
	chips := []yardChip{
		{x: 0, y: 0.42, width: float64(g.width), height: 0.12, fill: yardSteel},
		{x: x - 3, y: 0.15, width: 6, height: 0.66, fill: yardSteel},
	}
	rope := 1.0
	bay := y.bay(y.cursor)
	if bay == nil {
		return chips
	}
	load := float64(min(cellWidth(bay.name), g.bayWidth-3) + 3)
	chips = append(chips,
		yardChip{x: x - 1.6, y: 0.8, width: 0.16, height: rope, fill: yardSteel},
		yardChip{x: x + 1.44, y: 0.8, width: 0.16, height: rope, fill: yardSteel},
		yardChip{x: math.Max(math.Min(x-load/2, float64(g.width)-load), 0), y: 0.7 + rope, width: load, height: 1, fill: yardSeries + bay.color, label: truncate(bay.name, int(load)-3)},
	)
	return chips
}

func (m Model) handleYardKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	y := m.yard
	move := func(by int) {
		for i, bay := range y.bays {
			if bay.name == y.cursor {
				y.cursor = y.bays[(i+by+len(y.bays))%len(y.bays)].name
				return
			}
		}
	}
	switch msg.String() {
	case "ctrl+c", "q":
		m.stopStream()
		return m, tea.Quit
	case "esc", "y":
		return m.closeYard()
	case "left", "h", "shift+tab":
		move(-1)
	case "right", "l", "tab":
		move(1)
	case " ", "p":
		y.paused = !y.paused
	case "enter":
		m.active = resourceContainers
		m.filter = ""
		for position, index := range m.filteredContainerIndexes() {
			if m.containers[index].Name() == y.cursor {
				m.containerCursor = position
			}
		}
		m.resetPanel()
		return m.closeYard()
	}
	return m, nil
}

func (m Model) handleYardMouse(msg tea.MouseMsg) (tea.Model, tea.Cmd) {
	g, ok := m.yardGrid()
	if !ok || msg.Button != tea.MouseButtonLeft || msg.Action != tea.MouseActionPress {
		return m, nil
	}
	for i, name := range g.names {
		if x := msg.X - g.x - g.bayX(i); x >= 0 && x < g.bayWidth {
			m.yard.cursor = name
		}
	}
	return m, nil
}
