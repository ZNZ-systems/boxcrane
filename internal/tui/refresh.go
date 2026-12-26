package tui

import (
	"context"
	"slices"
	"sort"
	"sync"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/compose"
	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

const (
	defaultRefreshInterval = 2 * time.Second

	// slowRefreshEvery is how many refreshes pass between re-reads of data that
	// rarely changes or is costly to compute: disk usage, versions, DNS domains,
	// system properties, registry logins.
	slowRefreshEvery = 5

	// `container stats --no-stream` measures for two seconds before it answers.
	// Its counters are cumulative, so overlapping calls started a second apart
	// give an exact reading every second instead of every two.
	statsInterval    = time.Second
	maxStatsInFlight = 4
)

// snapshotMsg is one full reading of every resource list.
type snapshotMsg struct {
	system           containercli.SystemStatus
	containers       []containercli.Container
	images           []containercli.Image
	volumes          []containercli.Volume
	networks         []containercli.NetworkResource
	machines         []containercli.Machine
	registries       []containercli.RegistryLogin
	builder          containercli.BuilderStatus
	systemUsage      containercli.SystemDiskUsage
	systemVersions   []containercli.SystemVersion
	systemDNS        []containercli.SystemDNSDomain
	systemProperties []containercli.SystemProperty
	project          compose.Project
	projectErr       error
	stats            []containercli.Stat
	activity         []ops.Activity
	err              error
	updated          time.Time
}

type (
	autoRefreshMsg time.Time
	statsTickMsg   time.Time
)

// statsMsg is one resource-usage reading, on its own faster clock.
type statsMsg struct {
	stats []containercli.Stat
	err   error
	at    time.Time
}

// fetchInto runs one list call and stores its result, keeping the previous value
// when the call fails so a transient error never blanks a panel.
func fetchInto[T any](ctx context.Context, target *T, fetch func(context.Context) (T, error)) error {
	value, err := fetch(ctx)
	if err != nil {
		return err
	}
	*target = value
	return nil
}

// refreshCmd reads every resource list, in parallel so a refresh costs as much
// as the slowest call and not the sum of them.
func (m Model) refreshCmd() tea.Cmd {
	return m.snapshotCmd(true)
}

func (m Model) snapshotCmd(includeSlow bool) tea.Cmd {
	client := m.client
	msg := snapshotMsg{
		system:           m.system,
		containers:       m.containers,
		images:           m.images,
		volumes:          m.volumes,
		networks:         m.networks,
		machines:         m.machines,
		registries:       m.registries,
		builder:          m.builder,
		systemUsage:      m.systemUsage,
		systemVersions:   m.systemVersions,
		systemDNS:        m.systemDNS,
		systemProperties: m.systemProperties,
	}
	loadProject, loadActivity, hostsDir := m.loadProject, m.loadActivity, m.hostsDir
	return func() tea.Msg {
		ctx := context.Background()

		// With the services down every other call fails with the same complaint,
		// so ask once and let the UI explain how to start them.
		status, err := client.SystemStatus(ctx)
		if err != nil {
			msg.system = containercli.SystemStatus{}
			msg.err = err
			msg.updated = time.Now()
			return msg
		}
		msg.system = status

		type task struct {
			run      func() error
			optional bool // newer subcommands: an older CLI without them is fine
		}
		tasks := []task{
			{run: func() error { return fetchInto(ctx, &msg.containers, client.Containers) }},
			{run: func() error { return fetchInto(ctx, &msg.images, client.Images) }},
			{run: func() error { return fetchInto(ctx, &msg.volumes, client.Volumes) }},
			{run: func() error { return fetchInto(ctx, &msg.networks, client.Networks) }},
			{run: func() error { return fetchInto(ctx, &msg.machines, client.Machines) }},
			{run: func() error { return fetchInto(ctx, &msg.builder, client.BuilderStatus) }},
		}
		if includeSlow {
			tasks = append(tasks,
				task{run: func() error { return fetchInto(ctx, &msg.registries, client.Registries) }},
				task{run: func() error { return fetchInto(ctx, &msg.systemUsage, client.SystemDiskUsage) }},
				task{run: func() error { return fetchInto(ctx, &msg.systemVersions, client.SystemVersion) }},
				task{run: func() error { return fetchInto(ctx, &msg.systemDNS, client.SystemDNS) }, optional: true},
				task{run: func() error { return fetchInto(ctx, &msg.systemProperties, client.SystemProperties) }, optional: true},
			)
		}

		errs := make([]error, len(tasks))
		var wait sync.WaitGroup
		for i, t := range tasks {
			wait.Add(1)
			go func() {
				defer wait.Done()
				if err := t.run(); err != nil && !t.optional {
					errs[i] = err
				}
			}()
		}
		wait.Wait()

		// Re-read the Compose file each time so edits apply live.
		if loadProject != nil {
			msg.project, msg.projectErr = loadProject()
			// Addresses change when containers restart, here or elsewhere.
			_ = compose.Runner{Project: msg.project, HostsDir: hostsDir}.SyncHosts(msg.containers)
		}
		if loadActivity != nil && slices.ContainsFunc(msg.containers, isSandbox) {
			msg.activity = loadActivity()
		}
		msg.containers = slices.DeleteFunc(slices.Clone(msg.containers), func(c containercli.Container) bool {
			return ops.Overdue(c, time.Now()) && client.DeleteContainer(ctx, c.Name(), true) == nil
		})
		msg.sort()
		msg.err = joinErrors(errs)
		msg.updated = time.Now()
		return msg
	}
}

// sort puts running resources first, then orders by name, so rows keep their
// place between refreshes.
func (msg *snapshotMsg) sort() {
	sort.SliceStable(msg.containers, func(i, j int) bool {
		a, b := msg.containers[i], msg.containers[j]
		if (a.State() == "running") != (b.State() == "running") {
			return a.State() == "running"
		}
		return a.Name() < b.Name()
	})
	sort.SliceStable(msg.images, func(i, j int) bool { return msg.images[i].Name() < msg.images[j].Name() })
	sort.SliceStable(msg.volumes, func(i, j int) bool { return msg.volumes[i].Name() < msg.volumes[j].Name() })
	sort.SliceStable(msg.networks, func(i, j int) bool { return msg.networks[i].Name() < msg.networks[j].Name() })
	sort.SliceStable(msg.registries, func(i, j int) bool { return msg.registries[i].Name() < msg.registries[j].Name() })
	sort.SliceStable(msg.machines, func(i, j int) bool {
		a, b := msg.machines[i], msg.machines[j]
		if a.Default != b.Default {
			return a.Default
		}
		if (a.State() == "running") != (b.State() == "running") {
			return a.State() == "running"
		}
		return a.Name() < b.Name()
	})
}

func (m Model) handleSnapshot(msg snapshotMsg) (tea.Model, tea.Cmd) {
	// A list can reorder or lose rows between refreshes. Follow the selected
	// resource by name so the cursor never drifts onto a different one.
	selected := m.selectionNames()

	m.refreshing = false
	m.loaded = true
	m.system = msg.system
	m.containers = msg.containers
	names := make([]string, len(msg.containers))
	for i, c := range msg.containers {
		names[i] = c.Name()
	}
	if m.colorSlots == nil {
		m.colorSlots = map[string]int{}
	}
	assignColors(m.colorSlots, names)
	m.images = msg.images
	m.volumes = msg.volumes
	m.networks = msg.networks
	m.machines = msg.machines
	m.registries = msg.registries
	m.builder = msg.builder
	m.systemUsage = msg.systemUsage
	m.systemVersions = msg.systemVersions
	m.systemDNS = msg.systemDNS
	m.systemProperties = msg.systemProperties
	m.activity = msg.activity
	m.project = msg.project
	m.projectErr = msg.projectErr
	if msg.stats != nil {
		m.recordStats(msg.stats, msg.updated)
	}
	m.pruneStatHistory(msg.containers)
	m.lastUpdated = msg.updated
	m.restoreSelection(selected)
	m.clampCursors()

	switch {
	case msg.err != nil:
		m.err = msg.err
		m.refreshFailed = true
		m.statusLine = msg.err.Error()
	case m.refreshFailed:
		m.err = nil
		m.refreshFailed = false
		m.statusLine = "reconnected"
	case m.statusLine == "starting":
		m.statusLine = ""
	case m.busy == "refreshing":
		m.statusLine = "refreshed"
	}
	if m.busy == "refreshing" {
		m.busy = ""
	}
	if m.startInYard && len(m.containers) > 0 {
		m.startInYard = false
		return m.openYard()
	}
	if m.yard != nil {
		return m, nil
	}
	cmd := m.ensureMainPanelCmd()
	return m, cmd
}

// selectionNames records which resource each panel's cursor is on.
func (m Model) selectionNames() map[resourceKind]string {
	names := map[resourceKind]string{}
	if s, ok := m.selectedService(); ok {
		names[resourceServices] = s.Name
	}
	if r, ok := m.selectedRegistry(); ok {
		names[resourceRegistries] = r.Name()
	}
	if c, ok := m.selectedContainer(); ok {
		names[resourceContainers] = c.Name()
	}
	if i, ok := m.selectedImage(); ok {
		names[resourceImages] = i.Name()
	}
	if v, ok := m.selectedVolume(); ok {
		names[resourceVolumes] = v.Name()
	}
	if n, ok := m.selectedNetwork(); ok {
		names[resourceNetworks] = n.Name()
	}
	if mm, ok := m.selectedMachine(); ok {
		names[resourceMachines] = mm.Name()
	}
	return names
}

func (m *Model) restoreSelection(names map[resourceKind]string) {
	restore := func(kind resourceKind, cursor *int, indexes []int, nameAt func(int) string) {
		want, ok := names[kind]
		if !ok {
			return
		}
		for position, index := range indexes {
			if nameAt(index) == want {
				*cursor = position
				return
			}
		}
	}
	restore(resourceContainers, &m.containerCursor, m.filteredContainerIndexes(), func(i int) string { return m.containers[i].Name() })
	restore(resourceServices, &m.serviceCursor, m.filteredServiceIndexes(), func(i int) string { return m.project.Services[i].Name })
	restore(resourceRegistries, &m.registryCursor, m.filteredRegistryIndexes(), func(i int) string { return m.registries[i].Name() })
	restore(resourceImages, &m.imageCursor, m.filteredImageIndexes(), func(i int) string { return m.images[i].Name() })
	restore(resourceVolumes, &m.volumeCursor, m.filteredVolumeIndexes(), func(i int) string { return m.volumes[i].Name() })
	restore(resourceNetworks, &m.networkCursor, m.filteredNetworkIndexes(), func(i int) string { return m.networks[i].Name() })
	restore(resourceMachines, &m.machineCursor, m.filteredMachineIndexes(), func(i int) string { return m.machines[i].Name() })
}

// autoRefreshCmd schedules the next tick. There is one timer, which keeps going
// while updates are paused, so pausing and resuming cannot add a second.
func (m Model) autoRefreshCmd() tea.Cmd {
	interval := m.refreshInterval
	if interval <= 0 {
		interval = defaultRefreshInterval
	}
	return tea.Tick(interval, func(t time.Time) tea.Msg {
		return autoRefreshMsg(t)
	})
}

func (m Model) refreshWithActiveTab(nextTick tea.Cmd) tea.Cmd {
	return tea.Batch(m.refreshCmd(), m.forceFetchActiveTabCmd(), nextTick)
}

// handleAutoRefresh starts a background refresh. It never announces itself:
// data changing on screen is the signal, a flashing status line is noise.
func (m Model) handleAutoRefresh() (tea.Model, tea.Cmd) {
	nextTick := m.autoRefreshCmd()
	if !m.autoRefresh || m.refreshing || m.confirm != nil || m.prompt != promptNone || m.filtering {
		return m, nextTick
	}
	m.refreshing = true
	m.refreshCount++
	includeSlow := m.refreshCount%slowRefreshEvery == 0
	return m, tea.Batch(m.snapshotCmd(includeSlow), m.forceFetchActiveTabCmd(), nextTick)
}

func statsTickCmd() tea.Cmd {
	return tea.Tick(statsInterval, func(t time.Time) tea.Msg { return statsTickMsg(t) })
}

func (m Model) statsCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		stats, err := client.Stats(context.Background())
		return statsMsg{stats: stats, err: err, at: time.Now()}
	}
}

// handleStatsTick starts the next reading unless paused, or unless earlier ones
// are piling up because the services are slow to answer.
func (m Model) handleStatsTick() (tea.Model, tea.Cmd) {
	if !m.autoRefresh || m.statsInFlight >= maxStatsInFlight || m.runningCount() == 0 {
		return m, statsTickCmd()
	}
	m.statsInFlight++
	return m, tea.Batch(m.statsCmd(), statsTickCmd())
}

func (m Model) handleStats(msg statsMsg) (tea.Model, tea.Cmd) {
	if m.statsInFlight > 0 {
		m.statsInFlight--
	}
	if msg.err == nil && !msg.at.Before(m.statsAt) {
		m.recordStats(msg.stats, msg.at)
	}
	return m, nil
}

func (m *Model) recordStats(stats []containercli.Stat, at time.Time) {
	m.stats = stats
	m.statsAt = at
	m.recordStatHistory(stats, at)
}

func (m Model) runningCount() int {
	n := 0
	for _, c := range m.containers {
		if c.State() == "running" {
			n++
		}
	}
	return n
}

// target is a resource by name. Lists change while a menu is open, so menus
// remember what they were opened for and not where it was.
type target struct {
	kind resourceKind
	name string
}

func (m Model) selectedTarget() target {
	return target{m.active, m.selectionNames()[m.active]}
}

// aim selects a target again, and reports whether it still exists.
func (m *Model) aim(t target) bool {
	if m.active != t.kind {
		m.goToResource(t.kind)
	}
	if t.name == "" {
		return true // the section itself, or a single thing such as the builder
	}
	m.restoreSelection(map[resourceKind]string{t.kind: t.name})
	if m.selectionNames()[t.kind] == t.name {
		return true
	}
	m.statusLine = t.name + " is gone"
	return false
}
