package containercli

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// decodeFixture decodes JSON captured from a real `container` release, so a
// schema change in the CLI shows up here and not as blank fields in the UI.
func decodeFixture(t *testing.T, name string, target any) {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("testdata", "1.8", name+".json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, target); err != nil {
		t.Fatalf("decode %s: %v", name, err)
	}
}

func TestSystemStatusReadsNestedFormat(t *testing.T) {
	var status SystemStatus
	decodeFixture(t, "system-status", &status)
	if status.Status != "running" || status.APIServerVersion != "1.8.0" || status.APIServerAppName != "container-apiserver" {
		t.Fatalf("server details missing: %+v", status)
	}
	if status.AppRoot == "" || status.InstallRoot == "" || status.HostCPUs != 12 {
		t.Fatalf("paths or host missing: %+v", status)
	}
}

func TestSystemStatusReadsFlatFormat(t *testing.T) {
	var status SystemStatus
	data := `{"apiServerAppName":"container-apiserver","apiServerVersion":"1.0.0","appRoot":"/app","installRoot":"/usr/local","status":"running"}`
	if err := json.Unmarshal([]byte(data), &status); err != nil {
		t.Fatal(err)
	}
	if status.APIServerVersion != "1.0.0" || status.AppRoot != "/app" || status.Status != "running" {
		t.Fatalf("flat format lost: %+v", status)
	}
}

func TestSystemPropertiesReadsBothFormats(t *testing.T) {
	var properties SystemProperties
	decodeFixture(t, "system-property-list", &properties)
	got := map[string]string{}
	for _, property := range properties {
		got[property.ID] = property.Value
	}
	if got["build.cpus"] != "2" || got["registry.domain"] != "docker.io" {
		t.Fatalf("nested properties not flattened: %v", got)
	}

	if err := json.Unmarshal([]byte(`[{"id":"build.rosetta","value":"true"}]`), &properties); err != nil {
		t.Fatal(err)
	}
	if len(properties) != 1 || properties[0].ID != "build.rosetta" {
		t.Fatalf("list format lost: %+v", properties)
	}
}

func TestContainerNetworkAndVolumeDetails(t *testing.T) {
	var containers []Container
	decodeFixture(t, "list", &containers)
	byName := map[string]Container{}
	for _, container := range containers {
		byName[container.Name()] = container
	}
	db := byName["db"]
	if db.IP() == "" || db.IP() != "192.168.64.18" {
		t.Fatalf("IP = %q, want it without the prefix length", db.IP())
	}
	if len(db.Configuration.Mounts) != 1 || db.Configuration.Mounts[0].VolumeName() != "lcdemo-data" {
		t.Fatalf("volume name not found in %+v", db.Configuration.Mounts)
	}
	if ip := byName["batch"].IP(); ip != "" {
		t.Fatalf("stopped container reported IP %q", ip)
	}
	if len(db.DetailLines(time.Now())) == 0 {
		t.Fatal("no detail lines")
	}
}
