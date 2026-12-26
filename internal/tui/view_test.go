package tui

import (
	"fmt"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

func fleetModel(t *testing.T, width int, height int) Model {
	t.Helper()
	api := testContainerWithState("api", "ghcr.io/acme/api:1.0", "running")
	api.Configuration.PublishedPorts = []containercli.Port{{HostPort: 8080, ContainerPort: 80, Proto: "tcp"}}
	api.Configuration.Mounts = []containercli.Mount{{Source: "data", Destination: "/data", Options: []string{"ro"}}}
	api.Configuration.Networks = []containercli.Network{{Network: "backend"}}
	api.Configuration.InitProcess.Environment = []string{"MODE=dev", "API_TOKEN=hunter2"}
	api.Status.Networks = []containercli.Network{{Network: "backend", IPv4Address: "10.0.0.5/24"}}
	var model tea.Model = New(&fakeClient{})
	model, _ = model.Update(tea.WindowSizeMsg{Width: width, Height: height})
	model, _ = model.Update(snapshotMsg{
		system:     containercli.SystemStatus{Status: "running", APIServerVersion: "1.8.0"},
		containers: []containercli.Container{api, testContainerWithState("batch", "alpine", "stopped")},
		images:     []containercli.Image{{Configuration: containercli.ImageConfiguration{Name: "ghcr.io/acme/api:1.0"}}},
		volumes:    []containercli.Volume{{Configuration: containercli.VolumeConfiguration{Name: "data"}}},
		networks:   []containercli.NetworkResource{{Configuration: containercli.NetworkConfiguration{Name: "backend", Mode: "nat"}}},
		stats:      []containercli.Stat{{"id": "api", "cpuPercent": 10.0, "memoryUsageBytes": float64(100 << 20)}},
	})
	return model.(Model)
}

func TestEveryFrameFitsTheTerminal(t *testing.T) {
	for _, size := range [][2]int{{60, 10}, {60, 14}, {80, 24}, {100, 30}, {140, 40}, {240, 70}} {
		for kind := resourceKind(0); kind < resourceCount; kind++ {
			for mode := screenNormal; mode < screenModeCount; mode++ {
				base := fleetModel(t, size[0], size[1])
				base.active, base.screenMode = kind, mode
				menu, _ := base.openActionMenu()
				help := base
				help.showHelp = true
				prompt := base.startPullPrompt()
				for name, model := range map[string]Model{"screen": base, "menu": menu.(Model), "help": help, "prompt": prompt} {
					lines := strings.Split(model.View(), "\n")
					if len(lines) != size[1] {
						t.Fatalf("%s at %v, %s, mode %d: %d lines", name, size, resourceLabel(kind), mode, len(lines))
					}
					for i, line := range lines {
						if w := ansi.StringWidth(line); w > size[0] {
							t.Fatalf("%s at %v, %s, mode %d: line %d is %d wide: %q", name, size, resourceLabel(kind), mode, i, w, line)
						}
					}
				}
			}
		}
	}
}

func TestTabVisitsEverySectionOnce(t *testing.T) {
	for _, model := range []Model{New(&fakeClient{}), fleetModel(t, 120, 40)} {
		var current tea.Model = model
		seen := map[resourceKind]bool{}
		for range int(resourceCount) {
			seen[current.(Model).active] = true
			current, _ = current.Update(tea.KeyMsg{Type: tea.KeyTab})
		}
		if len(seen) != int(resourceCount) || current.(Model).active != model.active {
			t.Fatalf("tab visited %d of %d sections and ended on %s", len(seen), resourceCount, resourceLabel(current.(Model).active))
		}
	}
}

func TestClickSelectsWhatIsDrawn(t *testing.T) {
	m := fleetModel(t, 120, 40)
	l, _ := m.layout()
	for y, hit := range l.side.hits {
		if !hit.ok {
			continue
		}
		updated, _ := m.Update(tea.MouseMsg{X: l.sideX + 3, Y: l.bodyY + y, Button: tea.MouseButtonLeft, Action: tea.MouseActionPress})
		if got := updated.(Model).active; got != hit.kind {
			t.Fatalf("clicking line %d (%q) focused %s", y, l.side.lines[y], resourceLabel(got))
		}
	}

	tabs := ansi.Strip(m.renderTabs(l.mainW))
	column := strings.Index(tabs, "Stats")
	updated, _ := m.Update(tea.MouseMsg{X: l.mainX + column + 1, Y: l.tabsY, Button: tea.MouseButtonLeft, Action: tea.MouseActionPress})
	if got := updated.(Model).activeMainTab(); got != tabStats {
		t.Fatalf("clicking Stats opened %s", got.label())
	}
}

func TestFollowedLogsShowTheNewestLine(t *testing.T) {
	for _, height := range []int{12, 24, 40} {
		m := withTab(fleetModel(t, 120, height), resourceContainers, tabLogs)
		m.stream, m.logFollow, m.streamGen = &logStream{gen: 1, ch: make(chan string)}, true, 1
		for i := range 100 {
			m.logLines = append(m.logLines, fmt.Sprintf("line %d", i))
		}
		updated, _ := m.handleLogStream(logStreamMsg{gen: 1, lines: []string{"the newest line"}})
		if !strings.Contains(updated.View(), "the newest line") {
			t.Fatalf("at height %d the last log line is hidden:\n%s", height, updated.View())
		}
	}
}

func TestOverviewHidesSecretsUntilAsked(t *testing.T) {
	m := fleetModel(t, 120, 50)
	view := m.View()
	if strings.Contains(view, "hunter2") || !strings.Contains(view, "MODE=dev") {
		t.Fatalf("expected only the secret value to be hidden:\n%s", view)
	}
	updated, _ := m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune{'v'}})
	if !strings.Contains(updated.View(), "API_TOKEN=hunter2") {
		t.Fatal("v did not reveal the value")
	}
}

func TestOverviewAnswersHowToReachIt(t *testing.T) {
	view := squash(fleetModel(t, 120, 50).View())
	for _, want := range []string{":8080 → 80", "backend 10.0.0.5", "/data ← data read only"} {
		if !strings.Contains(view, want) {
			t.Fatalf("overview is missing %q:\n%s", want, view)
		}
	}
}

func TestInUseCounts(t *testing.T) {
	m := fleetModel(t, 120, 40)
	if m.imageInUseCount("ghcr.io/acme/api:1.0") != 1 || m.volumeInUseCount("data") != 1 || m.networkInUseCount("backend") != 1 {
		t.Fatal("in-use counts are wrong")
	}
	volume := containercli.Mount{Source: "/somewhere/volume.img", Type: map[string]any{"volume": map[string]any{"name": "pgdata"}}}
	m.containers[0].Configuration.Mounts = []containercli.Mount{volume}
	if m.volumeInUseCount("pgdata") != 1 {
		t.Fatal("a named volume reported by path is not counted as in use")
	}
}

func TestContainersGetDistinctColors(t *testing.T) {
	slots := map[string]int{}
	names := []string{"api", "db", "shop", "web", "worker", "cache", "mail", "proxy"}
	assignColors(slots, names)
	seen := map[int]string{}
	for _, name := range names {
		if other, taken := seen[slots[name]]; taken {
			t.Fatalf("%s and %s share a colour", name, other)
		}
		seen[slots[name]] = name
	}
	before := slots["web"]
	assignColors(slots, append([]string{"newcomer"}, names...))
	if slots["web"] != before {
		t.Fatal("adding a container changed another one's colour")
	}
}

func TestEveryThemeRenders(t *testing.T) {
	defer setTheme(themes[0])
	for _, name := range ThemeNames() {
		applyTheme(name, "", "")
		if theme.Name != name || len(theme.Series) < 8 {
			t.Fatalf("theme %s did not apply", name)
		}
		if view := fleetModel(t, 120, 40).View(); !strings.Contains(view, "api") {
			t.Fatalf("theme %s broke the view", name)
		}
	}
}

func TestStoppedServicesExplainThemselves(t *testing.T) {
	var model tea.Model = New(&fakeClient{})
	model, _ = model.Update(tea.WindowSizeMsg{Width: 100, Height: 30})
	model, _ = model.Update(snapshotMsg{err: fmt.Errorf("apiserver is not running")})
	if view := squash(model.View()); !strings.Contains(view, "Container services are not running") || !strings.Contains(view, "Press s to start them") {
		t.Fatalf("no guidance:\n%s", view)
	}
	model, _ = model.Update(snapshotMsg{err: fmt.Errorf(`exec: "container": executable file not found in $PATH`)})
	if view := model.View(); !strings.Contains(view, "brew install container") {
		t.Fatalf("no install hint:\n%s", view)
	}
}
