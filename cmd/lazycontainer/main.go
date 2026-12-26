package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"runtime/debug"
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
	"github.com/pzep1/lazycontainer/internal/demo"
	"github.com/pzep1/lazycontainer/internal/ops"
	"github.com/pzep1/lazycontainer/internal/quiet"
	"github.com/pzep1/lazycontainer/internal/term"
	"github.com/pzep1/lazycontainer/internal/tui"
)

// version is set when a release is built. `go install` leaves it alone, and then
// the module version says which release this is.
var version = "dev"

func init() {
	quiet.Restore()
	if info, ok := debug.ReadBuildInfo(); ok && version == "dev" && strings.HasPrefix(info.Main.Version, "v") && !strings.Contains(info.Main.Version, "-") {
		version = strings.TrimPrefix(info.Main.Version, "v")
	}
}

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		return runTUI(stderr, false, false)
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
	switch args[0] {
	case demo.LogsArgument:
		if len(args) == 2 {
			demo.PrintLogs(args[1])
		}
		return 0
	case "--demo", "yard":
		return runView(args, stdout, stderr)
	}
	if cli.Handles(args) {
		ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		return cli.Run(ctx, &cli.Env{
			Stdin: os.Stdin, Stdout: stdout, Stderr: stderr, Ops: cli.NewOps(), Version: version, HostsDir: cli.HostsDir(),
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
  %[1]s             open the interface
  %[1]s yard        open it on the Yard, your fleet as a container port
  %[1]s --demo      try it with made-up containers, nothing to install
  %[1]s COMMAND     run one of the commands below

Commands:
`, appmeta.Name)
	cli.Usage(w)
	fmt.Fprint(w, `
Options:
  --help       show this help, or a command's options after its name
  --version    print the version
`)
}

// runView handles --demo and yard, which can be combined, and the options that
// save a picture instead of opening the interface.
func runView(args []string, stdout, stderr io.Writer) int {
	set := flag.NewFlagSet(appmeta.Name, flag.ContinueOnError)
	set.SetOutput(io.Discard)
	pretend := set.Bool("demo", false, "")
	shot := set.String("shot", "", "")
	size := set.String("size", "150x42", "")
	yard := false
	for len(args) > 0 {
		if args[0] == "yard" {
			yard, args = true, args[1:]
			continue
		}
		if err := set.Parse(args); err != nil || (set.NArg() > 0 && set.Arg(0) != "yard") {
			if errors.Is(err, flag.ErrHelp) {
				fmt.Fprintf(stdout, "Usage: %s yard [--demo] [--shot FILE.png [--size 150x42]]\n", appmeta.Name)
				return 0
			}
			problem := fmt.Sprintf("unexpected argument %q", set.Arg(0))
			if err != nil {
				problem = strings.Replace(err.Error(), ": -", ": --", 1)
			}
			fmt.Fprintf(stderr, "%s: %s\n", appmeta.Name, problem)
			return 2
		}
		args = set.Args()
	}
	if *shot == "" {
		return runTUI(stderr, *pretend, yard)
	}
	var width, height int
	if n, err := fmt.Sscanf(*size, "%dx%d", &width, &height); err != nil || n != 2 || width < 60 || height < 16 || width > 500 || height > 200 {
		fmt.Fprintf(stderr, "%s: --size looks like 150x42, from 60x16 to 500x200\n", appmeta.Name)
		return 2
	}
	if err := takeShot(*shot, *pretend, yard, width, height); err != nil {
		fmt.Fprintf(stderr, "%s: %v\n", appmeta.Name, err)
		return 1
	}
	fmt.Fprintln(stdout, *shot)
	return 0
}

// takeShot runs the interface out of sight for long enough to have something to
// show, then saves a picture of it.
func takeShot(path string, pretend bool, yard bool, width, height int) error {
	client, opts := interfaceFor(pretend)
	fake, _ := client.(*demo.Client)
	now := time.Now()
	if fake != nil {
		fake.Now = func() time.Time { return now }
	}
	studio := tui.NewStudio(client, opts, width, height, now)
	seconds := 4
	if fake != nil {
		seconds = 70 // costs nothing when time is pretend too
	}
	if yard {
		studio.Press("y")
	}
	for range seconds {
		if fake != nil {
			now = now.Add(time.Second)
		} else {
			time.Sleep(200 * time.Millisecond) // measuring takes the rest
		}
		studio.Advance(time.Second)
	}
	file, err := os.Create(path)
	if err != nil {
		return err
	}
	return errors.Join(studio.WritePNG(file, 18, 38), file.Close())
}

// interfaceFor builds the client and options for the real CLI or the demo.
func interfaceFor(pretend bool) (tui.Client, tui.Options) {
	opts := tui.Options{}
	cfg, path, err := appconfig.LoadDefault()
	if err != nil {
		opts.StartupWarning = configWarning(path, err)
	} else {
		applyConfigToOptions(&opts, cfg)
	}
	// A theme in the config file wins over one picked in the interface.
	if opts.Theme == "" {
		opts.Theme = appconfig.LoadState().Theme
	}
	opts.SaveTheme = func(name string) error {
		if cfg.GUI.Theme.Name != "" {
			return errors.New("the config file sets gui.theme.name, which comes first")
		}
		return appconfig.SaveState(appconfig.State{Theme: name})
	}
	if pretend {
		opts.Ignore = nil
		opts.LoadProject = demo.Project
		activity := demo.Activity()
		opts.LoadActivity = func() []ops.Activity { return activity }
		return demo.New(), opts
	}
	opts.CustomCommands = customCommands(cfg)
	opts.ConfigPath = path
	opts.OpenConfigCommand = openConfigCommand
	opts.LoadConfigCommands = loadConfigCommands
	opts.ReloadConfig = reloadConfig
	opts.OpenLinkCommand = openLinkCommand
	opts.LoadProject = loadProject
	opts.HostsDir = cli.HostsDir()
	if journal, err := activity.Default(); err == nil {
		opts.LoadActivity = func() []ops.Activity {
			entries, _ := journal.Recent("", 1000)
			return entries
		}
	}
	return containercli.New("container"), opts
}

func runTUI(stderr io.Writer, pretend bool, yard bool) int {
	abilities := term.Probe(os.Stdin, os.Stdout)
	tui.SetLightTerminal(abilities.Light)
	client, opts := interfaceFor(pretend)
	opts.StartInYard = yard
	opts.Graphics = tui.Graphics{
		Images:   abilities.Images,
		CellSize: func() (int, int) { return term.CellSize(os.Stdout) },
	}
	program := tea.NewProgram(tui.NewWithOptions(client, opts), tea.WithAltScreen(), tea.WithMouseCellMotion())
	_, err := program.Run()
	if opts.Graphics.Images {
		fmt.Fprint(os.Stdout, tui.ClearImages())
	}
	if err != nil {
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
