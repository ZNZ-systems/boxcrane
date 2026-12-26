package demo_test

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/pzep1/boxcrane/internal/containercli"
	"github.com/pzep1/boxcrane/internal/demo"
	"github.com/pzep1/boxcrane/internal/tui"
)

var _ tui.Client = (*demo.Client)(nil)

func names(t *testing.T, c *demo.Client, state string) map[string]bool {
	t.Helper()
	list, err := c.Containers(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	out := map[string]bool{}
	for _, k := range list {
		if k.State() == state {
			out[k.Name()] = true
		}
	}
	return out
}

func TestActionsChangeTheFleet(t *testing.T) {
	ctx := context.Background()
	c := demo.New()
	if err := c.Stop(ctx, "api"); err != nil || names(t, c, "running")["api"] {
		t.Fatal("stop did nothing")
	}
	if err := c.DeleteContainer(ctx, "web", false); err == nil {
		t.Fatal("deleted a running container without force")
	}
	if err := c.RunImage(ctx, "nginx", containercli.ContainerLaunchOptions{Name: "new", Flags: []string{"--publish", "8081:80"}}); err != nil || !names(t, c, "running")["new"] {
		t.Fatalf("run did nothing: %v", err)
	}
	if err := c.RunImage(ctx, "nginx", containercli.ContainerLaunchOptions{Name: "new"}); err == nil {
		t.Fatal("two containers got the same name")
	}
	if err := c.PruneVolumes(ctx); err != nil {
		t.Fatal(err)
	}
	volumes, _ := c.Volumes(ctx)
	if len(volumes) != 2 {
		t.Fatalf("pruning left %d volumes, want the two in use", len(volumes))
	}
}

func TestCountersOnlyGrow(t *testing.T) {
	c := demo.New()
	now := time.Now()
	c.Now = func() time.Time { return now }
	last := map[string]float64{}
	for range 200 {
		now = now.Add(500 * time.Millisecond)
		stats, _ := c.Stats(context.Background())
		for _, stat := range stats {
			for _, key := range []string{"cpuUsageUsec", "networkRxBytes", "networkTxBytes", "blockReadBytes", "blockWriteBytes"} {
				id := stat["id"].(string) + key
				if value := stat[key].(float64); value < last[id] {
					t.Fatalf("%s went down", id)
				} else {
					last[id] = value
				}
			}
		}
	}
}

func TestProjectMatchesContainers(t *testing.T) {
	project, err := demo.Project()
	if err != nil {
		t.Fatal(err)
	}
	running := names(t, demo.New(), "running")
	for _, service := range project.Services {
		if !running[project.ContainerNameFor(service)] {
			t.Errorf("service %s has no container", service.Name)
		}
	}
}

func TestLogsEndWhenTheContainerStops(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	c := demo.New()
	lines := 0
	c.FollowLines(ctx, "redis", func(line string) {
		if lines++; lines == 60 {
			_ = c.Stop(ctx, "redis")
		}
		if strings.Contains(line, "GET /") {
			t.Fatalf("redis does not serve web pages: %s", line)
		}
	})
	if ctx.Err() != nil || lines != 60 {
		t.Fatalf("%d lines, still going: %v", lines, ctx.Err() != nil)
	}
}
