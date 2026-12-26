package ops

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// Container is the summary of one container.
type Container struct {
	Name         string        `json:"name"`
	State        string        `json:"state"`
	Image        string        `json:"image"`
	Address      string        `json:"address,omitempty"`
	Ports        []Port        `json:"ports,omitempty"`
	StartedAt    string        `json:"startedAt,omitempty"`
	CPUPercent   *float64      `json:"cpuPercent,omitempty"` // 100 is one full core
	MemoryBytes  *int64        `json:"memoryBytes,omitempty"`
	MemoryLimit  int64         `json:"memoryLimitBytes,omitempty"`
	ProcessCount *int          `json:"processCount,omitempty"`
	Sandbox      *SandboxLabel `json:"sandbox,omitempty"`
}

// Port is a published port and where to reach it from the Mac.
type Port struct {
	Host      int    `json:"host"`
	Container int    `json:"container"`
	Protocol  string `json:"protocol"`
	URL       string `json:"url,omitempty"`
}

// Status is everything worth knowing at a glance.
type Status struct {
	Services   string      `json:"services"`
	Version    string      `json:"version,omitempty"`
	Containers []Container `json:"containers"`
	DiskBytes  int64       `json:"diskBytes"`
	Freeable   int64       `json:"diskFreeableBytes"`
}

func summarize(c containercli.Container) Container {
	out := Container{
		Name:        c.Name(),
		State:       c.State(),
		Image:       c.ImageName(),
		Address:     c.IP(),
		StartedAt:   c.Status.StartedDate,
		MemoryLimit: c.Configuration.Resources.MemoryInBytes,
		Sandbox:     sandboxLabel(c),
	}
	for _, p := range c.Configuration.PublishedPorts {
		port := Port{Host: p.HostPort, Container: p.ContainerPort, Protocol: p.Proto}
		if port.Protocol == "" {
			port.Protocol = "tcp"
		}
		if port.Protocol == "tcp" {
			port.URL = fmt.Sprintf("http://localhost:%d", p.HostPort)
		}
		out.Ports = append(out.Ports, port)
	}
	return out
}

// List returns every container, without load figures. It is fast.
func (o *Ops) List(ctx context.Context) ([]Container, error) {
	list, err := o.containers(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]Container, 0, len(list))
	for _, c := range list {
		out = append(out, summarize(c))
	}
	sort.SliceStable(out, func(i, j int) bool {
		if (out[i].State == "running") != (out[j].State == "running") {
			return out[i].State == "running"
		}
		return out[i].Name < out[j].Name
	})
	return out, nil
}

// Status returns the whole picture, with live load. It takes about two seconds,
// because that is how long the CLI measures for.
func (o *Ops) Status(ctx context.Context) (Status, error) {
	system, err := o.Client.SystemStatus(ctx)
	if err != nil {
		return Status{}, AsError(err)
	}
	status := Status{Services: system.Status, Version: system.APIServerVersion}
	if status.Containers, err = o.List(ctx); err != nil {
		return Status{}, err
	}
	if usage, err := o.Client.SystemDiskUsage(ctx); err == nil {
		status.DiskBytes = usage.Total()
		status.Freeable = usage.Containers.Reclaimable + usage.Images.Reclaimable + usage.Volumes.Reclaimable
	}
	o.addLoad(ctx, status.Containers)
	return status, nil
}

func (o *Ops) addLoad(ctx context.Context, containers []Container) {
	stats, err := o.Client.Stats(ctx)
	if err != nil {
		return
	}
	for _, stat := range stats {
		id, _ := stat["id"].(string)
		for i := range containers {
			if containers[i].Name != id {
				continue
			}
			if ratio, ok := stat["cpuUtilization"].(float64); ok {
				percent := float64(int(ratio*1000+0.5)) / 10
				containers[i].CPUPercent = &percent
			}
			if memory, ok := stat["memoryUsageBytes"].(float64); ok {
				value := int64(memory)
				containers[i].MemoryBytes = &value
			}
			if processes, ok := stat["numProcesses"].(float64); ok {
				value := int(processes)
				containers[i].ProcessCount = &value
			}
		}
	}
}

// LogsRequest selects lines from a container's output.
type LogsRequest struct {
	Name string
	Tail int    // lines to read from the end; 100 when zero
	Grep string // keep only lines matching this regular expression
	Boot bool   // the virtual machine's boot log instead of the program's output
}

type Logs struct {
	Name  string   `json:"name"`
	Lines []string `json:"lines"`
}

func (o *Ops) Logs(ctx context.Context, req LogsRequest) (Logs, error) {
	if _, err := o.find(ctx, req.Name); err != nil {
		return Logs{}, err
	}
	var match *regexp.Regexp
	if req.Grep != "" {
		var err error
		if match, err = regexp.Compile(req.Grep); err != nil {
			return Logs{}, fail(CodeInvalid, "", "bad pattern: %v", err)
		}
	}
	tail := req.Tail
	if tail <= 0 {
		tail = 100
	}
	tail = min(tail, 10000)
	args := []string{"logs", "-n", strconv.Itoa(tail)}
	if req.Boot {
		args = append(args, "--boot")
	}
	out, err := o.command(ctx, nil, append(args, req.Name)...)
	if err != nil {
		return Logs{}, AsError(err)
	}
	logs := Logs{Name: req.Name, Lines: []string{}}
	for _, line := range splitLines(string(out.Stdout) + string(out.Stderr)) {
		if match == nil || match.MatchString(line) {
			logs.Lines = append(logs.Lines, line)
		}
	}
	return logs, nil
}

func splitLines(text string) []string {
	text = strings.TrimRight(strings.ReplaceAll(text, "\r\n", "\n"), "\n")
	if text == "" {
		return nil
	}
	return strings.Split(text, "\n")
}

// WaitRequest names exactly one condition to wait for.
type WaitRequest struct {
	Name    string
	State   string // "running" or "stopped"
	Port    int    // something accepts TCP connections on this container port
	HTTP    string // a path that answers with a status below 500, on Port or the first published port
	Log     string // a log line matches this regular expression
	Timeout time.Duration
}

type Wait struct {
	Name      string `json:"name"`
	Condition string `json:"condition"`
	ElapsedMs int64  `json:"elapsedMs"`
	Detail    string `json:"detail,omitempty"`
}

const (
	defaultWait = time.Minute
	pollEvery   = 250 * time.Millisecond
)

// Wait blocks until the condition holds, so callers never have to guess with
// sleep.
func (o *Ops) Wait(ctx context.Context, req WaitRequest) (Wait, error) {
	conditions := 0
	for _, set := range []bool{req.State != "", req.Port != 0 && req.HTTP == "", req.HTTP != "", req.Log != ""} {
		if set {
			conditions++
		}
	}
	if conditions == 0 {
		req.State = "running"
	}
	if conditions > 1 {
		return Wait{}, fail(CodeInvalid, "", "wait for one thing at a time: a state, a port, an HTTP path or a log line")
	}
	timeout := req.Timeout
	if timeout <= 0 {
		timeout = defaultWait
	}
	started := o.Now()
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	result := Wait{Name: req.Name}
	var check func(context.Context) (string, bool, error)
	switch {
	case req.State != "":
		if req.State != "running" && req.State != "stopped" {
			return Wait{}, fail(CodeInvalid, "", "state must be running or stopped, not %q", req.State)
		}
		result.Condition = req.State
		check = func(ctx context.Context) (string, bool, error) {
			c, err := o.find(ctx, req.Name)
			if err != nil {
				// A container that removes itself has certainly stopped.
				if req.State == "stopped" && AsError(err).Code == CodeNotFound {
					return "removed", true, nil
				}
				return "", false, err
			}
			return c.State(), c.State() == req.State, nil
		}
	case req.Log != "":
		match, err := regexp.Compile(req.Log)
		if err != nil {
			return Wait{}, fail(CodeInvalid, "", "bad pattern: %v", err)
		}
		result.Condition = "log " + req.Log
		check = func(ctx context.Context) (string, bool, error) {
			logs, err := o.Logs(ctx, LogsRequest{Name: req.Name, Tail: 2000})
			if err != nil {
				return "", false, err
			}
			for _, line := range logs.Lines {
				if match.MatchString(line) {
					return line, true, nil
				}
			}
			return "", false, nil
		}
	default:
		result.Condition = "port " + strconv.Itoa(req.Port)
		if req.HTTP != "" {
			result.Condition = "http " + req.HTTP
		}
		check = func(ctx context.Context) (string, bool, error) {
			c, err := o.find(ctx, req.Name)
			if err != nil || c.IP() == "" {
				return "", false, err
			}
			port := req.Port
			if port == 0 && len(c.Configuration.PublishedPorts) > 0 {
				port = c.Configuration.PublishedPorts[0].ContainerPort
			}
			if port == 0 {
				return "", false, fail(CodeInvalid, "Pass the port the program listens on", "%s publishes no ports", req.Name)
			}
			address := net.JoinHostPort(c.IP(), strconv.Itoa(port))
			if req.HTTP == "" {
				return address, dials(ctx, address), nil
			}
			return answers(ctx, "http://"+address+"/"+strings.TrimPrefix(req.HTTP, "/"))
		}
	}

	for {
		detail, met, err := check(ctx)
		if met {
			result.Detail = detail
			result.ElapsedMs = o.Now().Sub(started).Milliseconds()
			return result, nil
		}
		if err != nil && ctx.Err() == nil {
			return Wait{}, err
		}
		select {
		case <-ctx.Done():
			return Wait{}, fail(CodeTimeout, "See what it is doing with: lazycontainer diagnose "+req.Name,
				"%s: gave up waiting for %s after %s", req.Name, result.Condition, timeout)
		case <-time.After(pollEvery):
		}
	}
}

func dials(ctx context.Context, address string) bool {
	dialer := net.Dialer{Timeout: time.Second}
	conn, err := dialer.DialContext(ctx, "tcp", address)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

// direct asks the container itself: no proxy in between, and a redirect counts as
// an answer.
var direct = &http.Client{
	Transport:     &http.Transport{DisableKeepAlives: true},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

func answers(ctx context.Context, url string) (string, bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return "", false, fail(CodeInvalid, "", "bad path: %v", err)
	}
	response, err := direct.Do(request)
	if err != nil {
		return "", false, nil
	}
	_ = response.Body.Close()
	return url + " answered " + response.Status, response.StatusCode < 500, nil
}

// Finding is one thing diagnose noticed.
type Finding struct {
	Level   string `json:"level"` // "problem", "warning" or "ok"
	Message string `json:"message"`
	Hint    string `json:"hint,omitempty"`
}

type Diagnosis struct {
	Container Container `json:"container"`
	Findings  []Finding `json:"findings"`
	Logs      []string  `json:"logs"`
	BootLog   []string  `json:"bootLog,omitempty"`
}

var (
	errorLine  = regexp.MustCompile(`(?i)\b(error|fatal|panic|exception|critical|traceback)\b`)
	oomLine    = regexp.MustCompile(`(?i)out of memory|oom-kill|killed process`)
	formatLine = regexp.MustCompile(`(?i)exec format error`)
)

// Diagnose gathers what a person would check by hand when a container
// misbehaves, and says what stands out.
func (o *Ops) Diagnose(ctx context.Context, name string) (Diagnosis, error) {
	c, err := o.find(ctx, name)
	if err != nil {
		return Diagnosis{}, err
	}
	containers := []Container{summarize(c)}
	running := c.State() == "running"
	if running {
		o.addLoad(ctx, containers)
	}
	d := Diagnosis{Container: containers[0], Findings: []Finding{}, Logs: []string{}}
	note := func(level string, message string, hint string) {
		d.Findings = append(d.Findings, Finding{Level: level, Message: message, Hint: hint})
	}

	if logs, err := o.Logs(ctx, LogsRequest{Name: name, Tail: 200}); err == nil {
		d.Logs = tail(logs.Lines, 40)
		errorCount, last := 0, ""
		for _, line := range logs.Lines {
			if errorLine.MatchString(line) {
				errorCount++
				last = line
			}
		}
		if errorCount > 0 {
			note("warning", fmt.Sprintf("%d of the last %d log lines look like errors. Latest: %s", errorCount, len(logs.Lines), last), "")
		}
		if formatLine.MatchString(strings.Join(logs.Lines, "\n")) {
			note("problem", "The program was built for a different CPU architecture", "Build or pull a linux/arm64 image, or run it with --rosetta")
		}
	}
	if boot, err := o.Logs(ctx, LogsRequest{Name: name, Tail: 200, Boot: true}); err == nil {
		for _, line := range boot.Lines {
			if oomLine.MatchString(line) {
				note("problem", "The kernel killed a process because the VM ran out of memory", "Recreate it with more memory, for example --memory 2G")
				break
			}
		}
		if !running {
			d.BootLog = tail(boot.Lines, 15)
		}
	}

	if !running {
		note("problem", "It is not running", "Its last output is under logs. Start it with: container start "+name)
	} else {
		if memory := d.Container.MemoryBytes; memory != nil && d.Container.MemoryLimit > 0 {
			if used := float64(*memory) / float64(d.Container.MemoryLimit); used > 0.9 {
				note("warning", fmt.Sprintf("It is using %.0f%% of its memory", used*100), "Recreate it with a higher --memory limit")
			}
		}
		for _, port := range d.Container.Ports {
			if port.Protocol != "tcp" || d.Container.Address == "" {
				continue
			}
			if dials(ctx, net.JoinHostPort(d.Container.Address, strconv.Itoa(port.Container))) {
				note("ok", fmt.Sprintf("Port %d accepts connections, on this Mac at localhost:%d", port.Container, port.Host), "")
			} else {
				note("problem", fmt.Sprintf("Nothing accepts connections on port %d inside the container", port.Container),
					"The program may still be starting, listen on another port, or listen only on 127.0.0.1. It has to listen on 0.0.0.0")
			}
		}
	}
	if len(d.Findings) == 0 {
		note("ok", "It is running and nothing looks wrong", "")
	}
	return d, nil
}

func tail(lines []string, n int) []string {
	if len(lines) > n {
		return lines[len(lines)-n:]
	}
	return lines
}

// Event is one change in the fleet.
type Event struct {
	Time      time.Time `json:"time"`
	Type      string    `json:"type"` // created, started, stopped, removed
	Container string    `json:"container"`
	Image     string    `json:"image,omitempty"`
}

// Events reports changes until ctx ends. The CLI has no event stream, so this
// compares listings.
func (o *Ops) Events(ctx context.Context, interval time.Duration, emit func(Event)) error {
	if interval <= 0 {
		interval = time.Second
	}
	var before map[string]Container
	for {
		list, err := o.List(ctx)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
		after := make(map[string]Container, len(list))
		for _, c := range list {
			after[c.Name] = c
		}
		if before != nil {
			for _, event := range diff(before, after, list, o.Now()) {
				emit(event)
			}
		}
		before = after
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(interval):
		}
	}
}

func diff(before, after map[string]Container, order []Container, at time.Time) []Event {
	var events []Event
	add := func(kind string, c Container) {
		events = append(events, Event{Time: at, Type: kind, Container: c.Name, Image: c.Image})
	}
	for name, c := range before {
		if _, still := after[name]; !still {
			add("removed", c)
		}
	}
	sort.Slice(events, func(i, j int) bool { return events[i].Container < events[j].Container })
	for _, c := range order {
		old, existed := before[c.Name]
		if !existed {
			add("created", c)
		}
		if c.State == old.State && c.StartedAt == old.StartedAt {
			continue
		}
		if c.State == "running" {
			add("started", c)
		} else if existed {
			add("stopped", c)
		}
	}
	return events
}

// Control starts, stops or restarts a container and returns its new summary.
func (o *Ops) Control(ctx context.Context, name string, action string) (Container, error) {
	c, err := o.find(ctx, name)
	if err != nil {
		return Container{}, err
	}
	steps := map[string][]string{"start": {"start"}, "stop": {"stop"}, "restart": {"stop", "start"}}[action]
	if steps == nil {
		return Container{}, fail(CodeInvalid, "", "action must be start, stop or restart, not %q", action)
	}
	running := c.State() == "running"
	for _, step := range steps {
		if step == "start" && running && action == "start" || step == "stop" && !running {
			continue // already there
		}
		if _, err := o.command(ctx, nil, step, name); err != nil {
			return Container{}, AsError(err)
		}
	}
	if c, err = o.find(ctx, name); err != nil {
		return Container{}, err
	}
	return summarize(c), nil
}
