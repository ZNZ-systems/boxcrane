package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/activity"
	"github.com/pzep1/lazycontainer/internal/appmeta"
	"github.com/pzep1/lazycontainer/internal/cli"
	"github.com/pzep1/lazycontainer/internal/compose"
	appconfig "github.com/pzep1/lazycontainer/internal/config"
	"github.com/pzep1/lazycontainer/internal/containercli"
	"github.com/pzep1/lazycontainer/internal/ops"
	"github.com/pzep1/lazycontainer/internal/tui"
)

var version = "dev"

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		return runTUI(stderr)
	}
	unexpected := args[0]
	switch args[0] {
	case "--help", "-h", "help", "--version", "-v", "version":
		if len(args) > 1 {
			unexpected = args[1]
			break
		}
		if strings.Contains(args[0], "v") {
			fmt.Fprintf(stdout, "%s %s\n", appmeta.Name, version)
		} else {
			printUsage(stdout)
		}
		return 0
	}
	if cli.Has(args[0]) {
		ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		return cli.Run(ctx, &cli.Env{
			Stdin: os.Stdin, Stdout: stdout, Stderr: stderr, Ops: cli.NewOps(), Version: version,
			StdinTTY: cli.IsTerminal(os.Stdin), StdoutTTY: cli.IsTerminal(os.Stdout),
		}, args)
	}
	fmt.Fprintf(stderr, "%s: unexpected argument %q\n", appmeta.Name, unexpected)
	printUsage(stderr)
	return 2
}

func printUsage(w io.Writer) {
	fmt.Fprintf(w, `%[1]s: Apple containers, for you and your agents

Usage:
  %[1]s            open the interface
  %[1]s COMMAND    run one of the commands below

Commands:
`, appmeta.Name)
	cli.Usage(w)
	fmt.Fprint(w, `
Options:
  --help       show this help, or a command's options after its name
  --version    print the version
`)
}

func runTUI(stderr io.Writer) int {
	client := containercli.New("container")
	opts := tui.Options{}
	cfg, path, err := appconfig.LoadDefault()
	if err != nil {
		opts.StartupWarning = configWarning(path, err)
	} else {
		opts.CustomCommands = customCommands(cfg)
		applyConfigToOptions(&opts, cfg)
	}
	opts.ConfigPath = path
	opts.OpenConfigCommand = openConfigCommand
	opts.LoadConfigCommands = loadConfigCommands
	opts.ReloadConfig = reloadConfig
	opts.OpenLinkCommand = openLinkCommand
	opts.LoadProject = loadProject
	if journal, err := activity.Default(); err == nil {
		opts.LoadActivity = func() []ops.Activity {
			entries, _ := journal.Recent("", 1000)
			return entries
		}
	}
	program := tea.NewProgram(tui.NewWithOptions(client, opts), tea.WithAltScreen(), tea.WithMouseCellMotion())
	if _, err := program.Run(); err != nil {
		fmt.Fprintf(stderr, "%s: %v\n", appmeta.Name, err)
		return 1
	}
	return 0
}

func openConfigCommand(path string) (*exec.Cmd, error) {
	if err := appconfig.Ensure(path); err != nil {
		return nil, err
	}
	editor := strings.TrimSpace(os.Getenv("VISUAL"))
	if editor == "" {
		editor = strings.TrimSpace(os.Getenv("EDITOR"))
	}
	if editor == "" {
		editor = "vi"
	}
	return editorCommand(editor, path)
}

// openLinkCommand opens a URL in the default browser on macOS.
func openLinkCommand(url string) (*exec.Cmd, error) {
	url = strings.TrimSpace(url)
	if url == "" {
		return nil, errors.New("url is required")
	}
	return exec.Command("open", url), nil
}

func editorCommand(editor string, path string) (*exec.Cmd, error) {
	parts := strings.Fields(editor)
	if len(parts) == 0 {
		return nil, errors.New("editor is required")
	}
	args := append(append([]string(nil), parts[1:]...), path)
	return exec.Command(parts[0], args...), nil
}

// loadProject discovers and parses a Compose file in the working directory so
// the Services panel can orchestrate a multi-container stack. A missing file is
// not an error (the panel shows an empty state); a parse failure is surfaced.
func loadProject() (compose.Project, error) {
	dir, err := os.Getwd()
	if err != nil {
		return compose.Project{}, nil
	}
	path, ok := compose.Discover(dir)
	if !ok {
		return compose.Project{}, nil
	}
	return compose.Load(path)
}

func loadConfigCommands() ([]tui.CustomCommand, error) {
	cfg, _, err := appconfig.LoadDefault()
	if err != nil {
		return nil, err
	}
	return customCommands(cfg), nil
}

// reloadConfig re-reads the config file and returns a fresh Options so the TUI
// can reapply commands, theme, and gui/log settings after an in-session edit.
func reloadConfig() (tui.Options, error) {
	cfg, _, err := appconfig.LoadDefault()
	if err != nil {
		return tui.Options{}, err
	}
	opts := tui.Options{CustomCommands: customCommands(cfg)}
	applyConfigToOptions(&opts, cfg)
	return opts, nil
}

func configWarning(path string, err error) string {
	if path == "" {
		return fmt.Sprintf("config: %v", err)
	}
	return fmt.Sprintf("config %s: %v", path, err)
}

// customCommands flattens the legacy flat command list and every per-context
// customCommands group into a single list. Placeholder expansion ({container},
// {image}, …) naturally scopes each command to the relevant resource.
func customCommands(cfg appconfig.Config) []tui.CustomCommand {
	var out []tui.CustomCommand
	add := func(commands []appconfig.Command) {
		for _, command := range commands {
			out = append(out, tui.CustomCommand{
				Name:   command.Name,
				Args:   append([]string(nil), command.Args...),
				Attach: command.Attach,
			})
		}
	}
	add(cfg.Commands)
	for _, context := range appconfig.ContainerContexts {
		add(cfg.CustomCommands[context])
	}
	return out
}

func applyConfigToOptions(opts *tui.Options, cfg appconfig.Config) {
	opts.ScreenMode = cfg.GUI.ScreenMode
	opts.SidePanelWidth = cfg.GUI.SidePanelWidth
	opts.Theme = cfg.GUI.Theme.Name
	opts.ActiveColor = cfg.GUI.Theme.ActiveBorderColor
	opts.SelectedBgColor = cfg.GUI.Theme.SelectedLineBgColor
	opts.LogsTail = cfg.Logs.Tail
	opts.LogsSince = cfg.Logs.Since
	opts.Ignore = append([]string(nil), cfg.Ignore...)
	if cfg.RefreshIntervalMs > 0 {
		opts.RefreshInterval = time.Duration(cfg.RefreshIntervalMs) * time.Millisecond
	}
}
