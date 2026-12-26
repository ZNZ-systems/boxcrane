package tui

import tea "github.com/charmbracelet/bubbletea"

func (m Model) handleMouse(msg tea.MouseMsg) (tea.Model, tea.Cmd) {
	if m.confirm != nil || m.prompt != promptNone || m.filtering || m.menu != nil || m.bulkMenu != nil || m.showHelp || m.palette != nil || m.search.typing {
		return m, nil
	}
	if m.yard != nil {
		return m.handleYardMouse(msg)
	}
	l, ok := m.layout()
	if !ok {
		return m, nil
	}
	inSidebar := l.sideW > 0 && msg.X < l.mainX-columnGap/2

	switch msg.Button {
	case tea.MouseButtonWheelUp, tea.MouseButtonWheelDown:
		step := 1
		if msg.Button == tea.MouseButtonWheelUp {
			step = -1
		}
		if !inSidebar {
			m.scrollPanel(3 * step)
			return m, nil
		}
		m.moveSelection(step)
		cmd := m.ensureMainPanelCmd()
		return m, cmd

	case tea.MouseButtonLeft:
		if msg.Action != tea.MouseActionPress {
			return m, nil
		}
		if !inSidebar {
			if msg.Y != l.tabsY {
				return m, nil
			}
			tab, ok := m.tabAtColumn(msg.X-l.mainX, l.mainW)
			if !ok {
				return m, nil
			}
			cmd := m.activateTab(tab)
			return m, cmd
		}
		row := msg.Y - l.bodyY
		if row < 0 || row >= len(l.side.hits) || !l.side.hits[row].ok {
			return m, nil
		}
		hit := l.side.hits[row]
		m.active = hit.kind
		if hit.index >= 0 {
			m.setActiveVisibleIndex(hit.index)
		}
		m.clampCursors()
		m.resetPanel()
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	}
	return m, nil
}
