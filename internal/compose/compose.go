// Package compose runs Compose files on Apple's `container` CLI, which has no
// Compose support of its own. It reads the file, turns each service into
// `container` commands, and takes care of what lies between them: networks,
// start order, health checks, and services finding each other by name.
package compose

import (
	"fmt"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"gopkg.in/yaml.v3"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// Filenames are the Compose file names looked for in a directory, in order.
var Filenames = []string{"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}

// Project is a parsed Compose file.
type Project struct {
	Name     string
	File     string
	Dir      string // relative paths in the file start here
	Services []Service
	Networks map[string]Network
	Volumes  map[string]Volume
	// Warnings lists what the file asks for that will not happen.
	Warnings []string

	implicit map[string]Volume // used by a service without being declared
}

type Network struct {
	Name     string // as the CLI knows it
	External bool
	Internal bool
	Subnet   string
}

type Volume struct {
	Name     string
	External bool
}

// Service is one Compose service.
type Service struct {
	Name          string
	Image         string
	Build         string // context directory
	Dockerfile    string
	BuildArgs     []string
	BuildTarget   string
	ContainerName string
	Ports         []string // "published:target[/proto]"
	Environment   []string // "KEY=VALUE", or "KEY" to pass the Mac's value on
	EnvFiles      []string
	Volumes       []string // "source:target[:ro]"
	Tmpfs         []string
	Networks      []string // keys of Project.Networks
	NetworkMode   string   // "none", or empty
	ExtraHosts    []string // "name:address"
	Entrypoint    []string
	Command       []string
	WorkingDir    string
	User          string
	CPUs          int
	Memory        string
	ShmSize       string
	Platform      string
	Init          bool
	ReadOnly      bool
	CapAdd        []string
	CapDrop       []string
	Labels        []string
	DNS           []string
	DependsOn     []string
	Conditions    map[string]string // by dependency; empty means "started"
	Healthcheck   *Healthcheck
	Profiles      []string
	Restart       string
}

// Healthcheck is a command that succeeds once a service is ready for use.
type Healthcheck struct {
	Test        []string
	Interval    time.Duration
	Timeout     time.Duration
	StartPeriod time.Duration
	Retries     int
}

const (
	conditionHealthy   = "service_healthy"
	conditionCompleted = "service_completed_successfully"
)

// ContainerNameFor returns the name of a service's container: container_name, or
// "<project>-<service>".
func (p Project) ContainerNameFor(service Service) string {
	if name := strings.TrimSpace(service.ContainerName); name != "" {
		return name
	}
	if p.Name == "" {
		return service.Name
	}
	return p.Name + "-" + service.Name
}

// Owns reports whether a container was made for a service of this project. A
// container that merely has the name of one is somebody else's.
func (p Project) Owns(service Service, c containercli.Container) bool {
	labels := c.Configuration.Labels
	return c.Name() == p.ContainerNameFor(service) && labels[labelProject] == p.Name && labels[labelService] == service.Name
}

// Service looks up a service by name.
func (p Project) Service(name string) (Service, bool) {
	for _, service := range p.Services {
		if service.Name == name {
			return service, true
		}
	}
	return Service{}, false
}

// Discover finds a Compose file in dir or the folders above it, as `docker
// compose` does. It stops at the home folder.
func Discover(dir string) (string, bool) {
	home, _ := os.UserHomeDir()
	for {
		for _, name := range Filenames {
			path := filepath.Join(dir, name)
			if info, err := os.Stat(path); err == nil && !info.IsDir() {
				return path, true
			}
		}
		parent := filepath.Dir(dir)
		if parent == dir || dir == home {
			return "", false
		}
		dir = parent
	}
}

// Load reads a Compose file. Variables come from the environment, then from .env
// next to the file.
func Load(path string) (Project, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return Project{}, err
	}
	dir := filepath.Dir(path)
	dotenv := readEnvFile(filepath.Join(dir, ".env"))
	lookup := func(name string) (string, bool) {
		if value, ok := os.LookupEnv(name); ok {
			return value, true
		}
		value, ok := dotenv[name]
		return value, ok
	}
	project, err := parse(data, dir, lookup)
	if err != nil {
		return Project{}, fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	project.File = path
	for _, name := range []string{"compose.override.yaml", "compose.override.yml", "docker-compose.override.yml", "docker-compose.override.yaml"} {
		if _, err := os.Stat(filepath.Join(dir, name)); err == nil {
			project.warn("%s is not read", name)
		}
	}
	return project, nil
}

// Parse decodes Compose YAML without a file: no .env, and relative paths stay
// relative.
func Parse(data []byte) (Project, error) {
	return parse(data, "", os.LookupEnv)
}

func (p *Project) warn(format string, args ...any) {
	if message := fmt.Sprintf(format, args...); !slices.Contains(p.Warnings, message) {
		p.Warnings = append(p.Warnings, message)
	}
}

func projectName(value string, dir string) string {
	if value == "" {
		value = filepath.Base(dir)
	}
	// Names may hold lowercase letters, digits, dashes and underscores.
	value = strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= '0' && r <= '9' || r == '-' || r == '_' {
			return r
		}
		return -1
	}, strings.ToLower(value))
	return strings.TrimLeft(value, "-_")
}

func parse(data []byte, dir string, lookup Variables) (Project, error) {
	var document yaml.Node
	if err := yaml.Unmarshal(data, &document); err != nil {
		return Project{}, err
	}
	project := Project{Dir: dir, Networks: map[string]Network{}, Volumes: map[string]Volume{}, implicit: map[string]Volume{}}
	if len(document.Content) == 0 {
		return project, nil
	}
	missing := func(name string) { project.warn("the variable %s is not set, so it is empty", name) }
	if err := interpolateNode(document.Content[0], lookup, missing); err != nil {
		return Project{}, err
	}
	top := fields(document.Content[0])
	project.Name = projectName(text(top["name"]), dir)
	if dir == "" && text(top["name"]) == "" {
		project.Name = ""
	} else if project.Name == "" {
		// Without a name, containers and volumes would get names as plain as "db",
		// which could belong to anything.
		return Project{}, fmt.Errorf("the project has no usable name. Add one at the top of the file, such as name: shop")
	}
	for _, key := range []string{"include", "secrets", "configs"} {
		if top[key] != nil {
			project.warn("%s is not supported", key)
		}
	}

	for _, entry := range pairs(top["networks"]) {
		options := fields(entry.value)
		network := Network{Name: project.scoped(entry.key), Internal: text(options["internal"]) == "true"}
		network.External, network.Name = external(options, entry.key, network.Name)
		if ipam := items(fields(options["ipam"])["config"]); len(ipam) > 0 {
			network.Subnet = text(fields(ipam[0])["subnet"])
		}
		project.Networks[entry.key] = network
	}
	for _, entry := range pairs(top["volumes"]) {
		options := fields(entry.value)
		volume := Volume{Name: project.scoped(entry.key)}
		volume.External, volume.Name = external(options, entry.key, volume.Name)
		project.Volumes[entry.key] = volume
	}

	services := top["services"]
	if services == nil {
		return project, nil
	}
	if resolve(services).Kind != yaml.MappingNode {
		return Project{}, fmt.Errorf("services must be a mapping")
	}
	for _, entry := range pairs(services) {
		service, err := project.decodeService(entry.key, entry.value)
		if err != nil {
			return Project{}, fmt.Errorf("service %s: %w", entry.key, err)
		}
		project.Services = append(project.Services, service)
	}
	for key, volume := range project.implicit {
		project.Volumes[key] = volume
	}
	for _, service := range project.Services {
		for _, name := range service.DependsOn {
			if _, ok := project.Service(name); !ok {
				return Project{}, fmt.Errorf("service %s depends on %s, which does not exist", service.Name, name)
			}
		}
	}
	return project, nil
}

// scoped is how a name from the file appears outside it.
func (p *Project) scoped(name string) string {
	if p.Name == "" {
		return name
	}
	return p.Name + "_" + name
}

func external(options map[string]*yaml.Node, key string, scoped string) (bool, string) {
	name := text(options["name"])
	flag := options["external"]
	isExternal := flag != nil && text(flag) != "false"
	if nested := text(fields(flag)["name"]); nested != "" {
		name = nested
	}
	switch {
	case name != "":
		return isExternal, name
	case isExternal:
		return true, key
	}
	return false, scoped
}

// unsupported options change how a service behaves, so leaving them out should
// not be a surprise.
var unsupported = map[string]string{
	"privileged": "", "devices": "", "gpus": "", "pid": "", "ipc": "", "links": "", "extends": "", "secrets": "", "configs": "", "sysctls": "", "security_opt": "",
	"restart": "containers do not come back by themselves",
}

var validName = regexp.MustCompile(`^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$`)

func (p *Project) decodeService(name string, node *yaml.Node) (Service, error) {
	f := fields(node)
	if f == nil {
		return Service{}, fmt.Errorf("it is empty")
	}
	// Names end up in file names and commands.
	if !validName.MatchString(name) {
		return Service{}, fmt.Errorf("a service name uses letters, digits, dots, dashes and underscores")
	}
	if container := text(f["container_name"]); container != "" && !validName.MatchString(container) {
		return Service{}, fmt.Errorf("container_name %q is not a valid name", container)
	}
	s := Service{
		Name:          name,
		Image:         text(f["image"]),
		ContainerName: text(f["container_name"]),
		Restart:       text(f["restart"]),
		WorkingDir:    text(f["working_dir"]),
		User:          text(f["user"]),
		Platform:      text(f["platform"]),
		Init:          text(f["init"]) == "true",
		ReadOnly:      text(f["read_only"]) == "true",
		CapAdd:        texts(f["cap_add"]),
		CapDrop:       texts(f["cap_drop"]),
		Tmpfs:         texts(f["tmpfs"]),
		DNS:           texts(f["dns"]),
		Profiles:      texts(f["profiles"]),
		Labels:        assignments(f["labels"]),
		Environment:   assignments(f["environment"]),
		Entrypoint:    command(f["entrypoint"]),
		Command:       command(f["command"]),
		ShmSize:       size(text(f["shm_size"])),
	}
	for key, reason := range unsupported {
		value := text(f[key])
		if f[key] == nil || value == "no" || value == "false" {
			continue
		}
		if reason != "" {
			p.warn("%s: %s is ignored, %s", name, key, reason)
		} else {
			p.warn("%s: %s is not supported", name, key)
		}
	}
	slices.Sort(p.Warnings)

	if build := f["build"]; build != nil {
		options := fields(build)
		s.Build = text(build)
		if options != nil {
			s.Build = text(options["context"])
			if s.Build == "" {
				s.Build = "."
			}
			s.Dockerfile = text(options["dockerfile"])
			s.BuildTarget = text(options["target"])
			s.BuildArgs = assignments(options["args"])
		}
		s.Build = p.path(s.Build)
	}
	if s.Image == "" && s.Build == "" {
		return Service{}, fmt.Errorf("it needs an image or a build")
	}

	var err error
	if s.Ports, err = p.decodePorts(name, f["ports"]); err != nil {
		return Service{}, err
	}
	if s.Volumes, err = p.decodeVolumes(name, f["volumes"], &s); err != nil {
		return Service{}, err
	}
	for _, item := range oneOrMany(f["env_file"]) {
		path, required := text(item), true
		if options := fields(item); options != nil {
			path, required = text(options["path"]), text(options["required"]) != "false"
		}
		path = p.path(path)
		if _, err := os.Stat(path); err != nil && !required {
			continue
		}
		s.EnvFiles = append(s.EnvFiles, path)
	}

	limits := fields(fields(fields(f["deploy"])["resources"])["limits"])
	s.Memory = size(first(text(f["mem_limit"]), text(limits["memory"])))
	if cpus := first(text(f["cpus"]), text(limits["cpus"])); cpus != "" {
		value, err := strconv.ParseFloat(cpus, 64)
		if err != nil {
			return Service{}, fmt.Errorf("cpus is not a number: %s", cpus)
		}
		s.CPUs = max(int(math.Ceil(value)), 1) // a VM has whole CPUs
	}
	if replicas := text(fields(f["deploy"])["replicas"]); replicas != "" && replicas != "1" {
		p.warn("%s: one container runs, not %s", name, replicas)
	}

	switch mode := text(f["network_mode"]); mode {
	case "":
		s.Networks = names(f["networks"])
		if len(s.Networks) == 0 {
			s.Networks = []string{"default"}
		}
		for _, network := range s.Networks {
			if _, ok := p.Networks[network]; ok {
				continue
			}
			if network != "default" && len(p.Networks) > 0 {
				return Service{}, fmt.Errorf("network %s is not defined", network)
			}
			p.Networks[network] = Network{Name: p.scoped(network)}
		}
	case "none":
		s.NetworkMode = mode
	default:
		p.warn("%s: network_mode %s is not supported", name, mode)
		s.Networks = []string{"default"}
		if _, ok := p.Networks["default"]; !ok {
			p.Networks["default"] = Network{Name: p.scoped("default")}
		}
	}
	for _, entry := range assignments(f["extra_hosts"]) {
		host, address, ok := strings.Cut(entry, "=")
		if !ok {
			host, address, _ = strings.Cut(entry, ":")
		}
		s.ExtraHosts = append(s.ExtraHosts, host+":"+address)
	}

	s.DependsOn = names(f["depends_on"])
	for _, entry := range pairs(f["depends_on"]) {
		if condition := text(fields(entry.value)["condition"]); condition != "" && condition != "service_started" {
			if s.Conditions == nil {
				s.Conditions = map[string]string{}
			}
			s.Conditions[entry.key] = condition
		}
	}
	if s.Healthcheck, err = healthcheck(f["healthcheck"]); err != nil {
		return Service{}, err
	}
	p.adaptPostgres(&s)
	return s, nil
}

// adaptPostgres works around a difference that breaks a very common setup.
// Volumes here are ext4 disks with a lost+found folder in them, and PostgreSQL
// before version 18 refuses to start in a folder that is not empty.
func (p *Project) adaptPostgres(s *Service) {
	const data = "/var/lib/postgresql/data"
	if !strings.Contains(s.Image, "postgres") && !strings.Contains(s.Image, "postgis") && !strings.Contains(s.Image, "pgvector") {
		return
	}
	if slices.ContainsFunc(s.Environment, func(e string) bool { return strings.HasPrefix(e, "PGDATA=") }) {
		return
	}
	for _, volume := range s.Volumes {
		source, target, _ := strings.Cut(volume, ":")
		if strings.TrimSuffix(target, ":ro") == data && !strings.HasPrefix(source, "/") {
			s.Environment = append(s.Environment, "PGDATA="+data+"/pgdata")
		}
	}
}

func healthcheck(node *yaml.Node) (*Healthcheck, error) {
	f := fields(node)
	if f == nil || text(f["disable"]) == "true" {
		return nil, nil
	}
	check := Healthcheck{Interval: 30 * time.Second, Timeout: 30 * time.Second, Retries: 3}
	if test := resolve(f["test"]); test != nil && test.Kind == yaml.ScalarNode {
		check.Test = []string{"/bin/sh", "-c", test.Value}
	} else if words := texts(f["test"]); len(words) > 1 {
		switch words[0] {
		case "CMD":
			check.Test = words[1:]
		case "CMD-SHELL":
			check.Test = []string{"/bin/sh", "-c", words[1]}
		}
	}
	if len(check.Test) == 0 {
		return nil, nil
	}
	for key, target := range map[string]*time.Duration{"interval": &check.Interval, "timeout": &check.Timeout, "start_period": &check.StartPeriod} {
		if value := text(f[key]); value != "" {
			duration, err := time.ParseDuration(value)
			if err != nil {
				return nil, fmt.Errorf("healthcheck %s: %w", key, err)
			}
			if duration > 0 { // zero means the default, as in Docker
				*target = duration
			}
		}
	}
	if value := text(f["retries"]); value != "" {
		retries, err := strconv.Atoi(value)
		if err != nil {
			return nil, fmt.Errorf("healthcheck retries is not a number: %s", value)
		}
		check.Retries = retries
	}
	return &check, nil
}

// path makes a path from the file absolute.
func (p *Project) path(value string) string {
	if value == "~" || strings.HasPrefix(value, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return home + value[1:]
		}
	}
	if value == "" || p.Dir == "" || filepath.IsAbs(value) || strings.Contains(value, "://") {
		return value
	}
	return filepath.Join(p.Dir, value)
}

func (p *Project) decodePorts(service string, node *yaml.Node) ([]string, error) {
	var out []string
	for _, item := range items(node) {
		value, protocol := text(item), ""
		if f := fields(item); f != nil {
			value = text(f["target"])
			if published := text(f["published"]); published != "" {
				value = published + ":" + value
			}
			if ip := text(f["host_ip"]); ip != "" {
				value = ip + ":" + value
			}
			protocol = text(f["protocol"])
		}
		if spec, proto, ok := strings.Cut(value, "/"); ok {
			value, protocol = spec, proto
		}
		if !strings.Contains(value, ":") {
			p.warn("%s: port %s is published as %s, not on a random port", service, value, value)
			value += ":" + value
		}
		suffix := ""
		if protocol != "" && protocol != "tcp" {
			suffix = "/" + protocol
		}
		mappings, err := expandRange(value)
		if err != nil {
			return nil, err
		}
		for _, mapping := range mappings {
			out = append(out, mapping+suffix)
		}
	}
	return out, nil
}

// expandRange turns "3000-3002:4000-4002" into three mappings.
func expandRange(value string) ([]string, error) {
	i := strings.LastIndexByte(value, ':')
	host, target := value[:i], value[i+1:]
	prefix := ""
	if j := strings.LastIndexByte(host, ':'); j >= 0 {
		prefix, host = host[:j+1], host[j+1:]
	}
	span := func(text string) (int, int, error) {
		low, high, isRange := strings.Cut(text, "-")
		from, err := strconv.Atoi(low)
		if err != nil {
			return 0, 0, fmt.Errorf("bad port %q", value)
		}
		if !isRange {
			return from, from, nil
		}
		to, err := strconv.Atoi(high)
		if err != nil || to < from {
			return 0, 0, fmt.Errorf("bad port range %q", value)
		}
		return from, to, nil
	}
	hostFrom, hostTo, err := span(host)
	if err != nil {
		return nil, err
	}
	targetFrom, targetTo, err := span(target)
	if err != nil {
		return nil, err
	}
	if hostTo-hostFrom != targetTo-targetFrom {
		return nil, fmt.Errorf("the port ranges in %q have different lengths", value)
	}
	var out []string
	for n := 0; n <= hostTo-hostFrom; n++ {
		out = append(out, fmt.Sprintf("%s%d:%d", prefix, hostFrom+n, targetFrom+n))
	}
	return out, nil
}

func (p *Project) decodeVolumes(service string, node *yaml.Node, s *Service) ([]string, error) {
	var out []string
	for _, item := range items(node) {
		source, target, readOnly, bind := "", "", false, false
		if f := fields(item); f != nil {
			source, target, readOnly, bind = text(f["source"]), text(f["target"]), text(f["read_only"]) == "true", text(f["type"]) == "bind"
			if text(f["type"]) == "tmpfs" {
				s.Tmpfs = append(s.Tmpfs, target)
				continue
			}
		} else {
			parts := strings.Split(text(item), ":")
			switch len(parts) {
			case 1:
				target = parts[0]
			default:
				source, target = parts[0], parts[1]
				for _, option := range strings.Split(strings.Join(parts[2:], ","), ",") {
					readOnly = readOnly || option == "ro"
				}
			}
		}
		if target == "" {
			return nil, fmt.Errorf("a volume has no path inside the container")
		}
		switch {
		case source == "":
			key := service + "_" + strings.Trim(strings.ReplaceAll(target, "/", "_"), "_")
			source = p.scoped(key)
			p.implicit[key] = Volume{Name: source}
		case bind || strings.ContainsAny(source[:1], "./~"):
			source = p.path(source)
		default:
			volume, ok := p.Volumes[source]
			if !ok {
				if len(p.Volumes) > 0 {
					return nil, fmt.Errorf("volume %s is not defined", source)
				}
				volume = Volume{Name: p.scoped(source)}
				p.implicit[source] = volume
			}
			source = volume.Name
		}
		mount := source + ":" + target
		if readOnly {
			mount += ":ro"
		}
		out = append(out, mount)
	}
	return out, nil
}

// size converts "512m", "1gb" and "1073741824" to what the CLI accepts.
func size(value string) string {
	value = strings.ToUpper(strings.TrimSpace(value))
	if value == "" {
		return ""
	}
	if n, err := strconv.ParseInt(value, 10, 64); err == nil {
		return strconv.FormatInt(max(n>>20, 1), 10) + "M"
	}
	if strings.HasSuffix(value, "B") && len(value) > 2 {
		value = strings.TrimSuffix(strings.TrimSuffix(value, "B"), "I")
	}
	return value
}

func first(values ...string) string {
	for _, value := range values {
		if value != "" {
			return value
		}
	}
	return ""
}
