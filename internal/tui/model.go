package tui

import (
	"context"
	"errors"
	"fmt"
	"os/exec"
	"strconv"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/compose"
	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
)

type Client interface {
	SystemStatus(context.Context) (containercli.SystemStatus, error)
	SystemDiskUsage(context.Context) (containercli.SystemDiskUsage, error)
	SystemVersion(context.Context) ([]containercli.SystemVersion, error)
	SystemDNS(context.Context) ([]containercli.SystemDNSDomain, error)
	SystemProperties(context.Context) ([]containercli.SystemProperty, error)
	Containers(context.Context) ([]containercli.Container, error)
	Images(context.Context) ([]containercli.Image, error)
	Volumes(context.Context) ([]containercli.Volume, error)
	Networks(context.Context) ([]containercli.NetworkResource, error)
	Machines(context.Context) ([]containercli.Machine, error)
	Registries(context.Context) ([]containercli.RegistryLogin, error)
	BuilderStatus(context.Context) (containercli.BuilderStatus, error)
	Stats(context.Context, ...string) ([]containercli.Stat, error)
	Logs(context.Context, string, int) (string, error)
	FollowLogsCommand(string, int) (*exec.Cmd, error)
	BootLogs(context.Context, string, int) (string, error)
	MachineBootLogs(context.Context, string, int) (string, error)
	MachineLogs(context.Context, string, int) (string, error)
	FollowMachineLogsCommand(string, int) (*exec.Cmd, error)
	SystemLogs(context.Context, string) (string, error)
	FollowSystemLogsCommand(string) (*exec.Cmd, error)
	InspectContainer(context.Context, string) (string, error)
	InspectImage(context.Context, string) (string, error)
	InspectVolume(context.Context, string) (string, error)
	InspectNetwork(context.Context, string) (string, error)
	InspectMachine(context.Context, string) (string, error)
	ShellCommand(string, string) (*exec.Cmd, error)
	Exec(context.Context, string, string) (string, error)
	Top(context.Context, string) (string, error)
	Command(context.Context, []string) (string, error)
	// Stream runs a command and passes on each line of output as it appears.
	Stream(context.Context, []string, func(string)) error
	CommandProcess([]string) (*exec.Cmd, error)
	MachineShellCommand(string) (*exec.Cmd, error)
	CreateMachine(context.Context, string, string) error
	SetDefaultMachine(context.Context, string) error
	SetMachine(context.Context, string, []string) error
	PullImage(context.Context, string) (string, error)
	RunImage(context.Context, string, containercli.ContainerLaunchOptions) error
	CreateContainer(context.Context, string, containercli.ContainerLaunchOptions) error
	BuildImage(context.Context, string, string) (string, error)
	TagImage(context.Context, string, string) error
	PushImage(context.Context, string) (string, error)
	SaveImage(context.Context, string, string) (string, error)
	LoadImage(context.Context, string) (string, error)
	RegistryLoginCommand(string, string) (*exec.Cmd, error)
	LogoutRegistry(context.Context, string) error
	StartBuilder(context.Context) error
	StopBuilder(context.Context) error
	DeleteBuilder(context.Context, bool) error
	StartSystem(context.Context) error
	StopSystem(context.Context) error
	Copy(context.Context, string, string) error
	ExportContainer(context.Context, string, string) error
	Start(context.Context, string) error
	Stop(context.Context, string) error
	Restart(context.Context, string) error
	StopMachine(context.Context, string) error
	Kill(context.Context, string) error
	StopAll(context.Context) error
	KillAll(context.Context) error
	DeleteAllContainers(context.Context, bool) error
	DeleteContainer(context.Context, string, bool) error
	DeleteImage(context.Context, string, bool) error
	CreateVolume(context.Context, string, string) error
	CreateNetwork(context.Context, string, string) error
	DeleteVolume(context.Context, string) error
	DeleteNetwork(context.Context, string) error
	DeleteMachine(context.Context, string) error
	PruneContainers(context.Context) error
	PruneImages(context.Context, bool) error
	PruneVolumes(context.Context) error
	PruneNetworks(context.Context) error
}

type resourceKind int

const (
	resourceContainers resourceKind = iota
	resourceServices
	resourceImages
	resourceBuilder
	resourceVolumes
	resourceNetworks
	resourceMachines
	resourceRegistries
	resourceSystem
	resourceCount
)

type mainTab int

const (
	tabConfig mainTab = iota
	tabLogs
	tabStats
	tabTop
	tabInspect
)

// fetched reports whether a tab's content is loaded asynchronously by a
// one-shot command (as opposed to rendered from snapshot data or streamed). The
// Logs tab is handled separately via a live follow stream.
func (t mainTab) fetched() bool {
	return t == tabTop || t == tabInspect
}

// screenMode controls how much width the main panel occupies relative to the
// sidebar, cycled with + / _.
type screenMode int

const (
	screenNormal screenMode = iota
	screenHalf
	screenFull
	screenModeCount
)

func (s screenMode) label() string {
	switch s {
	case screenHalf:
		return "half"
	case screenFull:
		return "fullscreen"
	default:
		return "normal"
	}
}

// bufferKind tracks what the panel's text buffer (panelTitle/panelBody)
// currently holds.
type bufferKind int

const (
	bufNone   bufferKind = iota // panel renders the active tab from snapshot data
	bufTab                      // panel renders a fetched tab's buffered content
	bufOutput                   // panel renders transient command output
)

type promptKind int

const (
	promptNone promptKind = iota
	promptPullImage
	promptRunImage
	promptCreateContainer
	promptBuildImage
	promptTagImage
	promptCopy
	promptCreateMachine
	promptExportContainer
	promptExecCommand
	promptContainerCommand
	promptCustomCommand
	promptSaveImage
	promptLoadImage
	promptCreateVolume
	promptCreateNetwork
	promptRegistryLogin
	promptSetMachine
)

// pendingConfirm is a queued destructive action awaiting a y/n confirmation.
// run performs the action and returns a status message; defining it at each
// action's call site keeps confirmation execution with the feature that owns it
// rather than in a central switch.
type pendingConfirm struct {
	label string
	run   func(context.Context, Model) (string, error)
}

type Options struct {
	CustomCommands     []CustomCommand
	ConfigPath         string
	OpenConfigCommand  func(string) (*exec.Cmd, error)
	LoadConfigCommands func() ([]CustomCommand, error)
	// ReloadConfig, if set, returns a fresh Options after the config file is
	// edited so commands, theme, and gui/log settings can be reapplied without
	// a restart. It takes precedence over LoadConfigCommands.
	ReloadConfig    func() (Options, error)
	OpenLinkCommand func(string) (*exec.Cmd, error)
	StartupWarning  string

	// Appearance and behaviour (from config gui/logs/refreshIntervalMs).
	ScreenMode      string
	SidePanelWidth  float64
	Theme           string
	ActiveColor     string
	SelectedBgColor string
	LogsTail        int
	LogsSince       string
	RefreshInterval time.Duration
	// Ignore hides resources whose name contains any of these substrings.
	Ignore []string
	// LoadProject discovers and parses a Compose file (typically in the working
	// directory) so the Services panel can orchestrate a multi-container stack.
	// A missing file returns a zero Project and nil error; a parse failure
	// returns the error. It is re-invoked on each refresh so edits apply live.
	LoadProject func() (compose.Project, error)
	// LoadActivity returns the commands agents ran in sandboxes, oldest first.
	LoadActivity func() []ops.Activity
	// HostsDir is where Compose projects keep the files that let services find
	// each other by name.
	HostsDir string
	// SaveTheme remembers a theme picked in the interface.
	SaveTheme func(string) error
	// Graphics describes what the terminal can draw.
	Graphics Graphics
	// StartInYard opens the Yard first.
	StartInYard bool
}

type CustomCommand struct {
	Name   string
	Args   []string
	Attach bool
}

type Model struct {
	client Client

	width  int
	height int

	active          resourceKind
	containerCursor int
	serviceCursor   int
	imageCursor     int
	volumeCursor    int
	networkCursor   int
	machineCursor   int
	registryCursor  int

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
	statHistory      map[string][]statHistorySample
	system           containercli.SystemStatus

	tabIndex     [resourceCount]int
	bufferKind   bufferKind
	bufferTab    mainTab
	bufferKey    string
	panelTitle   string
	panelBody    string
	panelOffset  int
	stream       *logStream
	streamGen    int
	logLines     []string
	logKey       string
	logFollow    bool
	menu         *actionMenu
	bulkMenu     *bulkMenuState
	showHelp     bool
	helpOffset   int
	filter       string
	filterInput  lineInput
	filterBefore string // restored when filtering is cancelled
	filtering    bool
	prompt       promptKind
	promptInput  lineInput
	promptNote   string // validation error or completion candidates
	promptTarget string

	busy        string
	statusLine  string
	statusAt    time.Time
	err         error
	lastUpdated time.Time
	confirm     *pendingConfirm

	autoRefresh     bool
	refreshing      bool // a background refresh is in flight
	refreshCount    int
	refreshFailed   bool // m.err came from a refresh and clears on the next good one
	statsInFlight   int
	statsAt         time.Time
	loaded          bool // the first snapshot has arrived
	colorSlots      map[string]int
	reveal          bool // show secret values in the environment
	refreshInterval time.Duration
	customCommands  []CustomCommand
	configPath      string
	openConfig      func(string) (*exec.Cmd, error)
	loadConfig      func() ([]CustomCommand, error)
	reloadConfig    func() (Options, error)
	openLink        func(string) (*exec.Cmd, error)
	loadProject     func() (compose.Project, error)
	loadActivity    func() []ops.Activity
	activity        []ops.Activity
	graphics        Graphics
	job             *job // the latest long-running operation, while it runs
	jobCount        int
	hostsDir        string
	search          search
	palette         *palette
	saveTheme       func(string) error
	yard            *yard // nil unless the Yard is open
	startInYard     bool
	logsTail        int
	logsSince       string
	screenMode      screenMode
	sidePanelWidth  float64
	ignore          []string
}

type outputMsg struct {
	title   string
	body    string
	err     error
	refresh bool
}

type actionDoneMsg struct {
	message string
	err     error
}

type shellFinishedMsg struct {
	id  string
	err error
}

type followLogsFinishedMsg struct {
	id  string
	err error
}

type configEditedMsg struct {
	path string
	err  error
}

const maxStatHistorySamples = 300

type statHistorySample struct {
	at time.Time

	// Derived instantaneous values, computed from deltas against the previous
	// sample. Apple's `container stats` reports cumulative counters
	// (cpuUsageUsec, networkRx/TxBytes, blockRead/WriteBytes), so a live
	// CPU%/throughput only exists once two samples can be differenced.
	cpuPercent  float64
	hasCPU      bool
	receiveRate float64 // bytes/sec
	sendRate    float64
	hasNetwork  bool
	readRate    float64 // bytes/sec
	writeRate   float64
	hasBlock    bool

	// memoryBytes is an instantaneous gauge in the raw stat, used as-is.
	memoryBytes float64
	memoryLimit float64
	hasMemory   bool

	// Raw cumulative counters retained so the next sample can difference them.
	cpuTimeUsec  float64
	hasCPUTime   bool
	receiveTotal float64
	sendTotal    float64
	hasNetTotal  bool
	readTotal    float64
	writeTotal   float64
	hasBlkTotal  bool
}

func New(client Client) Model {
	return NewWithOptions(client, Options{})
}

func NewWithOptions(client Client, opts Options) Model {
	commands := append([]CustomCommand(nil), opts.CustomCommands...)
	statusLine := "starting"
	if strings.TrimSpace(opts.StartupWarning) != "" {
		statusLine = strings.TrimSpace(opts.StartupWarning)
	}
	applyTheme(opts.Theme, opts.ActiveColor, opts.SelectedBgColor)
	refresh := defaultRefreshInterval
	if opts.RefreshInterval > 0 {
		refresh = opts.RefreshInterval
	}
	// Load the Compose project once up front so the Services panel is populated
	// before the first refresh lands.
	var project compose.Project
	var projectErr error
	if opts.LoadProject != nil {
		project, projectErr = opts.LoadProject()
	}
	return Model{
		client:          client,
		statusLine:      statusLine,
		autoRefresh:     true,
		refreshInterval: refresh,
		project:         project,
		projectErr:      projectErr,
		loadProject:     opts.LoadProject,
		loadActivity:    opts.LoadActivity,
		graphics:        opts.Graphics,
		hostsDir:        opts.HostsDir,
		saveTheme:       opts.SaveTheme,
		startInYard:     opts.StartInYard,
		customCommands:  commands,
		configPath:      opts.ConfigPath,
		openConfig:      opts.OpenConfigCommand,
		loadConfig:      opts.LoadConfigCommands,
		reloadConfig:    opts.ReloadConfig,
		openLink:        opts.OpenLinkCommand,
		logsTail:        opts.LogsTail,
		logsSince:       opts.LogsSince,
		screenMode:      parseScreenMode(opts.ScreenMode),
		sidePanelWidth:  opts.SidePanelWidth,
		ignore:          normalizeIgnore(opts.Ignore),
	}
}

// normalizeIgnore lowercases and trims the configured ignore patterns once (and
// drops empties), so isIgnored can match without re-normalizing per render.
func normalizeIgnore(patterns []string) []string {
	out := make([]string, 0, len(patterns))
	for _, pattern := range patterns {
		if pattern = strings.ToLower(strings.TrimSpace(pattern)); pattern != "" {
			out = append(out, pattern)
		}
	}
	return out
}

// applyReloadedOptions reapplies commands, theme, and gui/log settings after
// the config file is edited in-session.
func (m *Model) applyReloadedOptions(opts Options) {
	m.customCommands = append([]CustomCommand(nil), opts.CustomCommands...)
	applyTheme(opts.Theme, opts.ActiveColor, opts.SelectedBgColor)
	m.screenMode = parseScreenMode(opts.ScreenMode)
	m.sidePanelWidth = opts.SidePanelWidth
	m.logsTail = opts.LogsTail
	m.logsSince = opts.LogsSince
	m.ignore = normalizeIgnore(opts.Ignore)
	if opts.RefreshInterval > 0 {
		m.refreshInterval = opts.RefreshInterval
	}
}

func parseScreenMode(value string) screenMode {
	switch strings.ToLower(strings.TrimSpace(value)) {
	case "half":
		return screenHalf
	case "full", "fullscreen":
		return screenFull
	default:
		return screenNormal
	}
}

func (m Model) Init() tea.Cmd {
	return tea.Batch(m.refreshCmd(), m.autoRefreshCmd(), m.statsCmd(), statsTickCmd())
}

// Update handles one message. The status line is timed here, in one place, so any
// handler can set it and trust it to fade.
func (m Model) Update(message tea.Msg) (tea.Model, tea.Cmd) {
	updated, cmd := m.update(message)
	next, ok := updated.(Model)
	if !ok {
		return updated, cmd
	}
	if next.statusLine != m.statusLine {
		next.statusAt = time.Now()
	}
	return next, cmd
}

func (m Model) update(message tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := message.(type) {
	case tea.WindowSizeMsg:
		m.width = msg.Width
		m.height = msg.Height
		return m, nil
	case snapshotMsg:
		return m.handleSnapshot(msg)
	case statsMsg:
		return m.handleStats(msg)
	case statsTickMsg:
		return m.handleStatsTick()
	case jobMsg:
		return m.handleJob(msg)
	case yardTickMsg:
		return m.handleYardTick(time.Time(msg))
	case outputMsg:
		m.busy = ""
		m.err = msg.err
		if msg.err != nil {
			m.statusLine = msg.err.Error()
			return m, nil
		}
		m.bufferKind = bufOutput
		m.panelTitle = msg.title
		m.panelBody = msg.body
		m.panelOffset = 0
		m.statusLine = "loaded " + strings.ToLower(msg.title)
		if msg.refresh {
			m.busy = "refreshing"
			return m, m.refreshCmd()
		}
		return m, nil
	case tabFetchedMsg:
		return m.handleTabFetched(msg)
	case logStreamMsg:
		return m.handleLogStream(msg)
	case actionDoneMsg:
		m.confirm = nil
		m.err = msg.err
		if msg.err != nil {
			// Keep any cached tab content visible and recover the active fetched
			// tab / log stream rather than stranding it on "Loading…".
			m.busy = ""
			m.statusLine = msg.err.Error()
			cmd := m.ensureMainPanelCmd()
			return m, cmd
		}
		m.busy = "refreshing"
		m.bufferKind = bufNone
		m.panelOffset = 0
		m.statusLine = msg.message
		return m, m.refreshWithActiveTab(nil)
	case shellFinishedMsg:
		m.busy = ""
		m.err = msg.err
		if msg.err != nil {
			m.statusLine = msg.err.Error()
			return m, nil
		}
		m.statusLine = "shell exited " + msg.id
		return m, m.refreshCmd()
	case followLogsFinishedMsg:
		m.busy = ""
		m.err = msg.err
		if msg.err != nil {
			m.statusLine = msg.err.Error()
			return m, nil
		}
		m.statusLine = "log follow exited " + msg.id
		return m, m.refreshCmd()
	case configEditedMsg:
		m.busy = ""
		m.err = msg.err
		if msg.err != nil {
			m.statusLine = msg.err.Error()
			return m, nil
		}
		if m.reloadConfig != nil {
			opts, err := m.reloadConfig()
			if err != nil {
				m.err = err
				m.statusLine = "config reload failed: " + err.Error()
				return m, nil
			}
			m.applyReloadedOptions(opts)
		} else if m.loadConfig != nil {
			commands, err := m.loadConfig()
			if err != nil {
				m.err = err
				m.statusLine = "config reload failed: " + err.Error()
				return m, nil
			}
			m.customCommands = append([]CustomCommand(nil), commands...)
		}
		m.statusLine = "edited config " + msg.path
		return m, nil
	case autoRefreshMsg:
		return m.handleAutoRefresh()
	case tea.MouseMsg:
		return m.handleMouse(msg)
	case tea.KeyMsg:
		return m.handleKey(msg)
	}
	return m, nil
}

func (m *Model) setActiveVisibleIndex(index int) bool {
	switch m.active {
	case resourceContainers:
		if index < 0 || index >= len(m.filteredContainerIndexes()) {
			return false
		}
		m.containerCursor = index
	case resourceServices:
		if index < 0 || index >= len(m.filteredServiceIndexes()) {
			return false
		}
		m.serviceCursor = index
	case resourceImages:
		if index < 0 || index >= len(m.filteredImageIndexes()) {
			return false
		}
		m.imageCursor = index
	case resourceBuilder:
		return index == 0 && m.builderMatchesFilter()
	case resourceVolumes:
		if index < 0 || index >= len(m.filteredVolumeIndexes()) {
			return false
		}
		m.volumeCursor = index
	case resourceNetworks:
		if index < 0 || index >= len(m.filteredNetworkIndexes()) {
			return false
		}
		m.networkCursor = index
	case resourceMachines:
		if index < 0 || index >= len(m.filteredMachineIndexes()) {
			return false
		}
		m.machineCursor = index
	case resourceRegistries:
		if index < 0 || index >= len(m.filteredRegistryIndexes()) {
			return false
		}
		m.registryCursor = index
	case resourceSystem:
		return index == 0 && m.systemMatchesFilter()
	default:
		return false
	}
	return true
}

func (m Model) handleKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	key := msg.String()
	if m.menu != nil {
		return m.handleMenuKey(msg)
	}
	if m.bulkMenu != nil {
		return m.handleBulkMenuKey(msg)
	}
	if m.showHelp {
		return m.handleHelpKey(msg)
	}
	if m.confirm != nil {
		return m.handleConfirmKey(key)
	}
	if m.prompt != promptNone {
		return m.handlePromptKey(msg)
	}
	if m.filtering {
		return m.handleFilterKey(msg)
	}
	if m.palette != nil {
		return m.handlePaletteKey(msg)
	}
	if m.yard != nil {
		return m.handleYardKey(msg)
	}
	if m.search.typing {
		return m.handleSearchKey(msg)
	}

	switch key {
	case "ctrl+p":
		return m.openPalette()
	case "ctrl+f":
		return m.startSearch()
	case "y":
		return m.openYard()
	case "ctrl+c", "q":
		m.stopStream()
		return m, tea.Quit
	case "/":
		return m.startFiltering(), nil
	case "esc":
		if m.search.query != "" {
			m.search = search{}
			return m, nil
		}
		if m.bufferKind == bufOutput {
			m.bufferKind = bufNone
			m.panelOffset = 0
			if m.job != nil && m.job.follow {
				m.job.cancel()
				m.busy = ""
			}
			cmd := m.ensureMainPanelCmd()
			return m, cmd
		}
		if m.filter != "" {
			m.filter = ""
			m.filterInput = lineInput{}
			m.clampCursors()
			m.resetPanel()
			m.statusLine = "filter cleared"
			cmd := m.ensureMainPanelCmd()
			return m, cmd
		}
		return m, nil
	}
	if keyRune(msg) == "/" {
		return m.startFiltering(), nil
	}

	if m.job != nil && key == "x" && m.bufferKind == bufOutput && m.panelTitle == m.job.title {
		m.job.cancel()
		m.busy = "stopping"
		return m, nil
	}

	if m.search.query != "" && (key == "n" || key == "N") {
		direction := map[string]int{"n": -1, "N": 1}[key]
		m.stepMatch(direction)
		return m, nil
	}

	// The Services pane owns a handful of keys (lifecycle, up/down, recreate);
	// delegate to its handler first and let everything else fall through to the
	// global keys below.
	if m.active == resourceServices {
		if model, cmd, handled := m.handleServiceKey(key); handled {
			return model, cmd
		}
	}

	switch key {
	case "?":
		m.showHelp = true
		m.helpOffset = 0
		return m, nil
	case " ", "space":
		return m.openActionMenu()
	case "B":
		return m.openBulkMenu()
	case ":":
		return m.startContainerCommandPrompt(), nil
	case ";":
		return m.startCustomCommandPrompt()
	case "tab", "right":
		m.stepSection(1)
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "shift+tab", "left", "h":
		m.stepSection(-1)
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "1", "2", "3", "4", "5", "6", "7", "8", "9":
		m.goToResource(resourceKind(key[0] - '1'))
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "[":
		cmd := m.cycleTab(-1)
		return m, cmd
	case "]":
		cmd := m.cycleTab(1)
		return m, cmd
	case "+", "=":
		m.screenMode = (m.screenMode + 1) % screenModeCount
		m.statusLine = "screen: " + m.screenMode.label()
		return m, nil
	case "_", "-":
		m.screenMode = (m.screenMode - 1 + screenModeCount) % screenModeCount
		m.statusLine = "screen: " + m.screenMode.label()
		return m, nil
	case "r":
		m.busy = "refreshing"
		m.statusLine = "refreshing"
		return m, m.refreshWithActiveTab(nil)
	case "ctrl+r":
		return m.restartSelected()
	case "u":
		m.autoRefresh = !m.autoRefresh
		if m.autoRefresh {
			m.statusLine = "live updates on"
			return m, m.autoRefreshCmd()
		}
		m.statusLine = "live updates paused"
		return m, nil
	case "v":
		m.reveal = !m.reveal
		return m, nil
	case "o":
		return m.openConfigSelected()
	case "up", "k":
		m.moveSelection(-1)
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "down", "j":
		m.moveSelection(1)
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "home":
		m.panelOffset = 0
		m.logFollow = false
		return m, nil
	case "end":
		m.panelOffset = m.maxPanelOffset()
		m.logFollow = true
		return m, nil
	case "pgup":
		m.scrollPanel(-m.panelPageSize())
		return m, nil
	case "pgdown":
		m.scrollPanel(m.panelPageSize())
		return m, nil
	case "enter", "i":
		return m.inspectSelected()
	case "a":
		return m.startPullPrompt(), nil
	case "b":
		return m.startBuildPrompt(), nil
	case "R":
		return m.startRunPrompt()
	case "N":
		return m.startCreateContainerPrompt()
	case "t":
		return m.startTagPrompt()
	case "P":
		return m.pushSelectedImage()
	case "O":
		return m.startSaveImagePrompt()
	case "L":
		return m.startLoadImagePrompt()
	case "g":
		return m.startRegistryLoginPrompt()
	case "c":
		return m.startCopyPrompt()
	case "C":
		return m.startCreateResourcePrompt()
	case "E":
		return m.startExportPrompt()
	case "M":
		return m.startCreateMachinePrompt()
	case "m":
		return m.startSetMachinePrompt()
	case "S":
		return m.setDefaultMachine()
	case "l":
		return m.logsSelected()
	case "f":
		return m.followLogsSelected()
	case "ctrl+b":
		return m.bootLogsSelected()
	case "e":
		return m.shellSelected()
	case "w":
		return m.openInBrowser()
	case "X":
		return m.startExecPrompt()
	case "s":
		if m.active == resourceSystem {
			return m.startSystem()
		}
		if m.active == resourceBuilder {
			return m.startBuilder()
		}
		return m.lifecycleSelected("starting", "started", func(ctx context.Context, id string) error {
			return m.client.Start(ctx, id)
		})
	case "x":
		if m.active == resourceSystem {
			m.confirm = &pendingConfirm{label: "Stop all container services?", run: func(ctx context.Context, m Model) (string, error) {
				return "stopped container services", m.client.StopSystem(ctx)
			}}
			return m, nil
		}
		if m.active == resourceBuilder {
			return m.stopBuilder()
		}
		return m.lifecycleSelected("stopping", "stopped", func(ctx context.Context, id string) error {
			return m.client.Stop(ctx, id)
		})
	case "K":
		return m.lifecycleSelected("killing", "killed", func(ctx context.Context, id string) error {
			return m.client.Kill(ctx, id)
		})
	case "d":
		m.prepareDelete()
		return m, nil
	case "p":
		switch m.active {
		case resourceContainers:
			m.confirm = &pendingConfirm{label: "Prune stopped containers?", run: func(ctx context.Context, m Model) (string, error) {
				return "pruned stopped containers", m.client.PruneContainers(ctx)
			}}
		case resourceImages:
			m.confirm = &pendingConfirm{label: "Prune unused images?", run: func(ctx context.Context, m Model) (string, error) {
				return "pruned unused images", m.client.PruneImages(ctx, false)
			}}
		case resourceVolumes:
			m.confirm = &pendingConfirm{label: "Prune unused volumes?", run: func(ctx context.Context, m Model) (string, error) {
				return "pruned unused volumes", m.client.PruneVolumes(ctx)
			}}
		case resourceNetworks:
			m.confirm = &pendingConfirm{label: "Prune unused networks?", run: func(ctx context.Context, m Model) (string, error) {
				return "pruned unused networks", m.client.PruneNetworks(ctx)
			}}
		}
		return m, nil
	}
	return m, nil
}

// bootLogsSelected shows the VM boot logs for the selected container or
// machine in the output buffer — an Apple-specific diagnostic since each
// container/machine boots its own lightweight VM.
func (m Model) bootLogsSelected() (tea.Model, tea.Cmd) {
	lines := m.logTail()
	switch m.active {
	case resourceContainers:
		container, ok := m.selectedContainer()
		if !ok {
			return m, nil
		}
		id := container.Name()
		m.busy = "loading boot logs for " + id
		m.statusLine = m.busy
		return m, m.containerBootLogsCmd(id, lines)
	case resourceServices:
		service, ok := m.selectedService()
		if !ok {
			return m, nil
		}
		container, ok := m.serviceContainer(service)
		if !ok {
			m.statusLine = service.Name + " has no container yet — press u to bring it up"
			return m, nil
		}
		id := container.Name()
		m.busy = "loading boot logs for " + id
		m.statusLine = m.busy
		return m, m.containerBootLogsCmd(id, lines)
	case resourceMachines:
		machine, ok := m.selectedMachine()
		if !ok {
			return m, nil
		}
		id := machine.Name()
		m.busy = "loading boot logs for " + id
		m.statusLine = m.busy
		return m, func() tea.Msg {
			body, err := m.client.MachineBootLogs(context.Background(), id, lines)
			if strings.TrimSpace(body) == "" && err == nil {
				body = "No boot log output."
			}
			return outputMsg{title: "Boot logs " + id, body: body, err: err}
		}
	}
	return m, nil
}

// containerBootLogsCmd fetches a container's VM boot logs into the output buffer.
func (m Model) containerBootLogsCmd(id string, lines int) tea.Cmd {
	return func() tea.Msg {
		body, err := m.client.BootLogs(context.Background(), id, lines)
		if strings.TrimSpace(body) == "" && err == nil {
			body = "No boot log output."
		}
		return outputMsg{title: "Boot logs " + id, body: body, err: err}
	}
}

func (m Model) handleConfirmKey(key string) (tea.Model, tea.Cmd) {
	switch key {
	case "y", "Y", "enter":
		cmd := m.confirmCmd(*m.confirm)
		m.busy = "running"
		m.statusLine = "running action"
		return m, cmd
	case "n", "N", "esc", "q":
		m.confirm = nil
		m.statusLine = "cancelled"
		return m, nil
	}
	return m, nil
}

// inspectSelected jumps the main panel to the Inspect tab (falling back to the
// Config tab for resources without a dedicated inspect command).
func (m Model) inspectSelected() (tea.Model, tea.Cmd) {
	cmd := m.activateTab(tabInspect)
	return m, cmd
}

// logsSelected jumps the main panel to the Logs tab when the resource supports
// it.
func (m Model) logsSelected() (tea.Model, tea.Cmd) {
	if !hasTab(m.active, tabLogs) {
		m.statusLine = "no logs for " + resourceLabel(m.active)
		return m, nil
	}
	cmd := m.activateTab(tabLogs)
	return m, cmd
}

func (m Model) followLogsSelected() (tea.Model, tea.Cmd) {
	id, cmd, err := m.followLogsCommandForSelection()
	if err != nil {
		m.err = err
		m.statusLine = err.Error()
		return m, nil
	}
	if cmd == nil {
		return m, nil
	}
	m.busy = "following logs " + id
	m.statusLine = "following logs " + id
	return m, tea.ExecProcess(cmd, func(err error) tea.Msg {
		return followLogsFinishedMsg{id: id, err: err}
	})
}

func (m Model) followLogsCommandForSelection() (string, *exec.Cmd, error) {
	switch m.active {
	case resourceContainers:
		container, ok := m.selectedContainer()
		if !ok {
			return "", nil, nil
		}
		id := container.Name()
		cmd, err := m.client.FollowLogsCommand(id, 200)
		return id, cmd, err
	case resourceServices:
		service, ok := m.selectedService()
		if !ok {
			return "", nil, nil
		}
		container, ok := m.serviceContainer(service)
		if !ok {
			return "", nil, nil
		}
		id := container.Name()
		cmd, err := m.client.FollowLogsCommand(id, 200)
		return id, cmd, err
	case resourceMachines:
		machine, ok := m.selectedMachine()
		if !ok {
			return "", nil, nil
		}
		id := machine.Name()
		cmd, err := m.client.FollowMachineLogsCommand(id, 200)
		return id, cmd, err
	case resourceSystem:
		if !m.systemMatchesFilter() {
			return "", nil, nil
		}
		cmd, err := m.client.FollowSystemLogsCommand("5m")
		return "system", cmd, err
	default:
		return "", nil, nil
	}
}

func (m Model) shellSelected() (tea.Model, tea.Cmd) {
	if m.active == resourceMachines {
		return m.machineShellSelected()
	}
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	if container.State() != "running" {
		m.statusLine = "start " + container.Name() + " before opening a shell"
		return m, nil
	}
	return m.shellForContainer(container.Name())
}

// shellForContainer opens an interactive /bin/sh in the named container,
// suspending the TUI until the shell exits. Shared by container and service shells.
func (m Model) shellForContainer(id string) (tea.Model, tea.Cmd) {
	cmd, err := m.client.ShellCommand(id, "/bin/sh")
	if err != nil {
		m.err = err
		m.statusLine = err.Error()
		return m, nil
	}
	m.busy = "shell " + id
	m.statusLine = "opening shell " + id
	return m, tea.ExecProcess(cmd, func(err error) tea.Msg {
		return shellFinishedMsg{id: id, err: err}
	})
}

// openInBrowser opens the selected container's first published port in the
// system browser (fire-and-forget, without suspending the TUI).
func (m Model) openInBrowser() (tea.Model, tea.Cmd) {
	if m.active != resourceContainers {
		return m, nil
	}
	if m.openLink == nil {
		m.statusLine = "open-in-browser unavailable"
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	url, ok := container.FirstPublishedURL()
	if !ok {
		m.statusLine = "no published ports for " + container.Name()
		return m, nil
	}
	openLink := m.openLink
	m.statusLine = "opening " + url
	return m, func() tea.Msg {
		cmd, err := openLink(url)
		if err == nil && cmd != nil {
			err = cmd.Start()
		}
		return actionDoneMsg{message: "opened " + url, err: err}
	}
}

func (m Model) machineShellSelected() (tea.Model, tea.Cmd) {
	machine, ok := m.selectedMachine()
	if !ok {
		return m, nil
	}
	id := machine.Name()
	cmd, err := m.client.MachineShellCommand(id)
	if err != nil {
		m.err = err
		m.statusLine = err.Error()
		return m, nil
	}
	m.busy = "machine shell " + id
	m.statusLine = "opening machine shell " + id
	return m, tea.ExecProcess(cmd, func(err error) tea.Msg {
		return shellFinishedMsg{id: id, err: err}
	})
}

func (m Model) openConfigSelected() (tea.Model, tea.Cmd) {
	if m.openConfig == nil {
		m.statusLine = "config editor unavailable"
		return m, nil
	}
	if strings.TrimSpace(m.configPath) == "" {
		m.statusLine = "config path unavailable"
		return m, nil
	}
	cmd, err := m.openConfig(m.configPath)
	if err != nil {
		m.err = err
		m.statusLine = err.Error()
		return m, nil
	}
	m.busy = "editing config"
	m.statusLine = "editing config"
	path := m.configPath
	return m, tea.ExecProcess(cmd, func(err error) tea.Msg {
		return configEditedMsg{path: path, err: err}
	})
}

func (m Model) restartSelected() (tea.Model, tea.Cmd) {
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	id := container.Name()
	if container.State() != "running" {
		m.statusLine = "start " + id + " before restarting"
		return m, nil
	}
	m.busy = "restarting"
	m.statusLine = "restarting " + id
	return m, func() tea.Msg {
		err := m.client.Restart(context.Background(), id)
		return actionDoneMsg{message: "restarted " + id, err: err}
	}
}

func (m Model) pushSelectedImage() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	image, ok := m.selectedImage()
	if !ok {
		return m, nil
	}
	reference := strings.TrimSpace(image.Name())
	if reference == "" {
		m.statusLine = "push cancelled"
		return m, nil
	}
	return m.startJob("Push "+reference, "pushing "+reference, func(ctx context.Context, emit func(string)) error {
		return m.client.Stream(ctx, []string{"image", "push", "--progress", "plain", reference}, emit)
	})
}

func (m Model) setDefaultMachine() (tea.Model, tea.Cmd) {
	if m.active != resourceMachines {
		return m, nil
	}
	machine, ok := m.selectedMachine()
	if !ok {
		return m, nil
	}
	id := machine.Name()
	if strings.TrimSpace(id) == "" {
		m.statusLine = "set default cancelled"
		return m, nil
	}
	m.busy = "setting default machine"
	m.statusLine = "setting default machine " + id
	return m, func() tea.Msg {
		err := m.client.SetDefaultMachine(context.Background(), id)
		return actionDoneMsg{message: "set default machine " + id, err: err}
	}
}

func (m Model) startBuilder() (tea.Model, tea.Cmd) {
	if m.active != resourceBuilder {
		return m, nil
	}
	m.busy = "starting builder"
	m.statusLine = "starting builder"
	return m, func() tea.Msg {
		err := m.client.StartBuilder(context.Background())
		return actionDoneMsg{message: "started builder", err: err}
	}
}

func (m Model) stopBuilder() (tea.Model, tea.Cmd) {
	if m.active != resourceBuilder {
		return m, nil
	}
	if !m.builder.Present {
		m.statusLine = "builder is not present"
		return m, nil
	}
	m.busy = "stopping builder"
	m.statusLine = "stopping builder"
	return m, func() tea.Msg {
		err := m.client.StopBuilder(context.Background())
		return actionDoneMsg{message: "stopped builder", err: err}
	}
}

func (m Model) startSystem() (tea.Model, tea.Cmd) {
	if m.active != resourceSystem {
		return m, nil
	}
	m.busy = "starting system"
	m.statusLine = "starting container services"
	return m, func() tea.Msg {
		err := m.client.StartSystem(context.Background())
		return actionDoneMsg{message: "started container services", err: err}
	}
}

func (m Model) lifecycleSelected(busy string, done string, action func(context.Context, string) error) (tea.Model, tea.Cmd) {
	if m.active == resourceMachines && busy == "stopping" {
		machine, ok := m.selectedMachine()
		if !ok {
			return m, nil
		}
		id := machine.Name()
		m.busy = busy
		m.statusLine = busy + " " + id
		return m, func() tea.Msg {
			err := m.client.StopMachine(context.Background(), id)
			return actionDoneMsg{message: "stopped machine " + id, err: err}
		}
	}
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	id := container.Name()
	m.busy = busy
	m.statusLine = busy + " " + id
	return m, func() tea.Msg {
		err := action(context.Background(), id)
		return actionDoneMsg{message: done + " " + id, err: err}
	}
}

func (m *Model) prepareDelete() {
	switch m.active {
	case resourceContainers:
		container, ok := m.selectedContainer()
		if ok {
			id := container.Name()
			m.confirm = &pendingConfirm{label: "Delete container " + id + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted container " + id, m.client.DeleteContainer(ctx, id, false)
			}}
		}
	case resourceImages:
		image, ok := m.selectedImage()
		if ok {
			name := image.Name()
			m.confirm = &pendingConfirm{label: "Delete image " + name + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted image " + name, m.client.DeleteImage(ctx, name, false)
			}}
		}
	case resourceBuilder:
		if m.builder.Present {
			m.confirm = &pendingConfirm{label: "Delete builder?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted builder", m.client.DeleteBuilder(ctx, false)
			}}
		} else {
			m.statusLine = "builder is not present"
		}
	case resourceVolumes:
		volume, ok := m.selectedVolume()
		if ok {
			name := volume.Name()
			m.confirm = &pendingConfirm{label: "Delete volume " + name + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted volume " + name, m.client.DeleteVolume(ctx, name)
			}}
		}
	case resourceNetworks:
		network, ok := m.selectedNetwork()
		if ok {
			name := network.Name()
			m.confirm = &pendingConfirm{label: "Delete network " + name + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted network " + name, m.client.DeleteNetwork(ctx, name)
			}}
		}
	case resourceMachines:
		machine, ok := m.selectedMachine()
		if ok {
			id := machine.Name()
			m.confirm = &pendingConfirm{label: "Delete machine " + id + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "deleted machine " + id, m.client.DeleteMachine(ctx, id)
			}}
		}
	case resourceRegistries:
		registry, ok := m.selectedRegistry()
		if ok {
			name := registry.Name()
			m.confirm = &pendingConfirm{label: "Log out from registry " + name + "?", run: func(ctx context.Context, m Model) (string, error) {
				return "logged out registry " + name, m.client.LogoutRegistry(ctx, name)
			}}
		}
	}
}

// confirmCmd runs a confirmed action's closure against the current model. Each
// action defines its own execution where it is created, so this dispatcher has
// no per-action knowledge.
func (m Model) confirmCmd(confirm pendingConfirm) tea.Cmd {
	run := confirm.run
	model := m
	return func() tea.Msg {
		if run == nil {
			return actionDoneMsg{err: errors.New("no action to confirm")}
		}
		message, err := run(context.Background(), model)
		return actionDoneMsg{message: message, err: err}
	}
}

func (m *Model) goToResource(kind resourceKind) {
	if kind < 0 || kind >= resourceCount {
		return
	}
	m.active = kind
	m.clampCursors()
	m.resetPanel()
}

// stepSection moves to the next or previous section as drawn, top to bottom.
func (m *Model) stepSection(delta int) {
	order := m.buildSidebar(40, 100).order
	for i, kind := range order {
		if kind == m.active {
			m.goToResource(order[(i+delta+len(order))%len(order)])
			return
		}
	}
}

func (m *Model) moveSelection(delta int) {
	switch m.active {
	case resourceContainers:
		m.containerCursor += delta
	case resourceServices:
		m.serviceCursor += delta
	case resourceImages:
		m.imageCursor += delta
	case resourceVolumes:
		m.volumeCursor += delta
	case resourceNetworks:
		m.networkCursor += delta
	case resourceMachines:
		m.machineCursor += delta
	case resourceRegistries:
		m.registryCursor += delta
	}
	m.clampCursors()
	m.resetPanel()
}

func (m *Model) clampCursors() {
	m.containerCursor = clamp(m.containerCursor, 0, len(m.filteredContainerIndexes())-1)
	m.serviceCursor = clamp(m.serviceCursor, 0, len(m.filteredServiceIndexes())-1)
	m.imageCursor = clamp(m.imageCursor, 0, len(m.filteredImageIndexes())-1)
	m.volumeCursor = clamp(m.volumeCursor, 0, len(m.filteredVolumeIndexes())-1)
	m.networkCursor = clamp(m.networkCursor, 0, len(m.filteredNetworkIndexes())-1)
	m.machineCursor = clamp(m.machineCursor, 0, len(m.filteredMachineIndexes())-1)
	m.registryCursor = clamp(m.registryCursor, 0, len(m.filteredRegistryIndexes())-1)
}

func (m *Model) resetPanel() {
	m.bufferKind = bufNone
	m.panelTitle = ""
	m.panelBody = ""
	m.panelOffset = 0
	m.clampActiveTab()
}

func (m *Model) scrollPanel(delta int) {
	m.panelOffset += delta
	m.clampPanelOffset()
	// On the Logs tab, manual scrolling away from the bottom detaches autoscroll;
	// scrolling back to the bottom re-enables it.
	m.logFollow = m.panelOffset >= m.maxPanelOffset()
}

func (m Model) selectedContainer() (containercli.Container, bool) {
	indexes := m.filteredContainerIndexes()
	if len(indexes) == 0 || m.containerCursor < 0 || m.containerCursor >= len(indexes) {
		return containercli.Container{}, false
	}
	return m.containers[indexes[m.containerCursor]], true
}

func (m Model) selectedImage() (containercli.Image, bool) {
	indexes := m.filteredImageIndexes()
	if len(indexes) == 0 || m.imageCursor < 0 || m.imageCursor >= len(indexes) {
		return containercli.Image{}, false
	}
	return m.images[indexes[m.imageCursor]], true
}

func (m Model) selectedVolume() (containercli.Volume, bool) {
	indexes := m.filteredVolumeIndexes()
	if len(indexes) == 0 || m.volumeCursor < 0 || m.volumeCursor >= len(indexes) {
		return containercli.Volume{}, false
	}
	return m.volumes[indexes[m.volumeCursor]], true
}

func (m Model) selectedNetwork() (containercli.NetworkResource, bool) {
	indexes := m.filteredNetworkIndexes()
	if len(indexes) == 0 || m.networkCursor < 0 || m.networkCursor >= len(indexes) {
		return containercli.NetworkResource{}, false
	}
	return m.networks[indexes[m.networkCursor]], true
}

func (m Model) selectedMachine() (containercli.Machine, bool) {
	indexes := m.filteredMachineIndexes()
	if len(indexes) == 0 || m.machineCursor < 0 || m.machineCursor >= len(indexes) {
		return containercli.Machine{}, false
	}
	return m.machines[indexes[m.machineCursor]], true
}

func (m Model) selectedRegistry() (containercli.RegistryLogin, bool) {
	indexes := m.filteredRegistryIndexes()
	if len(indexes) == 0 || m.registryCursor < 0 || m.registryCursor >= len(indexes) {
		return containercli.RegistryLogin{}, false
	}
	return m.registries[indexes[m.registryCursor]], true
}

func joinErrors(errs []error) error {
	filtered := make([]string, 0, len(errs))
	for _, err := range errs {
		if err != nil {
			filtered = append(filtered, err.Error())
		}
	}
	if len(filtered) == 0 {
		return nil
	}
	return errors.New(strings.Join(filtered, "; "))
}

func clamp(value int, min int, max int) int {
	if max < min {
		return min
	}
	if value < min {
		return min
	}
	if value > max {
		return max
	}
	return value
}

func (m Model) customCommandChoices() string {
	if len(m.customCommands) == 0 {
		return "none configured"
	}
	choices := make([]string, 0, len(m.customCommands))
	for idx, command := range m.customCommands {
		choices = append(choices, fmt.Sprintf("%d=%s", idx+1, command.Name))
	}
	return strings.Join(choices, ", ")
}

func (m Model) customCommandByInput(input string) (CustomCommand, bool) {
	query := strings.ToLower(strings.TrimSpace(input))
	if query == "" {
		return CustomCommand{}, false
	}
	if number, err := strconv.Atoi(query); err == nil {
		index := number - 1
		if index >= 0 && index < len(m.customCommands) {
			return m.customCommands[index], true
		}
		return CustomCommand{}, false
	}

	for _, command := range m.customCommands {
		if strings.ToLower(command.Name) == query {
			return command, true
		}
	}

	var match CustomCommand
	matches := 0
	for _, command := range m.customCommands {
		if strings.Contains(strings.ToLower(command.Name), query) {
			match = command
			matches++
		}
	}
	return match, matches == 1
}

func (m Model) expandCustomCommandArgs(args []string) ([]string, string, bool) {
	values := m.customCommandPlaceholderValues()
	out := make([]string, len(args))
	for idx, arg := range args {
		expanded := arg
		for _, entry := range customCommandPlaceholders() {
			placeholder := entry.placeholder
			value := values[placeholder]
			if strings.Contains(expanded, placeholder) {
				if value == "" {
					return nil, entry.label, false
				}
				expanded = strings.ReplaceAll(expanded, placeholder, value)
			}
		}
		out[idx] = expanded
	}
	return out, "", true
}

func (m Model) customCommandPlaceholderValues() map[string]string {
	values := map[string]string{
		"{container}": "",
		"{image}":     "",
		"{volume}":    "",
		"{network}":   "",
		"{machine}":   "",
		"{registry}":  "",
		"{resource}":  "",
	}
	if container, ok := m.selectedContainer(); ok {
		values["{container}"] = container.Name()
	}
	if image, ok := m.selectedImage(); ok {
		values["{image}"] = image.Name()
	}
	if volume, ok := m.selectedVolume(); ok {
		values["{volume}"] = volume.Name()
	}
	if network, ok := m.selectedNetwork(); ok {
		values["{network}"] = network.Name()
	}
	if machine, ok := m.selectedMachine(); ok {
		values["{machine}"] = machine.Name()
	}
	if registry, ok := m.selectedRegistry(); ok {
		values["{registry}"] = registry.Name()
	}
	if resource := m.selectedResourceName(); resource != "" {
		values["{resource}"] = resource
	}
	return values
}

func (m Model) selectedResourceName() string {
	switch m.active {
	case resourceContainers:
		if container, ok := m.selectedContainer(); ok {
			return container.Name()
		}
	case resourceServices:
		if service, ok := m.selectedService(); ok {
			// Prefer the backing container name so {resource}/{container}
			// placeholders target something runnable.
			if container, ok := m.serviceContainer(service); ok {
				return container.Name()
			}
			return m.project.ContainerNameFor(service)
		}
	case resourceImages:
		if image, ok := m.selectedImage(); ok {
			return image.Name()
		}
	case resourceBuilder:
		if m.builderMatchesFilter() {
			return m.builder.Name()
		}
	case resourceVolumes:
		if volume, ok := m.selectedVolume(); ok {
			return volume.Name()
		}
	case resourceNetworks:
		if network, ok := m.selectedNetwork(); ok {
			return network.Name()
		}
	case resourceMachines:
		if machine, ok := m.selectedMachine(); ok {
			return machine.Name()
		}
	case resourceRegistries:
		if registry, ok := m.selectedRegistry(); ok {
			return registry.Name()
		}
	case resourceSystem:
		if m.systemMatchesFilter() {
			return "system"
		}
	}
	return ""
}

func customCommandPlaceholders() []struct {
	placeholder string
	label       string
} {
	return []struct {
		placeholder string
		label       string
	}{
		{"{container}", "container"},
		{"{image}", "image"},
		{"{volume}", "volume"},
		{"{network}", "network"},
		{"{machine}", "machine"},
		{"{registry}", "registry"},
		{"{resource}", "resource"},
	}
}

// minDerivationInterval is the smallest sample gap that yields a meaningful
// rate. Two refreshes close together (e.g. an auto-refresh immediately followed
// by a manual `r`) land a few milliseconds apart, and dividing a counter delta
// by that tiny interval would spike CPU%/throughput with pure timing noise.
const minDerivationInterval = 500 * time.Millisecond

type jsonNumber interface {
	Float64() (float64, error)
}

func (m Model) filteredContainerIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.containers))
	for idx, container := range m.containers {
		if m.isIgnored(container.Name(), container.ImageName()) {
			continue
		}
		if filter == "" || matchFields(filter, container.Name(), container.State(), container.ImageName(), container.Ports(), container.Platform()) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredImageIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.images))
	for idx, image := range m.images {
		if m.isIgnored(image.Name()) {
			continue
		}
		if filter == "" || matchFields(filter, image.Name(), image.Digest(), image.Platforms(), image.Size()) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredBuilderCount() int {
	if m.builderMatchesFilter() {
		return 1
	}
	return 0
}

func (m Model) builderMatchesFilter() bool {
	filter := activeFilter(m.filter)
	return filter == "" || matchFields(filter, "builder", m.builder.Name(), m.builder.State(), m.builder.CPUs(), m.builder.Memory())
}

func (m Model) filteredVolumeIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.volumes))
	for idx, volume := range m.volumes {
		if m.isIgnored(volume.Name()) {
			continue
		}
		if filter == "" || matchFields(filter, volume.Name(), volume.Configuration.Driver, volume.Configuration.Format, volume.Configuration.Source, volume.Size()) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredNetworkIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.networks))
	for idx, network := range m.networks {
		if m.isIgnored(network.Name()) {
			continue
		}
		if filter == "" || matchFields(filter, network.Name(), network.Configuration.Mode, network.Configuration.Plugin, network.Status.IPv4Gateway, network.Status.IPv4Subnet, network.Status.IPv6Subnet) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredMachineIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.machines))
	for idx, machine := range m.machines {
		if m.isIgnored(machine.Name()) {
			continue
		}
		if filter == "" || matchFields(filter, machine.Name(), machine.State(), machine.Image(), machine.CPUs(), machine.Memory()) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredRegistryIndexes() []int {
	filter := activeFilter(m.filter)
	indexes := make([]int, 0, len(m.registries))
	for idx, registry := range m.registries {
		if m.isIgnored(registry.Name()) {
			continue
		}
		if filter == "" || matchFields(filter, registry.Name(), registry.User(), registry.RegistryScheme()) {
			indexes = append(indexes, idx)
		}
	}
	return indexes
}

func (m Model) filteredSystemCount() int {
	if m.systemMatchesFilter() {
		return 1
	}
	return 0
}

func (m Model) systemMatchesFilter() bool {
	filter := activeFilter(m.filter)
	versionFields := make([]string, 0, len(m.systemVersions)*3)
	for _, version := range m.systemVersions {
		versionFields = append(versionFields, version.AppName, version.Version, version.BuildType)
	}
	fields := []string{
		"system",
		m.system.Status,
		m.system.APIServerAppName,
		m.system.APIServerVersion,
		m.system.AppRoot,
		m.system.InstallRoot,
		m.systemUsage.TotalSize(),
		m.systemUsage.TotalReclaimable(),
	}
	fields = append(fields, versionFields...)
	return filter == "" || matchFields(filter, fields...)
}

func activeFilter(value string) string {
	return strings.ToLower(strings.TrimSpace(value))
}

func matchFields(filter string, fields ...string) bool {
	for _, field := range fields {
		if strings.Contains(strings.ToLower(field), filter) {
			return true
		}
	}
	return false
}

// isIgnored reports whether any of a resource's fields contains a configured
// `ignore` substring, hiding noisy resources from every list (lazydocker's
// `ignore`). Patterns are pre-normalized (lowercased, trimmed) by
// normalizeIgnore, so only each field is lowercased here.
func (m Model) isIgnored(fields ...string) bool {
	if len(m.ignore) == 0 {
		return false
	}
	for _, field := range fields {
		field = strings.ToLower(field)
		for _, pattern := range m.ignore {
			if strings.Contains(field, pattern) {
				return true
			}
		}
	}
	return false
}

func effectiveNow(value time.Time) time.Time {
	if value.IsZero() {
		return time.Now()
	}
	return value
}

func emptyDash(value string) string {
	if strings.TrimSpace(value) == "" {
		return "-"
	}
	return value
}
