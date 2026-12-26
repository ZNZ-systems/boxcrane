package tui

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

func (m Model) startPullPrompt() Model {
	m.prompt = promptPullImage
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "pull image"
	return m
}

func (m Model) startRunPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	image, ok := m.selectedImage()
	if !ok {
		return m, nil
	}
	m.prompt = promptRunImage
	m.promptInput = lineInput{}
	m.promptTarget = image.Name()
	m.statusLine = "run image " + image.Name()
	return m, nil
}

func (m Model) startCreateContainerPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	image, ok := m.selectedImage()
	if !ok {
		return m, nil
	}
	m.prompt = promptCreateContainer
	m.promptInput = lineInput{}
	m.promptTarget = image.Name()
	m.statusLine = "create container from " + image.Name()
	return m, nil
}

func (m Model) startBuildPrompt() Model {
	m.prompt = promptBuildImage
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "build image"
	return m
}

func (m Model) startTagPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	image, ok := m.selectedImage()
	if !ok {
		return m, nil
	}
	m.prompt = promptTagImage
	m.promptInput = lineInput{}
	m.promptTarget = image.Name()
	m.statusLine = "tag image " + image.Name()
	return m, nil
}

func (m Model) startSaveImagePrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	image, ok := m.selectedImage()
	if !ok {
		return m, nil
	}
	reference := image.Name()
	m.prompt = promptSaveImage
	m.promptInput = newLineInput(defaultImageArchivePath(reference))
	m.promptTarget = reference
	m.statusLine = "save image " + reference
	return m, nil
}

func (m Model) startLoadImagePrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceImages {
		return m, nil
	}
	m.prompt = promptLoadImage
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "load image archive"
	return m, nil
}

func (m Model) startRegistryLoginPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceRegistries {
		return m, nil
	}
	m.prompt = promptRegistryLogin
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "registry login"
	return m, nil
}

func (m Model) startCopyPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	id := container.Name()
	m.prompt = promptCopy
	m.promptInput = lineInput{}
	m.promptTarget = id
	m.statusLine = "copy files for " + id
	return m, nil
}

func (m Model) startExportPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	id := container.Name()
	m.prompt = promptExportContainer
	m.promptInput = newLineInput(defaultContainerExportPath(id))
	m.promptTarget = id
	m.statusLine = "export container " + id
	return m, nil
}

func (m Model) startExecPrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceContainers {
		return m, nil
	}
	container, ok := m.selectedContainer()
	if !ok {
		return m, nil
	}
	id := container.Name()
	if container.State() != "running" {
		m.statusLine = "start " + id + " before running commands"
		return m, nil
	}
	m.prompt = promptExecCommand
	m.promptInput = lineInput{}
	m.promptTarget = id
	m.statusLine = "exec command in " + id
	return m, nil
}

func (m Model) startContainerCommandPrompt() Model {
	m.prompt = promptContainerCommand
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "container command"
	return m
}

func (m Model) startCustomCommandPrompt() (tea.Model, tea.Cmd) {
	if len(m.customCommands) == 0 {
		m.statusLine = "no custom commands configured"
		return m, nil
	}
	m.prompt = promptCustomCommand
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "custom command"
	return m, nil
}

func (m Model) startCreateMachinePrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceMachines {
		return m, nil
	}
	m.prompt = promptCreateMachine
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.statusLine = "create machine"
	return m, nil
}

func (m Model) startSetMachinePrompt() (tea.Model, tea.Cmd) {
	if m.active != resourceMachines {
		return m, nil
	}
	machine, ok := m.selectedMachine()
	if !ok {
		return m, nil
	}
	id := machine.Name()
	m.prompt = promptSetMachine
	m.promptInput = lineInput{}
	m.promptTarget = id
	m.statusLine = "configure machine " + id
	return m, nil
}

func (m Model) startCreateResourcePrompt() (tea.Model, tea.Cmd) {
	switch m.active {
	case resourceVolumes:
		m.prompt = promptCreateVolume
		m.promptInput = lineInput{}
		m.promptTarget = ""
		m.statusLine = "create volume"
	case resourceNetworks:
		m.prompt = promptCreateNetwork
		m.promptInput = lineInput{}
		m.promptTarget = ""
		m.statusLine = "create network"
	}
	return m, nil
}

func (m Model) startFiltering() Model {
	m.filtering = true
	m.filterBefore = m.filter
	m.filterInput = newLineInput(m.filter)
	m.statusLine = "filtering"
	return m
}

// promptSpec describes how a prompt looks: what it asks for, and worked examples
// so nobody has to leave the app to look up syntax.
type promptSpec struct {
	title    string
	hint     string
	examples []string
	paths    bool // tab completes file paths
	optional bool // submitting an empty value is meaningful
}

func (m Model) promptSpec() promptSpec {
	launchExamples := []string{
		"name=web p=8080:80",
		"name=db e=POSTGRES_PASSWORD=dev v=pgdata:/var/lib/postgresql/data m=1G",
		"--rm -- sh -c 'echo hello'",
	}
	switch m.prompt {
	case promptPullImage:
		return promptSpec{title: "Pull image", hint: "image reference", examples: []string{"nginx:alpine", "ghcr.io/owner/app:v1"}}
	case promptRunImage:
		return promptSpec{title: "Run " + m.promptTarget, hint: "options, then -- and a command. Leave empty for defaults", examples: launchExamples, optional: true}
	case promptCreateContainer:
		return promptSpec{title: "Create container from " + m.promptTarget, hint: "options, then -- and a command. Leave empty for defaults", examples: launchExamples, optional: true}
	case promptBuildImage:
		return promptSpec{title: "Build image", hint: "tag [context folder]", examples: []string{"app:dev", "app:dev ./services/api"}, paths: true}
	case promptTagImage:
		return promptSpec{title: "Tag " + m.promptTarget, hint: "new reference", examples: []string{"registry.example.com/app:v2"}}
	case promptCopy:
		return promptSpec{title: "Copy files for " + m.promptTarget, hint: "source destination. A leading : means inside this container", examples: []string{"./site.conf :/etc/nginx/conf.d/", ":/var/log/app.log ./"}, paths: true}
	case promptCreateMachine:
		return promptSpec{title: "Create machine", hint: "image [name]", examples: []string{"alpine:3.22 dev"}}
	case promptSetMachine:
		return promptSpec{title: "Configure machine " + m.promptTarget, hint: "settings. They apply after a restart", examples: []string{"cpus=4 memory=8G home-mount=ro"}}
	case promptExportContainer:
		return promptSpec{title: "Export " + m.promptTarget, hint: "tar file to write", paths: true}
	case promptExecCommand:
		return promptSpec{title: "Run a command in " + m.promptTarget, hint: "shell command", examples: []string{"ls -la /etc", "env | sort"}}
	case promptContainerCommand:
		return promptSpec{title: "container …", hint: "any container command, without the leading \"container\"", examples: []string{"image list --format json"}}
	case promptCustomCommand:
		return promptSpec{title: "Custom command", hint: "number or name", examples: strings.Split(m.customCommandChoices(), ", ")}
	case promptSaveImage:
		return promptSpec{title: "Save " + m.promptTarget, hint: "tar file to write", paths: true}
	case promptLoadImage:
		return promptSpec{title: "Load image archive", hint: "tar file to read", paths: true}
	case promptCreateVolume:
		return promptSpec{title: "Create volume", hint: "name [size]", examples: []string{"pgdata", "pgdata 20G"}}
	case promptCreateNetwork:
		return promptSpec{title: "Create network", hint: "name [subnet]", examples: []string{"backend", "backend 10.1.0.0/24"}}
	case promptRegistryLogin:
		return promptSpec{title: "Log in to a registry", hint: "server [username]. The password is asked for next", examples: []string{"ghcr.io octocat"}}
	}
	return promptSpec{}
}

// closePrompt dismisses the prompt and forgets its input.
func (m *Model) closePrompt() {
	m.prompt = promptNone
	m.promptInput = lineInput{}
	m.promptTarget = ""
	m.promptNote = ""
}

func (m Model) handleFilterKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch msg.String() {
	case "ctrl+c":
		m.stopStream()
		return m, tea.Quit
	case "enter":
		m.filtering = false
		if m.filter == "" {
			m.statusLine = "filter cleared"
		} else {
			m.statusLine = "filter applied"
		}
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	case "esc":
		m.filtering = false
		m.filter = m.filterBefore
		m.filterInput = newLineInput(m.filter)
		m.clampCursors()
		m.resetPanel()
		m.statusLine = "filter cancelled"
		cmd := m.ensureMainPanelCmd()
		return m, cmd
	}

	if m.filterInput.handle(msg) {
		// Narrow the lists on every keystroke.
		m.filter = strings.TrimSpace(m.filterInput.String())
		m.clampCursors()
		m.resetPanel()
	}
	return m, nil
}

func (m Model) handlePromptKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	switch msg.String() {
	case "ctrl+c":
		m.stopStream()
		return m, tea.Quit
	case "enter":
		return m.applyPrompt()
	case "esc":
		m.closePrompt()
		m.statusLine = "cancelled"
		return m, nil
	case "tab":
		if m.promptSpec().paths {
			m.promptNote = strings.Join(m.promptInput.completePath(), "  ")
		}
		return m, nil
	}
	if m.promptInput.handle(msg) {
		m.promptNote = ""
	}
	return m, nil
}

// applyPrompt submits the prompt. Invalid input leaves the prompt open with the
// text intact and a note saying what is wrong.
func (m Model) applyPrompt() (tea.Model, tea.Cmd) {
	value := strings.TrimSpace(m.promptInput.String())
	if value == "" && !m.promptSpec().optional {
		m.closePrompt()
		m.statusLine = "cancelled"
		return m, nil
	}
	submitted := m
	submitted.closePrompt()
	next, cmd, err := submitted.submitPrompt(m.prompt, m.promptTarget, value)
	if err != nil {
		m.promptNote = err.Error()
		return m, nil
	}
	return next, cmd
}

func (m Model) submitPrompt(kind promptKind, target string, value string) (tea.Model, tea.Cmd, error) {
	client := m.client
	switch kind {
	case promptPullImage:
		model, cmd := m.startJob("Pull "+value, "pulling "+value, func(ctx context.Context, emit func(string)) error {
			return client.Stream(ctx, []string{"image", "pull", "--progress", "plain", value}, emit)
		})
		return model, cmd, nil

	case promptRunImage, promptCreateContainer:
		options, err := parseContainerLaunchInput(value)
		if err != nil {
			return m, nil, err
		}
		name := containerLaunchName(options)
		if kind == promptRunImage {
			model, cmd := m.runAction("running "+target, launchMessage("started", target, name), func(ctx context.Context) error {
				return client.RunImage(ctx, target, options)
			})
			return model, cmd, nil
		}
		model, cmd := m.runAction("creating container from "+target, launchMessage("created", target, name), func(ctx context.Context) error {
			return client.CreateContainer(ctx, target, options)
		})
		return model, cmd, nil

	case promptBuildImage:
		tag, contextDir := parseBuildImageInput(value)
		model, cmd := m.startJob("Build "+tag, "building "+tag, func(ctx context.Context, emit func(string)) error {
			return client.Stream(ctx, []string{"build", "--progress", "plain", "--tag", tag, expandHome(contextDir)}, emit)
		})
		return model, cmd, nil

	case promptTagImage:
		model, cmd := m.runAction("tagging "+target, "tagged image "+value, func(ctx context.Context) error {
			return client.TagImage(ctx, target, value)
		})
		return model, cmd, nil

	case promptCopy:
		source, destination, ok := parseCopyInput(value, target)
		if !ok {
			return m, nil, errors.New("needs exactly two paths: source destination")
		}
		model, cmd := m.runAction("copying files for "+target, "copied files for "+target, func(ctx context.Context) error {
			return client.Copy(ctx, source, destination)
		})
		return model, cmd, nil

	case promptExportContainer:
		model, cmd := m.runAction("exporting "+target, "exported "+target+" to "+value, func(ctx context.Context) error {
			return client.ExportContainer(ctx, target, expandHome(value))
		})
		return model, cmd, nil

	case promptExecCommand:
		model, cmd := m.runOutput("Exec "+target, "running command in "+target, func(ctx context.Context) (string, error) {
			return client.Exec(ctx, target, value)
		}, false)
		return model, cmd, nil

	case promptContainerCommand:
		args, ok := splitPromptArgs(value)
		if !ok {
			return m, nil, errUnclosedQuote
		}
		// People paste whole commands from docs; accept the binary name too.
		if len(args) > 1 && args[0] == "container" {
			args = args[1:]
		}
		title := "container " + strings.Join(args, " ")
		model, cmd := m.runOutput(title, "running "+title, func(ctx context.Context) (string, error) {
			return client.Command(ctx, args)
		}, true)
		return model, cmd, nil

	case promptCustomCommand:
		command, ok := m.customCommandByInput(value)
		if !ok {
			return m, nil, errors.New("no custom command matches " + strconv.Quote(value))
		}
		args, missing, ok := m.expandCustomCommandArgs(command.Args)
		if !ok {
			return m, nil, errors.New("this command needs a selected " + missing)
		}
		title := "Custom " + command.Name
		if command.Attach {
			process, err := client.CommandProcess(args)
			if err != nil {
				return m, nil, err
			}
			m.busy = "running " + title
			m.statusLine = m.busy
			return m, tea.ExecProcess(process, func(err error) tea.Msg {
				return actionDoneMsg{message: "ran " + title, err: err}
			}), nil
		}
		model, cmd := m.runOutput(title, "running "+title, func(ctx context.Context) (string, error) {
			return client.Command(ctx, args)
		}, false)
		return model, cmd, nil

	case promptSaveImage:
		model, cmd := m.runOutput("Save "+target, "saving image "+target, func(ctx context.Context) (string, error) {
			return client.SaveImage(ctx, target, expandHome(value))
		}, true)
		return model, cmd, nil

	case promptLoadImage:
		model, cmd := m.runOutput("Load "+value, "loading image archive", func(ctx context.Context) (string, error) {
			return client.LoadImage(ctx, expandHome(value))
		}, true)
		return model, cmd, nil

	case promptRegistryLogin:
		server, username, ok := parseRegistryLoginInput(value)
		if !ok {
			return m, nil, errors.New("needs a server and at most one username")
		}
		process, err := client.RegistryLoginCommand(server, username)
		if err != nil {
			return m, nil, err
		}
		m.busy = "logging in to registry " + server
		m.statusLine = m.busy
		return m, tea.ExecProcess(process, func(err error) tea.Msg {
			return actionDoneMsg{message: "logged in registry " + server, err: err}
		}), nil

	case promptCreateVolume:
		name, size, ok := parseCreateResourceInput(value)
		if !ok {
			return m, nil, errors.New("needs a name and at most one size")
		}
		model, cmd := m.runAction("creating volume "+name, "created volume "+name, func(ctx context.Context) error {
			return client.CreateVolume(ctx, name, size)
		})
		return model, cmd, nil

	case promptCreateNetwork:
		name, subnet, ok := parseCreateResourceInput(value)
		if !ok {
			return m, nil, errors.New("needs a name and at most one subnet")
		}
		model, cmd := m.runAction("creating network "+name, "created network "+name, func(ctx context.Context) error {
			return client.CreateNetwork(ctx, name, subnet)
		})
		return model, cmd, nil

	case promptCreateMachine:
		image, name, ok := parseCreateMachineInput(value)
		if !ok {
			return m, nil, errors.New("needs an image and at most one name")
		}
		model, cmd := m.runAction("creating machine from "+image, launchMessage("created machine", image, name), func(ctx context.Context) error {
			return client.CreateMachine(ctx, image, name)
		})
		return model, cmd, nil

	case promptSetMachine:
		settings := parseMachineSettingsInput(value)
		if len(settings) == 0 {
			return m, nil, errors.New("settings look like cpus=4 memory=8G")
		}
		model, cmd := m.runAction("configuring machine "+target, "configured machine "+target, func(ctx context.Context) error {
			return client.SetMachine(ctx, target, settings)
		})
		return model, cmd, nil
	}
	return m, nil, nil
}

// launchMessage is "started web" when the container was named, otherwise it
// falls back to naming the image it came from.
func launchMessage(verb string, image string, name string) string {
	if name != "" {
		return verb + " " + name
	}
	return verb + " container from " + image
}

// runAction performs a state-changing call in the background, then refreshes.
func (m Model) runAction(busy string, done string, run func(context.Context) error) (tea.Model, tea.Cmd) {
	m.busy = busy
	m.statusLine = busy
	return m, func() tea.Msg {
		return actionDoneMsg{message: done, err: run(context.Background())}
	}
}

// runOutput performs a call whose output is worth reading and shows it in the
// main panel.
func (m Model) runOutput(title string, busy string, run func(context.Context) (string, error), refresh bool) (tea.Model, tea.Cmd) {
	m.busy = busy
	m.statusLine = busy
	return m, func() tea.Msg {
		body, err := run(context.Background())
		return outputMsg{title: title, body: commandOutputBody(body), err: err, refresh: refresh}
	}
}

// expandHome resolves a leading ~, which a shell would normally have done.
func expandHome(path string) string {
	if path != "~" && !strings.HasPrefix(path, "~/") {
		return path
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return path
	}
	return home + path[1:]
}

// renderPrompt draws the active prompt as a popup over base.
func (m Model) renderPrompt(base string) string {
	spec := m.promptSpec()
	width := clamp(m.width*2/3, 56, 96)
	inner := m.popupInner(width)
	lines := []string{
		mutedStyle.Render(truncate(spec.hint, inner)),
		"",
		keyHintStyle.Render("❯ ") + m.promptInput.view(inner-2),
		"",
	}
	if m.promptNote != "" {
		lines = append(lines, stoppedStyle.Render(truncate(m.promptNote, inner)), "")
	} else if len(spec.examples) > 0 {
		for _, example := range spec.examples {
			lines = append(lines, faintStyle.Render(truncate("  "+example, inner)))
		}
		lines = append(lines, "")
	}
	hints := [][2]string{{"enter", "submit"}, {"esc", "cancel"}}
	if spec.paths {
		hints = append(hints, [2]string{"tab", "complete path"})
	}
	lines = append(lines, keyHints(hints))
	return m.popup(base, spec.title, lines, width)
}

func keyRune(msg tea.KeyMsg) string {
	if msg.Type != tea.KeyRunes {
		return ""
	}
	return string(msg.Runes)
}

func parseBuildImageInput(input string) (string, string) {
	trimmed := strings.TrimSpace(input)
	fields := strings.Fields(trimmed)
	if len(fields) == 0 {
		return "", ""
	}
	tag := fields[0]
	contextDir := strings.TrimSpace(strings.TrimPrefix(trimmed, tag))
	if contextDir == "" {
		contextDir = "."
	}
	return tag, contextDir
}

var errUnclosedQuote = errors.New("unclosed quote")

// parseContainerLaunchInput turns prompt text into run/create options. It takes
// both the short form (name=web p=8080:80) and real CLI flags, so a command
// copied from documentation works too.
func parseContainerLaunchInput(input string) (containercli.ContainerLaunchOptions, error) {
	options := containercli.ContainerLaunchOptions{}
	tokens, ok := splitPromptArgs(input)
	if !ok {
		return options, errUnclosedQuote
	}
	for idx := 0; idx < len(tokens); idx++ {
		token := tokens[idx]
		if token == "--" {
			options.Arguments = append(options.Arguments, tokens[idx+1:]...)
			return options, nil
		}
		if name, value, ok := splitLaunchAssignment(token); ok {
			if name == "name" {
				options.Name = value
				continue
			}
			if flag, ok := launchAssignmentFlag(name); ok {
				options.Flags = append(options.Flags, flag, value)
				continue
			}
			return options, fmt.Errorf("unknown option %q. For an environment variable use e=%s", name, token)
		}
		if flag, ok := launchBooleanFlag(token); ok {
			options.Flags = append(options.Flags, flag)
			continue
		}
		if launchFlagNeedsValue(token) {
			if idx+1 >= len(tokens) || tokens[idx+1] == "--" {
				return options, fmt.Errorf("%s needs a value", token)
			}
			options.Flags = append(options.Flags, token, tokens[idx+1])
			idx++
			continue
		}
		if strings.HasPrefix(token, "-") {
			options.Flags = append(options.Flags, token)
			continue
		}
		if options.Name == "" {
			options.Name = token
			continue
		}
		return options, fmt.Errorf("unexpected %q. Put the command after --", token)
	}
	return options, nil
}

func splitPromptArgs(input string) ([]string, bool) {
	var tokens []string
	var current strings.Builder
	var quote rune
	escaped := false
	inToken := false

	for _, r := range input {
		if escaped {
			current.WriteRune(r)
			escaped = false
			inToken = true
			continue
		}
		if r == '\\' {
			escaped = true
			inToken = true
			continue
		}
		if quote != 0 {
			if r == quote {
				quote = 0
				continue
			}
			current.WriteRune(r)
			inToken = true
			continue
		}
		switch r {
		case '\'', '"':
			quote = r
			inToken = true
		case ' ', '\t', '\n', '\r':
			if inToken {
				tokens = append(tokens, current.String())
				current.Reset()
				inToken = false
			}
		default:
			current.WriteRune(r)
			inToken = true
		}
	}
	if escaped {
		current.WriteRune('\\')
	}
	if quote != 0 {
		return nil, false
	}
	if inToken {
		tokens = append(tokens, current.String())
	}
	return tokens, true
}

func splitLaunchAssignment(token string) (string, string, bool) {
	if strings.HasPrefix(token, "-") {
		return "", "", false
	}
	name, value, ok := strings.Cut(token, "=")
	if !ok || strings.TrimSpace(name) == "" || strings.TrimSpace(value) == "" {
		return "", "", false
	}
	return strings.ToLower(strings.TrimSpace(name)), value, true
}

func launchAssignmentFlag(name string) (string, bool) {
	flags := map[string]string{
		"a":                        "--arch",
		"arch":                     "--arch",
		"c":                        "--cpus",
		"cap-add":                  "--cap-add",
		"cap-drop":                 "--cap-drop",
		"cidfile":                  "--cidfile",
		"cpus":                     "--cpus",
		"cwd":                      "--workdir",
		"dns":                      "--dns",
		"dns-domain":               "--dns-domain",
		"dns-option":               "--dns-option",
		"dns-search":               "--dns-search",
		"e":                        "--env",
		"entrypoint":               "--entrypoint",
		"env":                      "--env",
		"env-file":                 "--env-file",
		"gid":                      "--gid",
		"init-image":               "--init-image",
		"k":                        "--kernel",
		"kernel":                   "--kernel",
		"l":                        "--label",
		"label":                    "--label",
		"m":                        "--memory",
		"max-concurrent-downloads": "--max-concurrent-downloads",
		"memory":                   "--memory",
		"mount":                    "--mount",
		"network":                  "--network",
		"os":                       "--os",
		"p":                        "--publish",
		"platform":                 "--platform",
		"progress":                 "--progress",
		"publish":                  "--publish",
		"publish-socket":           "--publish-socket",
		"runtime":                  "--runtime",
		"scheme":                   "--scheme",
		"shm-size":                 "--shm-size",
		"tmpfs":                    "--tmpfs",
		"u":                        "--user",
		"uid":                      "--uid",
		"ulimit":                   "--ulimit",
		"user":                     "--user",
		"v":                        "--volume",
		"volume":                   "--volume",
		"w":                        "--workdir",
		"workdir":                  "--workdir",
	}
	flag, ok := flags[name]
	return flag, ok
}

func launchBooleanFlag(token string) (string, bool) {
	flags := map[string]string{
		"detach":         "--detach",
		"init":           "--init",
		"interactive":    "--interactive",
		"no-dns":         "--no-dns",
		"read-only":      "--read-only",
		"remove":         "--remove",
		"rm":             "--rm",
		"rosetta":        "--rosetta",
		"ssh":            "--ssh",
		"tty":            "--tty",
		"virtualization": "--virtualization",
	}
	flag, ok := flags[strings.ToLower(token)]
	return flag, ok
}

func launchFlagNeedsValue(token string) bool {
	if strings.Contains(token, "=") {
		return false
	}
	flags := map[string]struct{}{
		"-a":                         {},
		"-c":                         {},
		"-e":                         {},
		"-k":                         {},
		"-l":                         {},
		"-m":                         {},
		"-p":                         {},
		"-u":                         {},
		"-v":                         {},
		"-w":                         {},
		"--arch":                     {},
		"--cap-add":                  {},
		"--cap-drop":                 {},
		"--cidfile":                  {},
		"--cpus":                     {},
		"--cwd":                      {},
		"--dns":                      {},
		"--dns-domain":               {},
		"--dns-option":               {},
		"--dns-search":               {},
		"--entrypoint":               {},
		"--env":                      {},
		"--env-file":                 {},
		"--gid":                      {},
		"--init-image":               {},
		"--kernel":                   {},
		"--label":                    {},
		"--max-concurrent-downloads": {},
		"--memory":                   {},
		"--mount":                    {},
		"--name":                     {},
		"--network":                  {},
		"--os":                       {},
		"--platform":                 {},
		"--progress":                 {},
		"--publish":                  {},
		"--publish-socket":           {},
		"--runtime":                  {},
		"--scheme":                   {},
		"--shm-size":                 {},
		"--tmpfs":                    {},
		"--uid":                      {},
		"--ulimit":                   {},
		"--user":                     {},
		"--volume":                   {},
		"--workdir":                  {},
	}
	_, ok := flags[token]
	return ok
}

func containerLaunchName(options containercli.ContainerLaunchOptions) string {
	for idx, flag := range options.Flags {
		if flag == "--name" && idx+1 < len(options.Flags) {
			return strings.TrimSpace(options.Flags[idx+1])
		}
		if strings.HasPrefix(flag, "--name=") {
			return strings.TrimSpace(strings.TrimPrefix(flag, "--name="))
		}
	}
	if strings.TrimSpace(options.Name) != "" {
		return strings.TrimSpace(options.Name)
	}
	return ""
}

func parseCopyInput(input string, container string) (string, string, bool) {
	fields, _ := splitPromptArgs(input)
	if len(fields) != 2 || strings.TrimSpace(container) == "" {
		return "", "", false
	}
	return expandSelectedContainerPath(fields[0], container), expandSelectedContainerPath(fields[1], container), true
}

func expandSelectedContainerPath(path string, container string) string {
	if strings.HasPrefix(path, ":") {
		return strings.TrimSpace(container) + path
	}
	return expandHome(path)
}

func parseCreateMachineInput(input string) (string, string, bool) {
	fields, _ := splitPromptArgs(input)
	if len(fields) == 0 || len(fields) > 2 {
		return "", "", false
	}
	name := ""
	if len(fields) == 2 {
		name = fields[1]
	}
	return fields[0], name, true
}

func parseCreateResourceInput(input string) (string, string, bool) {
	fields, _ := splitPromptArgs(input)
	if len(fields) == 0 || len(fields) > 2 {
		return "", "", false
	}
	option := ""
	if len(fields) == 2 {
		option = fields[1]
	}
	return fields[0], option, true
}

func parseMachineSettingsInput(input string) []string {
	fields, _ := splitPromptArgs(input)
	settings := make([]string, 0, len(fields))
	for _, field := range fields {
		if strings.Contains(field, "=") {
			settings = append(settings, field)
		}
	}
	return settings
}

func parseRegistryLoginInput(input string) (string, string, bool) {
	fields, _ := splitPromptArgs(input)
	if len(fields) == 0 || len(fields) > 2 {
		return "", "", false
	}
	username := ""
	if len(fields) == 2 {
		username = fields[1]
	}
	return fields[0], username, true
}

func defaultContainerExportPath(id string) string {
	name := strings.TrimSpace(id)
	if name == "" {
		return "container.tar"
	}
	replacer := strings.NewReplacer("/", "_", "\\", "_", ":", "_", " ", "_")
	return replacer.Replace(name) + ".tar"
}

func defaultImageArchivePath(reference string) string {
	name := strings.TrimSpace(reference)
	if name == "" {
		return "image.tar"
	}
	replacer := strings.NewReplacer("/", "_", "\\", "_", ":", "_", " ", "_", "@", "_")
	return replacer.Replace(name) + ".tar"
}

func commandOutputBody(body string) string {
	if strings.TrimSpace(body) == "" {
		return "Command completed with no output."
	}
	return body
}
