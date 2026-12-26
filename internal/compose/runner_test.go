package compose

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/pzep1/boxcrane/internal/containercli"
)

// fakeCLI keeps track of containers and gives each start a new address, as the
// real one does.
type fakeCLI struct {
	t          *testing.T
	containers []containercli.Container
	calls      []string
	addresses  int
	fail       func(args []string) error
}

func (f *fakeCLI) list(context.Context) ([]containercli.Container, error) {
	return slices.Clone(f.containers), nil
}

func (f *fakeCLI) boot(c *containercli.Container, networks []string) {
	f.addresses++
	c.Status = containercli.ContainerStatus{State: "running"}
	for i, network := range networks {
		c.Status.Networks = append(c.Status.Networks, containercli.Network{
			Network: network, IPv4Address: fmt.Sprintf("10.%d.0.%d/24", i, f.addresses+1), IPv4Gateway: fmt.Sprintf("10.%d.0.1", i),
		})
	}
}

func (f *fakeCLI) exec(_ context.Context, args []string) (string, error) {
	f.calls = append(f.calls, strings.Join(args, " "))
	if f.fail != nil {
		if err := f.fail(args); err != nil {
			return "", err
		}
	}
	name := args[len(args)-1]
	index := slices.IndexFunc(f.containers, func(c containercli.Container) bool { return c.Name() == name })
	switch args[0] {
	case "run":
		c := containercli.Container{Configuration: containercli.ContainerConfiguration{Labels: map[string]string{}}}
		var networks []string
		for i, arg := range args {
			switch arg {
			case "--name":
				c.ID = args[i+1]
			case "--label":
				key, value, _ := strings.Cut(args[i+1], "=")
				c.Configuration.Labels[key] = value
			case "--network":
				networks = append(networks, args[i+1])
				c.Configuration.Networks = append(c.Configuration.Networks, containercli.Network{Network: args[i+1]})
			}
		}
		f.boot(&c, networks)
		f.containers = append(f.containers, c)
	case "start", "stop", "delete":
		if index < 0 {
			return "", errors.New("container " + name + " not found")
		}
		switch args[0] {
		case "start":
			var networks []string
			for _, network := range f.containers[index].Configuration.Networks {
				networks = append(networks, network.Network)
			}
			f.boot(&f.containers[index], networks)
		case "stop":
			f.containers[index].Status = containercli.ContainerStatus{State: "stopped"}
		case "delete":
			f.containers = slices.Delete(f.containers, index, index+1)
		}
	}
	return "", nil
}

func (f *fakeCLI) runs() []string {
	var out []string
	for _, call := range f.calls {
		if strings.HasPrefix(call, "run ") {
			out = append(out, strings.Fields(call)[3])
		}
	}
	return out
}

const shop = `
services:
  web: { image: nginx, depends_on: [api], networks: [front] }
  api: { image: api, depends_on: { db: { condition: service_healthy } }, networks: [front, back], extra_hosts: ["mac:host-gateway"] }
  db: { image: postgres, networks: [back], healthcheck: { test: ["CMD", "ready"], interval: 1ms } }
networks: { front: , back: { internal: true } }
volumes: { data: }
`

func newRunner(t *testing.T, text string) (Runner, *fakeCLI, *[]string) {
	t.Helper()
	cli := &fakeCLI{t: t}
	var steps []string
	return Runner{
		Project: parseTest(t, text, nil), Exec: cli.exec, List: cli.list, HostsDir: t.TempDir(),
		Progress: func(service, step string) { steps = append(steps, service+": "+step) },
	}, cli, &steps
}

func hostsOf(t *testing.T, r Runner, name string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(r.HostsDir, "shop", name))
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func TestUpStartsInOrderWithNamesResolving(t *testing.T) {
	r, cli, _ := newRunner(t, shop)
	if err := r.Up(context.Background()); err != nil {
		t.Fatal(err)
	}
	same(t, "started", cli.runs(), []string{"shop-db", "shop-api", "shop-web"})
	if !slices.Contains(cli.calls, "network create --internal shop_back") || !slices.Contains(cli.calls, "exec shop-db ready") {
		t.Fatalf("calls = %q", cli.calls)
	}
	api, web, db := hostsOf(t, r, "api"), hostsOf(t, r, "web"), hostsOf(t, r, "db")
	for _, want := range []string{" db shop-db\n", " web shop-web\n", " mac\n", "host.docker.internal"} {
		if !strings.Contains(api, want) {
			t.Errorf("api cannot find%q:\n%s", want, api)
		}
	}
	// Services that share no network must not see each other.
	if strings.Contains(web, "db") || strings.Contains(db, "web") {
		t.Errorf("web and db share no network:\n%s\n%s", web, db)
	}
}

func TestAddressesAreKnownBeforeADependentStarts(t *testing.T) {
	r, cli, _ := newRunner(t, shop)
	seen := ""
	cli.fail = func(args []string) error {
		if args[0] == "run" && args[3] == "shop-api" {
			seen = hostsOf(t, r, "api")
		}
		return nil
	}
	if err := r.Up(context.Background()); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(seen, "db shop-db") {
		t.Fatalf("api started without knowing where db is:\n%s", seen)
	}
}

func TestUpAgainChangesOnlyWhatChanged(t *testing.T) {
	ctx := context.Background()
	r, cli, steps := newRunner(t, shop)
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	cli.calls, *steps = nil, nil
	if err := r.Up(ctx); err != nil || len(cli.runs()) != 0 {
		t.Fatalf("a second up ran %q, %v", cli.runs(), err)
	}
	if _, err := cli.exec(ctx, []string{"stop", "shop-db"}); err != nil {
		t.Fatal(err)
	}
	*steps = nil
	changed := parseTest(t, strings.Replace(shop, "image: nginx", "image: nginx:2", 1), nil)
	r.Project = changed
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	same(t, "steps", *steps, []string{"db: started", "api: already running", "web: starting", "web: recreated"})
	// db came back with a new address, and api has to learn it.
	for _, c := range cli.containers {
		if c.Name() == "shop-db" && !strings.Contains(hostsOf(t, r, "api"), c.IP()+" db") {
			t.Fatalf("api has a stale address for db (%s):\n%s", c.IP(), hostsOf(t, r, "api"))
		}
	}
}

func TestHostsFileKeepsItsIdentity(t *testing.T) {
	path := filepath.Join(t.TempDir(), "hosts")
	if err := writeHosts(path, "a long first version\n"); err != nil {
		t.Fatal(err)
	}
	before, _ := os.Stat(path)
	if err := writeHosts(path, "short\n"); err != nil {
		t.Fatal(err)
	}
	after, _ := os.Stat(path)
	if !os.SameFile(before, after) {
		t.Fatal("the file was replaced, so containers that mounted it would not see changes")
	}
	if data, _ := os.ReadFile(path); string(data) != "short\n" {
		t.Fatalf("content = %q", data)
	}
}

func TestUnhealthyDependencyStopsTheRest(t *testing.T) {
	r, cli, _ := newRunner(t, strings.Replace(shop, "interval: 1ms", "interval: 1ms, timeout: 1ms, retries: 1", 1))
	ctx, cancel := context.WithCancel(context.Background())
	attempts := 0
	cli.fail = func(args []string) error {
		if args[0] != "exec" {
			return nil
		}
		if attempts++; attempts == 3 {
			cancel()
		}
		return errors.New("not ready")
	}
	if err := r.Up(ctx); err == nil {
		t.Fatal("up succeeded without a healthy database")
	}
	same(t, "started", cli.runs(), []string{"shop-db"})
}

func TestFailuresAreReported(t *testing.T) {
	r, cli, _ := newRunner(t, "services: { web: { build: ./app } }")
	cli.fail = func(args []string) error {
		if args[0] == "build" {
			return errors.New("exit status 1")
		}
		return nil
	}
	var build *BuildError
	if err := r.Up(context.Background()); !errors.As(err, &build) || build.Service != "web" {
		t.Fatalf("err = %v", err)
	}
	if len(cli.runs()) != 0 {
		t.Fatal("a container started from an image that failed to build")
	}
}

func TestDown(t *testing.T) {
	ctx := context.Background()
	r, cli, steps := newRunner(t, shop)
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	*steps, cli.calls = nil, nil
	if err := r.Down(ctx, false); err != nil {
		t.Fatal(err)
	}
	same(t, "order", *steps, []string{"web: removed", "api: removed", "db: removed"})
	if len(cli.containers) != 0 || slices.ContainsFunc(cli.calls, func(call string) bool { return strings.HasPrefix(call, "volume") }) {
		t.Fatalf("left %v, calls %q", cli.containers, cli.calls)
	}
	if _, err := os.Stat(filepath.Join(r.HostsDir, "shop")); !os.IsNotExist(err) {
		t.Error("the hosts files are still there")
	}
	if err := r.Down(ctx, false); err != nil {
		t.Fatalf("a second down failed: %v", err)
	}
	cli.calls = nil
	if err := r.Down(ctx, true); err != nil || !slices.Contains(cli.calls, "volume delete shop_data") {
		t.Fatalf("volumes were not deleted when asked: %v %q", err, cli.calls)
	}

	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	cli.fail = func(args []string) error {
		if args[0] == "delete" {
			return errors.New("permission denied")
		}
		return nil
	}
	if err := r.Down(ctx, false); err == nil {
		t.Fatal("a real failure was swallowed")
	}
}

func TestOtherPeoplesContainersAreLeftAlone(t *testing.T) {
	ctx := context.Background()
	r, cli, steps := newRunner(t, "services: { web: { image: nginx, container_name: precious } }")
	cli.containers = []containercli.Container{{ID: "precious", Status: containercli.ContainerStatus{State: "running"}}}
	if err := r.Up(ctx); err == nil || !strings.Contains(err.Error(), "did not create") {
		t.Fatalf("up took over a container: %v", err)
	}
	if err := r.Recreate(ctx, r.Project.Services[0]); err == nil {
		t.Fatal("recreate replaced a container")
	}
	if err := r.Down(ctx, true); err != nil || len(cli.containers) != 1 {
		t.Fatalf("down removed it: %v %q", err, *steps)
	}
}

func TestFailedRebuildKeepsTheOldContainer(t *testing.T) {
	ctx := context.Background()
	r, cli, _ := newRunner(t, "services: { web: { build: ./app } }")
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	cli.fail = func(args []string) error {
		if args[0] == "build" {
			return errors.New("exit status 1")
		}
		return nil
	}
	r.Rebuild = true
	if err := r.Up(ctx); err == nil {
		t.Fatal("the failed build was not reported")
	}
	if len(cli.containers) != 1 || cli.containers[0].State() != "running" {
		t.Fatalf("what was running is gone: %+v", cli.containers)
	}
}

func TestAMigrationHasToSucceed(t *testing.T) {
	const text = `
services:
  app: { image: app, depends_on: { migrate: { condition: service_completed_successfully } } }
  migrate: { image: app, command: migrate }
`
	ctx := context.Background()
	r, cli, steps := newRunner(t, text)
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	if call := cli.calls[1]; strings.Contains(call, "--detach") {
		t.Fatalf("nobody would see how the migration ended: %s", call)
	}
	if !slices.Contains(*steps, "migrate: finished") {
		t.Fatalf("steps = %q", *steps)
	}

	r, cli, _ = newRunner(t, text)
	cli.fail = func(args []string) error {
		if args[0] == "run" && slices.Contains(args, "migrate") {
			return errors.New("exit status 7")
		}
		return nil
	}
	if err := r.Up(ctx); err == nil || !strings.Contains(err.Error(), "migrate") {
		t.Fatalf("the app started after a failed migration: %v", err)
	}
	if slices.ContainsFunc(cli.calls, func(call string) bool { return strings.Contains(call, "--name shop-app") }) {
		t.Fatal("the app was started")
	}
}

func TestContainersFromBeforeTheRenameAreKept(t *testing.T) {
	ctx := context.Background()
	r, cli, _ := newRunner(t, "services: { web: { image: nginx } }")
	if err := r.Up(ctx); err != nil {
		t.Fatal(err)
	}
	labels := cli.containers[0].Configuration.Labels
	labels[labelConfigBefore] = labels[labelConfig]
	delete(labels, labelConfig)
	cli.calls = nil
	if err := r.Up(ctx); err != nil || len(cli.runs()) != 0 {
		t.Fatalf("an unchanged container was replaced: %q %v", cli.calls, err)
	}
}
