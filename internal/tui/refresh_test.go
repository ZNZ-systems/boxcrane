package tui

import (
	"context"
	"errors"
	"os/exec"
	"runtime"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// flakyClient fails chosen calls on top of the shared fake.
type flakyClient struct {
	*fakeClient
	statusErr     error
	containersErr error
}

func (c *flakyClient) SystemStatus(ctx context.Context) (containercli.SystemStatus, error) {
	if c.statusErr != nil {
		return containercli.SystemStatus{}, c.statusErr
	}
	return containercli.SystemStatus{Status: "running"}, nil
}

func (c *flakyClient) Containers(ctx context.Context) ([]containercli.Container, error) {
	if c.containersErr != nil {
		return nil, c.containersErr
	}
	return c.fakeClient.Containers(ctx)
}

func TestFailedListKeepsPreviousRows(t *testing.T) {
	client := &flakyClient{fakeClient: &fakeClient{}, containersErr: errors.New("timed out")}
	model := New(client)
	model.containers = []containercli.Container{testContainerWithState("web", "nginx", "running")}
	msg := model.refreshCmd()().(snapshotMsg)
	if len(msg.containers) != 1 || msg.err == nil {
		t.Fatalf("a failed refresh should keep rows and report the error, got %d rows, err %v", len(msg.containers), msg.err)
	}
}

func TestStoppedServicesReportOneError(t *testing.T) {
	client := &flakyClient{fakeClient: &fakeClient{}, statusErr: errors.New("apiserver is not running")}
	msg := New(client).refreshCmd()().(snapshotMsg)
	if msg.err == nil || msg.err.Error() != "apiserver is not running" {
		t.Fatalf("err = %v", msg.err)
	}
}

func TestSelectionFollowsResourceWhenListChanges(t *testing.T) {
	model := New(&fakeClient{})
	model.width, model.height = 120, 40
	web := testContainerWithState("web", "nginx", "running")
	var updated tea.Model
	updated, _ = model.Update(snapshotMsg{containers: []containercli.Container{web}})
	updated, _ = updated.Update(snapshotMsg{containers: []containercli.Container{testContainerWithState("api", "alpine", "running"), web}})
	selected, _ := updated.(Model).selectedContainer()
	if selected.Name() != "web" {
		t.Fatalf("a new container moved the selection from web to %s", selected.Name())
	}
}

func TestStatsTickSkipsWhenNothingRuns(t *testing.T) {
	model := New(&fakeClient{})
	updated, _ := model.Update(statsTickMsg(time.Now()))
	if updated.(Model).statsInFlight != 0 {
		t.Fatal("polled stats with no running containers")
	}
	model.containers = []containercli.Container{testContainerWithState("web", "nginx", "running")}
	updated, _ = model.Update(statsTickMsg(time.Now()))
	if updated.(Model).statsInFlight != 1 {
		t.Fatal("expected a stats reading to start")
	}
}

func TestOutOfOrderStatsAreDropped(t *testing.T) {
	model := New(&fakeClient{})
	now := time.Now()
	reading := func(usec float64) []containercli.Stat {
		return []containercli.Stat{{"id": "web", "cpuUsageUsec": usec}}
	}
	updated, _ := model.Update(statsMsg{stats: reading(1_000_000), at: now})
	updated, _ = updated.Update(statsMsg{stats: reading(1_500_000), at: now.Add(time.Second)})
	updated, _ = updated.Update(statsMsg{stats: reading(900_000), at: now.Add(-time.Second)})
	state := updated.(Model)
	if got := len(state.statHistory["web"]); got != 2 {
		t.Fatalf("history has %d samples, want 2", got)
	}
	if cpu, ok := state.derivedCPUPercent("web"); !ok || cpu != 50 {
		t.Fatalf("cpu = %v %v, want 50", cpu, ok)
	}
}

func TestStoppingBusyStreamReleasesGoroutine(t *testing.T) {
	before := runtime.NumGoroutine()
	for range 5 {
		stream, _ := startStream(1, exec.Command("yes"))
		time.Sleep(20 * time.Millisecond) // let it fill the channel with nobody reading
		stream.stop()
		stream.stop() // stopping twice is safe
	}
	deadline := time.Now().Add(2 * time.Second)
	for runtime.NumGoroutine() > before && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if after := runtime.NumGoroutine(); after > before {
		t.Fatalf("goroutines grew from %d to %d", before, after)
	}
}
