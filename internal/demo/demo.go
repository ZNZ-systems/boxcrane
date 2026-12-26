// Package demo is a made-up fleet of containers, so people can try the interface
// without installing anything and screenshots never show a real machine. It
// implements the same client the real CLI does, and actions really change it.
package demo

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pzep1/boxcrane/internal/compose"
	"github.com/pzep1/boxcrane/internal/containercli"
	"github.com/pzep1/boxcrane/internal/ops"
)

// load describes how a pretend container behaves over time.
type load struct {
	cpu, cpuSwing float64 // percent of one core, and how much it varies
	memory        float64 // bytes
	receive, send float64 // bytes per second
	read, write   float64
	processes     int
	period        float64 // seconds for one slow swell
}

type item struct {
	container containercli.Container
	load      load
	// totals are the counters the real CLI reports: they only ever grow.
	cpuUsec, receive, send, read, write float64
}

// Client is the pretend container CLI.
type Client struct {
	mu       sync.Mutex
	items    []*item
	images   []containercli.Image
	volumes  []containercli.Volume
	networks []containercli.NetworkResource
	machines []containercli.Machine
	stopped  bool
	builder  bool
	last     time.Time
	started  time.Time
	nextIP   int
	// Now can be replaced to render frames faster than real time.
	Now func() time.Time
}

const (
	mb = 1 << 20
	gb = 1 << 30
)

// New returns a small shop: a web tier, its data stores, workers, monitoring,
// and an agent busy in a sandbox.
func New() *Client { return NewAt(time.Now) }

// NewAt is New with a clock of the caller's choosing.
func NewAt(clock func() time.Time) *Client {
	c := &Client{Now: clock, nextIP: 10}
	now := c.Now()
	c.last, c.started = now, now

	add := func(name, image string, age time.Duration, state string, memory float64, l load, edit func(*containercli.ContainerConfiguration)) {
		k := c.container(name, image, now.Add(-age), state, int64(memory))
		if edit != nil {
			edit(&k.Configuration)
		}
		it := &item{container: k, load: l}
		if state == "running" {
			up := min(age.Seconds(), 40000)
			it.cpuUsec, it.receive, it.send = l.cpu*1e4*up, l.receive*up, l.send*up
			it.read, it.write = l.read*up, l.write*up
		}
		c.items = append(c.items, it)
	}
	port := func(host, inside int) func(*containercli.ContainerConfiguration) {
		return func(k *containercli.ContainerConfiguration) {
			k.PublishedPorts = []containercli.Port{{HostAddress: "0.0.0.0", HostPort: host, ContainerPort: inside, Proto: "tcp"}}
		}
	}
	volume := func(k *containercli.ContainerConfiguration, name, path string) {
		k.Mounts = append(k.Mounts, containercli.Mount{
			Destination: path, Source: "/volumes/" + name + "/volume.img",
			Type: map[string]any{"volume": map[string]any{"name": name}},
		})
	}

	add("web", "ghcr.io/harbor/shop-web:2.14", 3*time.Hour, "running", gb, load{cpu: 34, cpuSwing: 18, memory: 286 * mb, receive: 210e3, send: 940e3, processes: 12, period: 19}, func(k *containercli.ContainerConfiguration) {
		port(8080, 3000)(k)
		k.InitProcess = containercli.InitProcess{Executable: "node", Arguments: []string{"server.js"}, WorkingDirectory: "/app", Environment: []string{"NODE_ENV=production", "API_URL=http://api:8000", "SESSION_SECRET=not-a-real-secret"}}
	})
	add("api", "ghcr.io/harbor/shop-api:2.14", 3*time.Hour, "running", 2*gb, load{cpu: 71, cpuSwing: 34, memory: 412 * mb, receive: 640e3, send: 380e3, processes: 24, period: 13}, func(k *containercli.ContainerConfiguration) {
		port(8000, 8000)(k)
		k.InitProcess = containercli.InitProcess{Executable: "/app/api", Arguments: []string{"--listen", "0.0.0.0:8000"}, WorkingDirectory: "/app", Environment: []string{"DATABASE_URL=postgres://postgres:5432/shop", "REDIS_URL=redis://redis:6379", "STRIPE_API_KEY=not-a-real-key", "LOG_LEVEL=info"}}
	})
	for _, it := range c.items { // web and api are the services of Project
		it.container.Configuration.Labels = map[string]string{
			"com.docker.compose.project": "shop", "com.docker.compose.service": it.container.Name(),
		}
	}
	add("worker", "ghcr.io/harbor/shop-worker:2.14", 3*time.Hour, "running", 2*gb, load{cpu: 58, cpuSwing: 52, memory: 198 * mb, receive: 90e3, send: 60e3, processes: 8, period: 7}, nil)
	add("postgres", "docker.io/library/postgres:18", 26*time.Hour, "running", 4*gb, load{cpu: 18, cpuSwing: 12, memory: 524 * mb, receive: 190e3, send: 720e3, read: 1.8e6, write: 3.1e6, processes: 14, period: 23}, func(k *containercli.ContainerConfiguration) {
		port(5432, 5432)(k)
		volume(k, "pgdata", "/var/lib/postgresql/data")
		k.InitProcess.Environment = []string{"POSTGRES_DB=shop", "POSTGRES_PASSWORD=not-a-real-password"}
	})
	add("redis", "docker.io/library/redis:8-alpine", 26*time.Hour, "running", 512*mb, load{cpu: 6, cpuSwing: 3, memory: 64 * mb, receive: 120e3, send: 150e3, write: 40e3, processes: 5, period: 11}, func(k *containercli.ContainerConfiguration) {
		volume(k, "redis-data", "/data")
	})
	add("grafana", "docker.io/grafana/grafana:13.0", 5*24*time.Hour, "running", gb, load{cpu: 3, cpuSwing: 2, memory: 142 * mb, receive: 12e3, send: 48e3, processes: 19, period: 31}, port(3001, 3000))
	add("sbx-swift-otter", "docker.io/library/python:3.14-slim", 11*time.Minute, "running", 2*gb, load{cpu: 42, cpuSwing: 58, memory: 96 * mb, receive: 30e3, send: 4e3, write: 800e3, processes: 4, period: 9}, func(k *containercli.ContainerConfiguration) {
		k.Labels = map[string]string{
			"dev.boxcrane.sandbox": "true", "dev.boxcrane.owner": "claude-code",
			"dev.boxcrane.purpose": "fix the flaky checkout test",
			"dev.boxcrane.expires": now.Add(49 * time.Minute).UTC().Format(time.RFC3339),
		}
		k.InitProcess.WorkingDirectory = ops.Workspace
		k.Mounts = []containercli.Mount{{Source: "/Users/you/shop", Destination: ops.Workspace}}
	})
	add("migrate", "ghcr.io/harbor/shop-api:2.14", 3*time.Hour, "stopped", gb, load{}, nil)

	for _, image := range []struct {
		name string
		size int64
		age  time.Duration
	}{
		{"docker.io/grafana/grafana:13.0", 188 * mb, 9 * 24 * time.Hour}, {"docker.io/library/postgres:18", 164 * mb, 12 * 24 * time.Hour},
		{"docker.io/library/python:3.14-slim", 46 * mb, 6 * 24 * time.Hour}, {"docker.io/library/redis:8-alpine", 18 * mb, 20 * 24 * time.Hour},
		{"ghcr.io/harbor/shop-api:2.14", 71 * mb, 3 * time.Hour}, {"ghcr.io/harbor/shop-web:2.14", 124 * mb, 3 * time.Hour},
		{"ghcr.io/harbor/shop-worker:2.14", 88 * mb, 3 * time.Hour}, {"ghcr.io/harbor/shop-api:2.13", 70 * mb, 8 * 24 * time.Hour},
	} {
		c.images = append(c.images, c.image(image.name, image.size, now.Add(-image.age)))
	}
	for name, size := range map[string]int64{"pgdata": 20 * gb, "redis-data": 2 * gb, "old-uploads": 8 * gb} {
		c.volumes = append(c.volumes, containercli.Volume{ID: name, Configuration: containercli.VolumeConfiguration{
			Name: name, Driver: "local", Format: "ext4", SizeInBytes: size, CreationDate: stamp(now.Add(-26 * time.Hour)),
		}})
	}
	c.networks = []containercli.NetworkResource{{ID: "default", Configuration: containercli.NetworkConfiguration{
		Name: "default", Mode: "nat", Plugin: "container-network-vmnet", CreationDate: stamp(now.Add(-40 * 24 * time.Hour)),
	}, Status: containercli.NetworkStatus{IPv4Gateway: "192.168.64.1", IPv4Subnet: "192.168.64.0/24"}}}
	return c
}

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339) }

func (c *Client) container(name, image string, created time.Time, state string, memory int64) containercli.Container {
	k := containercli.Container{
		ID: name,
		Configuration: containercli.ContainerConfiguration{
			ID: name, CreationDate: stamp(created), Image: containercli.ImageRef{Reference: image},
			Platform:       containercli.Platform{OS: "linux", Architecture: "arm64", Variant: "v8"},
			Networks:       []containercli.Network{{Network: "default"}},
			Resources:      containercli.Resources{CPUs: 4, MemoryInBytes: memory},
			RuntimeHandler: "container-runtime-linux",
			InitProcess:    containercli.InitProcess{Executable: "/docker-entrypoint.sh", WorkingDirectory: "/", Environment: []string{"PATH=/usr/local/bin:/usr/bin:/bin"}},
		},
		Status: containercli.ContainerStatus{State: state},
	}
	if state == "running" {
		c.boot(&k, created)
	}
	return k
}

func (c *Client) boot(k *containercli.Container, at time.Time) {
	c.nextIP++
	k.Status = containercli.ContainerStatus{State: "running", StartedDate: stamp(at), Networks: []containercli.Network{{
		Network: "default", Hostname: k.Name(), IPv4Address: fmt.Sprintf("192.168.64.%d/24", c.nextIP), IPv4Gateway: "192.168.64.1",
	}}}
}

func (c *Client) image(name string, size int64, created time.Time) containercli.Image {
	digest := fmt.Sprintf("sha256:%064x", hash(name))
	return containercli.Image{
		ID: digest[7:],
		Configuration: containercli.ImageConfiguration{
			Name: name, CreationDate: stamp(created), Descriptor: containercli.Descriptor{Digest: digest, Size: size},
		},
		Variants: []containercli.ImageVariant{{Digest: digest, Size: size, Platform: containercli.Platform{OS: "linux", Architecture: "arm64", Variant: "v8"}}},
	}
}

func hash(s string) uint64 {
	h := uint64(14695981039346656037)
	for i := 0; i < len(s); i++ {
		h = (h ^ uint64(s[i])) * 1099511628211
	}
	return h
}

// wave is smooth noise between -1 and 1 that never quite repeats.
func wave(seed uint64, t, period float64) float64 {
	phase := float64(seed%1000) / 159
	return 0.55*math.Sin(2*math.Pi*t/period+phase) + 0.3*math.Sin(2*math.Pi*t/(period*0.37)+phase*2) + 0.15*math.Sin(2*math.Pi*t/(period*0.13)+phase*3)
}

// advance moves the counters to the current moment.
func (c *Client) advance() time.Time {
	now := c.Now()
	step := now.Sub(c.last).Seconds()
	if step <= 0 {
		return now
	}
	c.last = now
	t := now.Sub(c.started).Seconds()
	for _, it := range c.items {
		if it.container.State() != "running" {
			continue
		}
		seed := hash(it.container.Name())
		busy := 1 + 0.7*wave(seed+7, t, it.load.period*0.8)
		it.cpuUsec += max(it.load.cpu+it.load.cpuSwing*wave(seed, t, it.load.period), 0.2) * 1e4 * step
		it.receive += it.load.receive * busy * step
		it.send += it.load.send * busy * step
		it.read += it.load.read * busy * step
		it.write += it.load.write * busy * step
	}
	return now
}

func (c *Client) Stats(context.Context, ...string) ([]containercli.Stat, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	t := c.advance().Sub(c.started).Seconds()
	var stats []containercli.Stat
	for _, it := range c.items {
		if it.container.State() != "running" {
			continue
		}
		name := it.container.Name()
		stats = append(stats, containercli.Stat{
			"id": name, "cpuUsageUsec": it.cpuUsec,
			"memoryUsageBytes": it.load.memory * (1 + 0.06*wave(hash(name)+3, t, it.load.period*2.3)),
			"memoryLimitBytes": float64(it.container.Configuration.Resources.MemoryInBytes),
			"networkRxBytes":   it.receive, "networkTxBytes": it.send, "blockReadBytes": it.read, "blockWriteBytes": it.write,
			"numProcesses": float64(it.load.processes),
		})
	}
	return stats, nil
}

func (c *Client) SystemStatus(context.Context) (containercli.SystemStatus, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.stopped {
		return containercli.SystemStatus{}, errors.New("the container services are not running")
	}
	return containercli.SystemStatus{Status: "running", APIServerAppName: "container-apiserver", APIServerVersion: "1.8.0", AppRoot: "/demo", InstallRoot: "/opt/homebrew/"}, nil
}

func (c *Client) SystemDiskUsage(context.Context) (containercli.SystemDiskUsage, error) {
	return containercli.SystemDiskUsage{
		Containers: containercli.DiskUsageCategory{SizeInBytes: 3 * gb, Reclaimable: 210 * mb},
		Images:     containercli.DiskUsageCategory{SizeInBytes: 769 * mb, Reclaimable: 70 * mb},
		Volumes:    containercli.DiskUsageCategory{SizeInBytes: 6 * gb, Reclaimable: 900 * mb},
	}, nil
}

func (c *Client) SystemVersion(context.Context) ([]containercli.SystemVersion, error) {
	return []containercli.SystemVersion{{AppName: "container", BuildType: "release", Version: "1.8.0"}}, nil
}

func (c *Client) SystemDNS(context.Context) ([]containercli.SystemDNSDomain, error) {
	return []containercli.SystemDNSDomain{{Name: "shop.test"}}, nil
}

func (c *Client) SystemProperties(context.Context) ([]containercli.SystemProperty, error) {
	return []containercli.SystemProperty{{ID: "container.cpus", Value: "4"}, {ID: "container.memory", Value: "1gb"}}, nil
}

func (c *Client) Containers(context.Context) ([]containercli.Container, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	out := make([]containercli.Container, 0, len(c.items))
	for _, it := range c.items {
		out = append(out, it.container)
	}
	return out, nil
}

func (c *Client) Images(context.Context) ([]containercli.Image, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.Clone(c.images), nil
}

func (c *Client) Volumes(context.Context) ([]containercli.Volume, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.Clone(c.volumes), nil
}

func (c *Client) Networks(context.Context) ([]containercli.NetworkResource, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.Clone(c.networks), nil
}

func (c *Client) Machines(context.Context) ([]containercli.Machine, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.Clone(c.machines), nil
}

func (c *Client) Registries(context.Context) ([]containercli.RegistryLogin, error) {
	return []containercli.RegistryLogin{{Server: "ghcr.io", Username: "you"}}, nil
}

func (c *Client) BuilderStatus(context.Context) (containercli.BuilderStatus, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !c.builder {
		return containercli.BuilderStatus{}, nil
	}
	return containercli.BuilderStatus{Present: true, ID: "buildkit", StateValue: "running"}, nil
}

func (c *Client) find(name string) (*item, error) {
	for _, it := range c.items {
		if it.container.Name() == name {
			return it, nil
		}
	}
	return nil, fmt.Errorf("container %s not found", name)
}

func (c *Client) setState(name string, running bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.advance()
	it, err := c.find(name)
	if err != nil {
		return err
	}
	if running {
		c.boot(&it.container, c.Now())
		if it.load.memory == 0 {
			it.load = c.guessLoad(name)
		}
	} else {
		it.container.Status = containercli.ContainerStatus{State: "stopped", StartedDate: it.container.Status.StartedDate}
	}
	return nil
}

func (c *Client) guessLoad(name string) load {
	seed := hash(name)
	return load{
		cpu: 4 + float64(seed%40), cpuSwing: float64(seed % 20), memory: float64(40+seed%260) * mb,
		receive: float64(seed % 90e3), send: float64(seed % 120e3), processes: 1 + int(seed%9), period: 8 + float64(seed%17),
	}
}

func (c *Client) Start(_ context.Context, name string) error { return c.setState(name, true) }
func (c *Client) Stop(_ context.Context, name string) error  { return c.setState(name, false) }
func (c *Client) Kill(_ context.Context, name string) error  { return c.setState(name, false) }
func (c *Client) Restart(ctx context.Context, name string) error {
	return errors.Join(c.Stop(ctx, name), c.Start(ctx, name))
}

func (c *Client) RunImage(_ context.Context, image string, options containercli.ContainerLaunchOptions) error {
	return c.create(image, options, "running")
}

func (c *Client) CreateContainer(_ context.Context, image string, options containercli.ContainerLaunchOptions) error {
	return c.create(image, options, "stopped")
}

func (c *Client) create(image string, options containercli.ContainerLaunchOptions, state string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	name := options.Name
	for i, flag := range options.Flags {
		if flag == "--name" && i+1 < len(options.Flags) {
			name = options.Flags[i+1]
		}
	}
	if name == "" {
		name = fmt.Sprintf("demo-%d", len(c.items)+1)
	}
	if _, err := c.find(name); err == nil {
		return fmt.Errorf("container %s already exists", name)
	}
	k := c.container(name, image, c.Now(), state, gb)
	for i, flag := range options.Flags {
		if flag != "--publish" || i+1 >= len(options.Flags) {
			continue
		}
		host, inside, _ := strings.Cut(options.Flags[i+1], ":")
		hostPort, _ := strconv.Atoi(host)
		insidePort, _ := strconv.Atoi(strings.Split(inside, "/")[0])
		k.Configuration.PublishedPorts = append(k.Configuration.PublishedPorts, containercli.Port{HostPort: hostPort, ContainerPort: insidePort, Proto: "tcp"})
	}
	c.items = append(c.items, &item{container: k, load: c.guessLoad(name)})
	return nil
}

func (c *Client) DeleteContainer(_ context.Context, name string, force bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	it, err := c.find(name)
	if err != nil {
		return err
	}
	if it.container.State() == "running" && !force {
		return fmt.Errorf("container %s is running", name)
	}
	c.items = slices.DeleteFunc(c.items, func(other *item) bool { return other == it })
	return nil
}

func (c *Client) each(do func(*item)) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, it := range c.items {
		do(it)
	}
	return nil
}

func (c *Client) StopAll(context.Context) error {
	return c.each(func(it *item) { it.container.Status = containercli.ContainerStatus{State: "stopped"} })
}

func (c *Client) KillAll(ctx context.Context) error { return c.StopAll(ctx) }

func (c *Client) DeleteAllContainers(context.Context, bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.items = nil
	return nil
}

func (c *Client) PruneContainers(context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.items = slices.DeleteFunc(c.items, func(it *item) bool { return it.container.State() != "running" })
	return nil
}

func (c *Client) uses(match func(containercli.ContainerConfiguration) bool) bool {
	return slices.ContainsFunc(c.items, func(it *item) bool { return match(it.container.Configuration) })
}

func (c *Client) PullImage(_ context.Context, reference string) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.images = append(c.images, c.image(reference, int64(20+hash(reference)%200)*mb, c.Now()))
	return "Pulled " + reference, nil
}

func (c *Client) BuildImage(ctx context.Context, tag string, _ string) (string, error) {
	_, err := c.PullImage(ctx, tag)
	return "Built " + tag, err
}

func (c *Client) TagImage(ctx context.Context, _ string, target string) error {
	_, err := c.PullImage(ctx, target)
	return err
}

func (c *Client) DeleteImage(_ context.Context, name string, _ bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.uses(func(k containercli.ContainerConfiguration) bool { return k.Image.Reference == name }) {
		return fmt.Errorf("image %s is in use", name)
	}
	c.images = slices.DeleteFunc(c.images, func(i containercli.Image) bool { return i.Name() == name })
	return nil
}

func (c *Client) PruneImages(context.Context, bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.images = slices.DeleteFunc(c.images, func(i containercli.Image) bool {
		return !c.uses(func(k containercli.ContainerConfiguration) bool { return k.Image.Reference == i.Name() })
	})
	return nil
}

func (c *Client) CreateVolume(_ context.Context, name string, _ string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.volumes = append(c.volumes, containercli.Volume{ID: name, Configuration: containercli.VolumeConfiguration{Name: name, Driver: "local", Format: "ext4", SizeInBytes: 10 * gb, CreationDate: stamp(c.Now())}})
	return nil
}

func (c *Client) mounted(name string) bool {
	return c.uses(func(k containercli.ContainerConfiguration) bool {
		return slices.ContainsFunc(k.Mounts, func(m containercli.Mount) bool { return m.VolumeName() == name })
	})
}

func (c *Client) DeleteVolume(_ context.Context, name string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.mounted(name) {
		return fmt.Errorf("volume %s is in use", name)
	}
	c.volumes = slices.DeleteFunc(c.volumes, func(v containercli.Volume) bool { return v.Name() == name })
	return nil
}

func (c *Client) PruneVolumes(context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.volumes = slices.DeleteFunc(c.volumes, func(v containercli.Volume) bool { return !c.mounted(v.Name()) })
	return nil
}

func (c *Client) CreateNetwork(_ context.Context, name string, subnet string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.networks = append(c.networks, containercli.NetworkResource{ID: name, Configuration: containercli.NetworkConfiguration{Name: name, Mode: "nat", CreationDate: stamp(c.Now())}, Status: containercli.NetworkStatus{IPv4Subnet: subnet}})
	return nil
}

func (c *Client) DeleteNetwork(_ context.Context, name string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if name == "default" {
		return errors.New("the default network cannot be deleted")
	}
	c.networks = slices.DeleteFunc(c.networks, func(n containercli.NetworkResource) bool { return n.Name() == name })
	return nil
}

func (c *Client) PruneNetworks(context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.networks = slices.DeleteFunc(c.networks, func(n containercli.NetworkResource) bool { return n.Name() != "default" })
	return nil
}

func (c *Client) CreateMachine(_ context.Context, _ string, name string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if name == "" {
		name = "dev"
	}
	c.machines = append(c.machines, containercli.Machine{ID: name, Status: "running", Default: len(c.machines) == 0})
	return nil
}

func (c *Client) editMachine(name string, edit func(*containercli.Machine)) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	for i := range c.machines {
		if c.machines[i].Name() == name {
			edit(&c.machines[i])
		}
	}
	return nil
}

func (c *Client) SetDefaultMachine(_ context.Context, name string) error {
	c.mu.Lock()
	for i := range c.machines {
		c.machines[i].Default = false
	}
	c.mu.Unlock()
	return c.editMachine(name, func(m *containercli.Machine) { m.Default = true })
}

func (c *Client) SetMachine(context.Context, string, []string) error { return nil }

func (c *Client) StopMachine(_ context.Context, name string) error {
	return c.editMachine(name, func(m *containercli.Machine) { m.Status = "stopped" })
}

func (c *Client) DeleteMachine(_ context.Context, name string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.machines = slices.DeleteFunc(c.machines, func(m containercli.Machine) bool { return m.Name() == name })
	return nil
}

func (c *Client) set(field *bool, value bool) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	*field = value
	return nil
}

func (c *Client) StartBuilder(context.Context) error        { return c.set(&c.builder, true) }
func (c *Client) StopBuilder(context.Context) error         { return c.set(&c.builder, false) }
func (c *Client) DeleteBuilder(context.Context, bool) error { return c.set(&c.builder, false) }
func (c *Client) StartSystem(context.Context) error         { return c.set(&c.stopped, false) }
func (c *Client) StopSystem(context.Context) error          { return c.set(&c.stopped, true) }

// errDemo answers actions that only make sense on a real machine.
var errDemo = errors.New("this is a demo, so there is nothing real to do that with")

func (c *Client) PushImage(context.Context, string) (string, error)         { return "", errDemo }
func (c *Client) SaveImage(context.Context, string, string) (string, error) { return "", errDemo }
func (c *Client) LoadImage(context.Context, string) (string, error)         { return "", errDemo }
func (c *Client) LogoutRegistry(context.Context, string) error              { return errDemo }
func (c *Client) Copy(context.Context, string, string) error                { return errDemo }
func (c *Client) ExportContainer(context.Context, string, string) error     { return errDemo }
func (c *Client) RegistryLoginCommand(string, string) (*exec.Cmd, error)    { return nil, errDemo }
func (c *Client) CommandProcess([]string) (*exec.Cmd, error)                { return nil, errDemo }
func (c *Client) Command(context.Context, []string) (string, error)         { return "", errDemo }
func (c *Client) Exec(context.Context, string, string) (string, error)      { return "", errDemo }
func (c *Client) MachineShellCommand(string) (*exec.Cmd, error)             { return nil, errDemo }
func (c *Client) ShellCommand(string, string) (*exec.Cmd, error)            { return nil, errDemo }

// Stream pretends to pull, build or push, with a bit of a wait.
func (c *Client) Stream(ctx context.Context, args []string, emit func(string)) error {
	if len(args) == 0 {
		return errDemo
	}
	target := args[len(args)-1]
	steps := []string{"Resolving " + target, "Fetching 1 of 3 layers", "Fetching 2 of 3 layers", "Fetching 3 of 3 layers", "Unpacking"}
	switch {
	case args[0] == "build":
		for i, arg := range args {
			if arg == "--tag" && i+1 < len(args) {
				target = args[i+1]
			}
		}
		steps = []string{"#1 load build definition from Dockerfile", "#2 load metadata for the base image", "#3 COPY . /app", "#4 RUN make", "#5 exporting to image"}
	case args[0] != "image" || len(args) < 2 || args[1] != "pull":
		return errDemo
	}
	for _, step := range steps {
		emit(step)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(400 * time.Millisecond):
		}
	}
	_, err := c.PullImage(ctx, target)
	return err
}

func (c *Client) Top(_ context.Context, name string) (string, error) {
	return "PID   USER     TIME  COMMAND\n    1 app       0:42 " + name + "\n   17 app       0:08 " + name + ": worker 1\n   18 app       0:07 " + name + ": worker 2", nil
}

func inspect(value any, err error) (string, error) {
	if err != nil {
		return "", err
	}
	data, err := json.MarshalIndent(value, "", "  ")
	return string(data), err
}

func (c *Client) InspectContainer(_ context.Context, name string) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	it, err := c.find(name)
	if err != nil {
		return "", err
	}
	return inspect(it.container, nil)
}

func inspectNamed[T interface{ Name() string }](c *Client, items *[]T, name string) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, value := range *items {
		if value.Name() == name {
			return inspect(value, nil)
		}
	}
	return "", errors.New(name + " not found")
}

func (c *Client) InspectImage(_ context.Context, name string) (string, error) {
	return inspectNamed(c, &c.images, name)
}
func (c *Client) InspectVolume(_ context.Context, name string) (string, error) {
	return inspectNamed(c, &c.volumes, name)
}
func (c *Client) InspectNetwork(_ context.Context, name string) (string, error) {
	return inspectNamed(c, &c.networks, name)
}
func (c *Client) InspectMachine(_ context.Context, name string) (string, error) {
	return inspectNamed(c, &c.machines, name)
}

// LogsArgument makes the binary print pretend logs, because the full screen view
// hands the terminal to a process.
const LogsArgument = "__demo-logs"

func followLogs(name string) (*exec.Cmd, error) {
	binary, err := os.Executable()
	if err != nil {
		return nil, err
	}
	return exec.Command(binary, LogsArgument, name), nil
}

func (c *Client) FollowLogsCommand(name string, _ int) (*exec.Cmd, error) { return followLogs(name) }
func (c *Client) FollowMachineLogsCommand(name string, _ int) (*exec.Cmd, error) {
	return followLogs(name)
}
func (c *Client) FollowSystemLogsCommand(string) (*exec.Cmd, error) { return followLogs("system") }

func (c *Client) Logs(_ context.Context, name string, lines int) (string, error) {
	var out strings.Builder
	for i := range lines {
		out.WriteString(LogLine(name, i, c.Now()) + "\n")
	}
	return out.String(), nil
}

const bootLog = "[    0.000000] Linux version 6.18.56 (demo)\n[    0.041233] Memory: 1048576K available\n[    0.118420] virtio_net virtio0 eth0: link up\n[    0.203911] Run /sbin/vminitd as init process\n"

func (c *Client) BootLogs(context.Context, string, int) (string, error)        { return bootLog, nil }
func (c *Client) MachineBootLogs(context.Context, string, int) (string, error) { return bootLog, nil }
func (c *Client) MachineLogs(ctx context.Context, name string, n int) (string, error) {
	return c.Logs(ctx, name, n)
}
func (c *Client) SystemLogs(ctx context.Context, _ string) (string, error) {
	return c.Logs(ctx, "system", 40)
}

// LogLine is the n-th pretend log line of a container.
func LogLine(name string, n int, at time.Time) string {
	seed := hash(name + strconv.Itoa(n))
	clock := at.Format("15:04:05.000")
	routes := []string{"/", "/products", "/products/184", "/cart", "/checkout", "/api/orders", "/api/stock", "/health"}
	route := routes[seed%uint64(len(routes))]
	switch {
	case strings.Contains(name, "postgres"):
		lines := []string{"LOG:  checkpoint starting: time", "LOG:  checkpoint complete: wrote 412 buffers (2.5%)", "LOG:  automatic vacuum of table \"shop.public.orders\"", "LOG:  duration: 184.220 ms  statement: SELECT * FROM orders WHERE status = 'open'"}
		return clock + " UTC [58] " + lines[seed%4]
	case strings.Contains(name, "redis"):
		lines := []string{"* 100 changes in 300 seconds. Saving...", "* Background saving started by pid 212", "* DB saved on disk", "* Background saving terminated with success"}
		return fmt.Sprintf("1:M %s %s", clock, lines[n%4])
	case strings.Contains(name, "grafana"):
		lines := []string{"Completed cleanup jobs", "Update check succeeded", "Alert rule evaluated", "Dashboard provisioned"}
		return fmt.Sprintf("%s level=info msg=%q duration=%dms", clock, lines[seed%4], 3+seed%60)
	case strings.HasPrefix(name, "migrate"):
		return fmt.Sprintf("%s applied migration %04d", clock, n+1)
	case strings.Contains(name, "worker"):
		if seed%17 == 0 {
			return fmt.Sprintf("%s WARN  job %d is slow, still running after 5s", clock, 40000+n)
		}
		return fmt.Sprintf("%s INFO  job %d done in %dms queue=emails", clock, 40000+n, 20+seed%900)
	case seed%29 == 0:
		return fmt.Sprintf("%s ERROR %s failed: upstream timed out after 3000ms", clock, route)
	default:
		return fmt.Sprintf("%s INFO  GET %s 200 %dms", clock, route, 2+seed%80)
	}
}

// stoppedNow reports whether a container is there and not running, and so has
// nothing more to say.
func (c *Client) stoppedNow(name string) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	it, err := c.find(name)
	return err == nil && it.container.State() != "running"
}

// FollowLines makes up logs until ctx ends or the container stops: a page of them
// at once, then more at an uneven pace.
func (c *Client) FollowLines(ctx context.Context, name string, emit func(string)) {
	const page = 60
	for n := 0; ctx.Err() == nil; n++ {
		if n >= page {
			if c.stoppedNow(name) {
				return
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(time.Duration(80+hash(strconv.Itoa(n))%600) * time.Millisecond):
			}
		}
		emit(LogLine(name, n, time.Now()))
	}
}

// PrintLogs writes pretend logs until interrupted, for the full screen view.
func PrintLogs(name string) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	New().FollowLines(ctx, name, func(line string) {
		if _, err := fmt.Println(line); err != nil {
			cancel()
		}
	})
}

// Project is a Compose file that matches the pretend containers.
func Project() (compose.Project, error) {
	return compose.Parse([]byte(`
name: shop
services:
  web:
    container_name: web
    image: ghcr.io/harbor/shop-web:2.14
    ports: ["8080:3000"]
    depends_on: [api]
  api:
    container_name: api
    image: ghcr.io/harbor/shop-api:2.14
    ports: ["8000:8000"]
`))
}

// Activity is what the pretend agent has been doing.
func Activity() []ops.Activity {
	commands := []struct {
		text string
		exit int
		ms   int64
	}{
		{"pip install -r requirements.txt", 0, 8410}, {"pytest tests/test_checkout.py -q", 1, 3120},
		{"grep -rn 'sleep(' tests/", 0, 38}, {"pytest tests/test_checkout.py -q --count 20", 1, 41800},
		{"sed -n 40,80p shop/checkout.py", 0, 31}, {"pytest tests/test_checkout.py -q --count 50", 0, 96300}, {"pytest -q", 0, 74100},
	}
	at := time.Now().Add(-10 * time.Minute)
	var out []ops.Activity
	for _, c := range commands {
		out = append(out, ops.Activity{Time: at, Owner: "claude-code", Sandbox: "sbx-swift-otter", Command: c.text, ExitCode: c.exit, DurationMs: c.ms})
		at = at.Add(time.Duration(c.ms)*time.Millisecond + 20*time.Second)
	}
	return out
}
