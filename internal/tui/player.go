package tui

import (
	"context"
	"image"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/muesli/termenv"
)

// Player runs the interface in real time without a terminal: keys and clicks go
// in, pictures come out. The website uses it to run the demo in a browser.
//
// Its methods can be called from anywhere. Run does the work, in one place.
type Player struct {
	model Model
	inbox chan tea.Msg
	paint painter
	cell  playerSize
}

type playerSize struct {
	columns, rows int
	cellW, cellH  float64
}

func NewPlayer(client Client, opts Options) *Player {
	lipgloss.SetColorProfile(termenv.TrueColor)
	return &Player{model: NewWithOptions(client, opts), inbox: make(chan tea.Msg, 256)}
}

// History fills the charts with the time before now, so they do not start empty.
// Before each reading it calls at with the moment being pretended.
func (p *Player) History(from time.Time, until time.Time, at func(time.Time)) {
	for t := from; t.Before(until); t = t.Add(statsInterval) {
		at(t)
		if t.Equal(from) {
			msg := p.model.refreshCmd()().(snapshotMsg)
			msg.updated = t
			p.update(msg)
		}
		stats, err := p.model.client.Stats(context.Background())
		p.update(statsMsg{stats: stats, err: err, at: t})
	}
}

// Send, Key, Click, Wheel and Resize never wait for the interface.
func (p *Player) Send(msg tea.Msg) {
	select {
	case p.inbox <- msg:
	default:
		go func() { p.inbox <- msg }()
	}
}

func (p *Player) Key(name string) { p.Send(keyByName(name)) }

func (p *Player) Click(column, row int) {
	p.Send(tea.MouseMsg{X: column, Y: row, Button: tea.MouseButtonLeft, Action: tea.MouseActionPress})
}

func (p *Player) Wheel(column, row int, down bool) {
	button := tea.MouseButtonWheelUp
	if down {
		button = tea.MouseButtonWheelDown
	}
	p.Send(tea.MouseMsg{X: column, Y: row, Button: button, Action: tea.MouseActionPress})
}

func (p *Player) Resize(columns, rows int, cellW, cellH float64) {
	p.Send(playerSize{columns, rows, cellW, cellH})
}

func (p *Player) update(msg tea.Msg) tea.Cmd {
	next, cmd := p.model.Update(msg)
	p.model = next.(Model)
	return cmd
}

// Run plays until ctx ends or the person quits, and calls frame with every new
// picture. The picture is reused, so frame has to be done with it on return.
func (p *Player) Run(ctx context.Context, frame func(*image.RGBA)) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	defer func() {
		p.model.stopStream()
		if p.model.job != nil {
			p.model.job.cancel()
		}
	}()
	var perform func(tea.Cmd)
	perform = func(cmd tea.Cmd) {
		if cmd == nil {
			return
		}
		go func() {
			msg := cmd()
			if batch, ok := msg.(tea.BatchMsg); ok {
				for _, cmd := range batch {
					perform(cmd)
				}
				return
			}
			if msg == nil {
				return
			}
			select {
			case p.inbox <- msg:
			case <-ctx.Done():
			}
		}()
	}
	perform(p.model.Init())

	handle := func(msg tea.Msg) (quit bool) {
		switch msg := msg.(type) {
		case tea.QuitMsg:
			return true
		case playerSize:
			p.cell = msg
			perform(p.update(tea.WindowSizeMsg{Width: msg.columns, Height: msg.rows}))
		default:
			perform(p.update(msg))
		}
		return false
	}
	for {
		select {
		case <-ctx.Done():
			return
		case msg := <-p.inbox:
			if handle(msg) {
				return
			}
		}
		// Take in everything that is waiting, then draw once.
		for waiting := true; waiting; {
			select {
			case msg := <-p.inbox:
				if handle(msg) {
					return
				}
			default:
				waiting = false
			}
		}
		if p.cell.columns == 0 {
			continue
		}
		if screen, err := p.paint.paint(p.model, p.cell.cellW, p.cell.cellH); err == nil {
			frame(screen.RGBA)
		}
	}
}
