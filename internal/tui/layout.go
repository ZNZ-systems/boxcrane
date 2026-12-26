package tui

// The screen has no boxes. Two columns are separated by space alone: resources
// on the left, the selected one on the right, a line of figures above and a line
// of keys below. Everything here is geometry; drawing lives in view.go.

const (
	minWidth  = 60
	minHeight = 10

	columnGap = 4
)

// layout is where each region of one frame sits. The renderer and the mouse
// handler both use it, so what is drawn and what is clickable cannot disagree.
type layout struct {
	padX    int
	headerY int
	bodyY   int
	bodyH   int
	footerY int

	sideX int
	sideW int
	side  sidebar

	mainX  int
	mainW  int
	titleY int // -1 when there is no room for a title
	tabsY  int
	textY  int
	textH  int
}

func (m Model) layout() (layout, bool) {
	if m.width < minWidth || m.height < minHeight {
		return layout{}, false
	}
	l := layout{padX: 2, titleY: -1}
	if m.width >= 110 {
		l.padX = 3
	}

	// Short terminals give up the outer margins and the title first.
	roomy := m.height >= 24
	if roomy {
		l.headerY = 1
		l.bodyY = 4
		l.footerY = m.height - 2
		l.bodyH = l.footerY - 1 - l.bodyY
	} else {
		l.headerY = 0
		l.bodyY = 2
		l.footerY = m.height - 1
		l.bodyH = l.footerY - l.bodyY
		if m.height >= 14 {
			l.bodyH--
		}
	}
	l.bodyH = max(l.bodyH, 1)

	l.sideX = l.padX
	l.sideW = m.sidebarWidth()
	l.mainX = l.padX
	if l.sideW > 0 {
		l.mainX = l.sideX + l.sideW + columnGap
		l.side = m.buildSidebar(l.sideW, l.bodyH)
	}
	l.mainW = max(m.width-l.mainX-l.padX, 1)

	if roomy {
		l.titleY = l.bodyY
		l.tabsY = l.bodyY + 2
	} else {
		l.tabsY = l.bodyY
	}
	l.textY = l.tabsY + 2
	l.textH = max(l.bodyY+l.bodyH-l.textY, 1)
	return l, true
}

// sidebarWidth is the width of the resource column in the current screen mode.
func (m Model) sidebarWidth() int {
	const minMain = 28
	width := 0
	switch m.screenMode {
	case screenFull:
		return 0
	case screenHalf:
		width = max(m.width/4, 24)
	default:
		if m.sidePanelWidth > 0 && m.sidePanelWidth < 1 {
			width = max(int(float64(m.width)*m.sidePanelWidth), 26)
		} else {
			width = clamp(m.width*38/100, 30, 58)
		}
	}
	return clamp(width, 1, max(m.width-minMain-columnGap-4, 1))
}
