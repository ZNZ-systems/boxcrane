package compose

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func parseTest(t *testing.T, text string, variables map[string]string) Project {
	t.Helper()
	project, err := parse([]byte(text), "/srv/shop", func(name string) (string, bool) { value, ok := variables[name]; return value, ok })
	if err != nil {
		t.Fatal(err)
	}
	return project
}

func service(t *testing.T, p Project, name string) Service {
	t.Helper()
	s, ok := p.Service(name)
	if !ok {
		t.Fatalf("no service %s", name)
	}
	return s
}

func same(t *testing.T, what string, got, want []string) {
	t.Helper()
	if !slices.Equal(got, want) {
		t.Errorf("%s = %q, want %q", what, got, want)
	}
}

// Compose lets people write most things in two ways. Both have to mean the same.
func TestShortAndLongForms(t *testing.T) {
	p := parseTest(t, `
services:
  short:
    image: nginx
    build: ./app
    ports: ["8080:80", "127.0.0.1:5353:53/udp", "3000-3002:4000-4002", 9000]
    environment: ["A=1", "INHERITED"]
    env_file: .env.app
    volumes: ["./html:/html:ro", "data:/data", "/abs:/abs:rw,cached", "/anonymous"]
    networks: [front, back]
    command: nginx -g "daemon off;"
    entrypoint: ["/entry", "--flag"]
    depends_on: [long]
    cpus: 1.5
    mem_limit: 512m
    tmpfs: /run
  long:
    image: nginx
    build: { context: app, dockerfile: docker/Dockerfile, target: prod, args: { V: 2 } }
    ports:
      - { target: 80, published: "8080", protocol: tcp }
      - { target: 53, published: 5353, protocol: udp, host_ip: 127.0.0.1 }
    environment: { A: 1, INHERITED: null, EMPTY: "" }
    env_file: [{ path: /does/not/exist, required: false }]
    volumes:
      - { type: bind, source: ./html, target: /html, read_only: true }
      - { type: volume, source: data, target: /data }
      - { type: tmpfs, target: /scratch }
    networks: { front: { aliases: [x] } }
    command: ["nginx", "-g", "daemon off;"]
    deploy: { resources: { limits: { cpus: "0.25", memory: 1GB } } }
networks: { front: , back: { name: shared, external: true } }
volumes: { data: }
`, nil)
	short, long := service(t, p, "short"), service(t, p, "long")
	same(t, "short ports", short.Ports, []string{"8080:80", "127.0.0.1:5353:53/udp", "3000:4000", "3001:4001", "3002:4002", "9000:9000"})
	same(t, "long ports", long.Ports, []string{"8080:80", "127.0.0.1:5353:53/udp"})
	same(t, "short env", short.Environment, []string{"A=1", "INHERITED"})
	same(t, "long env", long.Environment, []string{"A=1", "INHERITED", "EMPTY="})
	same(t, "short volumes", short.Volumes, []string{"/srv/shop/html:/html:ro", "shop_data:/data", "/abs:/abs", "shop_short_anonymous:/anonymous"})
	same(t, "long volumes", long.Volumes, []string{"/srv/shop/html:/html:ro", "shop_data:/data"})
	same(t, "tmpfs", append(short.Tmpfs, long.Tmpfs...), []string{"/run", "/scratch"})
	same(t, "commands", short.Command, long.Command)
	same(t, "env files", append(short.EnvFiles, long.EnvFiles...), []string{"/srv/shop/.env.app"})
	same(t, "networks", short.Networks, []string{"front", "back"})
	if short.CPUs != 2 || long.CPUs != 1 || short.Memory != "512M" || long.Memory != "1G" {
		t.Errorf("limits: %d %d %s %s", short.CPUs, long.CPUs, short.Memory, long.Memory)
	}
	if p.Networks["front"].Name != "shop_front" || p.Networks["back"].Name != "shared" || !p.Networks["back"].External {
		t.Errorf("networks = %+v", p.Networks)
	}
	same(t, "build", p.BuildArgs(long), []string{"build", "--tag", "nginx", "--file", "/srv/shop/app/docker/Dockerfile", "--target", "prod", "--build-arg", "V=2", "/srv/shop/app"})
}

func TestVariables(t *testing.T) {
	variables := map[string]string{"SET": "value", "EMPTY": ""}
	for input, want := range map[string]string{
		"$SET/${SET}":             "value/value",
		"${UNSET:-a}${UNSET-b}":   "ab",
		"${EMPTY:-a}${EMPTY-b}":   "a",
		"${SET:+yes}${UNSET:+no}": "yes",
		"${UNSET:-${SET}}":        "value",
		"$$HOME costs $5":         "$HOME costs $5",
		"${UNSET}!":               "!",
	} {
		got, err := interpolate(input, func(name string) (string, bool) { v, ok := variables[name]; return v, ok }, func(string) {})
		if err != nil || got != want {
			t.Errorf("%s = %q (%v), want %q", input, got, err, want)
		}
	}
	_, err := parse([]byte("services: { a: { image: \"${TAG:?set TAG first}\" } }"), "/x", func(string) (string, bool) { return "", false })
	if err == nil || !strings.Contains(err.Error(), "set TAG first") {
		t.Errorf("a required variable was not enforced: %v", err)
	}
	p := parseTest(t, "services: { a: { image: \"nginx:${TAG}\" } }", nil)
	if len(p.Warnings) != 1 || !strings.Contains(p.Warnings[0], "TAG") {
		t.Errorf("no warning about an unset variable: %v", p.Warnings)
	}
}

func TestAnchorsAndMerges(t *testing.T) {
	p := parseTest(t, `
x-base: &base
  image: app
  environment: &env { A: base, B: base }
services:
  one:
    <<: *base
    environment:
      <<: *env
      B: mine
`, nil)
	one := service(t, p, "one")
	slices.Sort(one.Environment)
	if one.Image != "app" {
		t.Errorf("image was not merged: %q", one.Image)
	}
	same(t, "environment", one.Environment, []string{"A=base", "B=mine"})
}

func TestMistakesAreExplained(t *testing.T) {
	for text, want := range map[string]string{
		"services: { a: { command: x } }":                                       "needs an image or a build",
		"services: { a: { image: x, depends_on: [b] } }":                        "depends on b",
		"services: { a: { image: x, volumes: ['v:/v'] } }\nvolumes: { other: }": "volume v is not defined",
		"services: { a: { image: x, networks: [n] } }\nnetworks: { other: }":    "network n is not defined",
		"services: { a: { image: x, ports: ['1-3:1-2'] } }":                     "different lengths",
		"services: [a]": "must be a mapping",
		"services: { a: { image: x, healthcheck: { test: ls, interval: 'often' } } }": "healthcheck interval",
	} {
		if _, err := parse([]byte(text), "/x", func(string) (string, bool) { return "", false }); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s\n  error %v, want %q", text, err, want)
		}
	}
	p := parseTest(t, "services: { a: { image: x, restart: always, privileged: true, network_mode: host } }", nil)
	if text := strings.Join(p.Warnings, "\n"); !strings.Contains(text, "restart") || !strings.Contains(text, "privileged") || !strings.Contains(text, "network_mode host") {
		t.Errorf("warnings = %q", p.Warnings)
	}
}

func TestHealthcheckForms(t *testing.T) {
	p := parseTest(t, `
services:
  words: { image: x, healthcheck: { test: ["CMD", "pg_isready"], interval: 5s, retries: 7 } }
  shell: { image: x, healthcheck: { test: ["CMD-SHELL", "a || b"] } }
  plain: { image: x, healthcheck: { test: "a || b" } }
  off: { image: x, healthcheck: { disable: true, test: a } }
  none: { image: x, healthcheck: { test: ["NONE"] } }
`, nil)
	if check := service(t, p, "words").Healthcheck; check.Interval != 5*time.Second || check.Retries != 7 || !slices.Equal(check.Test, []string{"pg_isready"}) {
		t.Errorf("words = %+v", check)
	}
	for _, name := range []string{"shell", "plain"} {
		same(t, name, service(t, p, name).Healthcheck.Test, []string{"/bin/sh", "-c", "a || b"})
	}
	if service(t, p, "off").Healthcheck != nil || service(t, p, "none").Healthcheck != nil {
		t.Error("a disabled check is still there")
	}
}

func TestPostgresDataMovesOffTheVolumeRoot(t *testing.T) {
	p := parseTest(t, `
services:
  volume: { image: "postgres:16", volumes: ["pg:/var/lib/postgresql/data"] }
  bind: { image: "postgres:16", volumes: ["./pg:/var/lib/postgresql/data"] }
  chosen: { image: "postgres:16", environment: { PGDATA: /x }, volumes: ["pg:/var/lib/postgresql/data"] }
`, nil)
	same(t, "volume", service(t, p, "volume").Environment, []string{"PGDATA=/var/lib/postgresql/data/pgdata"})
	same(t, "bind", service(t, p, "bind").Environment, nil)
	same(t, "chosen", service(t, p, "chosen").Environment, []string{"PGDATA=/x"})
}

func TestRunArgs(t *testing.T) {
	p := parseTest(t, `
services:
  web:
    image: nginx
    entrypoint: ["/entry", "--first"]
    command: ["second"]
    working_dir: /app
    user: "1000"
    init: true
    read_only: true
    cap_add: [NET_ADMIN]
`, nil)
	web := service(t, p, "web")
	args := p.RunArgs(web, "/hosts/web")
	text := strings.Join(args, " ")
	for _, want := range []string{
		"--name shop-web", "--volume /hosts/web:/etc/hosts:ro", "--network shop_default", "--workdir /app", "--user 1000", "--init", "--read-only", "--cap-add NET_ADMIN",
		"com.docker.compose.project=shop", "com.docker.compose.service=web", labelConfig + "=" + p.Fingerprint(web),
	} {
		if !strings.Contains(text, want) {
			t.Errorf("missing %q in %s", want, text)
		}
	}
	if !strings.HasSuffix(text, "--entrypoint /entry nginx --first second") {
		t.Errorf("the entrypoint's own arguments are misplaced: %s", text)
	}
}

func TestOrderAndSelection(t *testing.T) {
	p := parseTest(t, `
services:
  web: { image: x, depends_on: [api] }
  api: { image: x, depends_on: { db: { condition: service_healthy } } }
  db: { image: x }
  extra: { image: x }
  debug: { image: x, profiles: [debug] }
`, nil)
	list := func(services []Service) []string {
		var out []string
		for _, s := range services {
			out = append(out, s.Name)
		}
		return out
	}
	same(t, "all", list(p.Select()), []string{"db", "api", "web", "extra"})
	same(t, "one brings its dependencies", list(p.Select("api")), []string{"db", "api"})
	same(t, "a profile's service by name", list(p.Select("debug")), []string{"debug"})
	if service(t, p, "api").Conditions["db"] != conditionHealthy {
		t.Error("the condition was lost")
	}
	cycle := Project{Services: []Service{{Name: "a", DependsOn: []string{"b"}}, {Name: "b", DependsOn: []string{"a"}}}}
	if got := len(cycle.Ordered()); got != 2 {
		t.Errorf("a cycle left %d of 2 services", got)
	}
}

func TestLoadUsesDotEnvAndFindsTheFileFromBelow(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "My Shop!")
	below := filepath.Join(dir, "a", "b")
	if err := os.MkdirAll(below, 0o755); err != nil {
		t.Fatal(err)
	}
	for name, content := range map[string]string{
		"compose.yaml":          "services: { web: { image: \"nginx:${LC_TEST_TAG}${LC_TEST_QUOTED}\" } }",
		".env":                  "# comment\nexport LC_TEST_TAG=1.2 # note\nLC_TEST_QUOTED=\"-a b\"\n",
		"compose.override.yaml": "services: {}",
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	path, ok := Discover(below)
	if !ok || path != filepath.Join(dir, "compose.yaml") {
		t.Fatalf("Discover = %q %v", path, ok)
	}
	p, err := Load(path)
	if err != nil {
		t.Fatal(err)
	}
	if p.Name != "myshop" || p.Services[0].Image != "nginx:1.2-a b" {
		t.Errorf("name %q, image %q", p.Name, p.Services[0].Image)
	}
	if len(p.Warnings) != 1 || !strings.Contains(p.Warnings[0], "override") {
		t.Errorf("warnings = %q", p.Warnings)
	}
	t.Setenv("LC_TEST_TAG", "9")
	if p, _ = Load(path); p.Services[0].Image != "nginx:9-a b" {
		t.Errorf("the environment should win over .env: %q", p.Services[0].Image)
	}
}

func TestAFolderWithoutAUsableNameNeedsOne(t *testing.T) {
	none := func(string) (string, bool) { return "", false }
	if _, err := parse([]byte("services: { db: { image: x } }"), "/srv/日本", none); err == nil || !strings.Contains(err.Error(), "name:") {
		t.Fatalf("err = %v", err)
	}
	if p, err := parse([]byte("name: shop\nservices: { db: { image: x } }"), "/srv/日本", none); err != nil || p.Name != "shop" {
		t.Fatalf("a name in the file should be enough: %v", err)
	}
}

func TestSelfMergeEnds(t *testing.T) {
	_, _ = parse([]byte("services: &s\n  a: { image: x }\n  <<: *s\n"), "/srv/shop", func(string) (string, bool) { return "", false })
}

func TestFingerprintCoversEnvFilesAndPassedVariables(t *testing.T) {
	path := filepath.Join(t.TempDir(), "app.env")
	write := func(content string) {
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("A=1")
	t.Setenv("LC_PASSED", "one")
	p := parseTest(t, "services: { a: { image: x, env_file: "+path+", environment: [LC_PASSED] } }", nil)
	before := p.Fingerprint(p.Services[0])
	write("A=2")
	changed := p.Fingerprint(p.Services[0])
	t.Setenv("LC_PASSED", "two")
	if before == changed || changed == p.Fingerprint(p.Services[0]) {
		t.Fatal("a changed value would not recreate the container")
	}
}

func TestVolumesUsedWithoutDeclaringThem(t *testing.T) {
	p := parseTest(t, `
services:
  a: { image: x, volumes: ["data:/data", "/scratch", { type: bind, source: conf, target: /conf }] }
`, nil)
	same(t, "volumes", p.Services[0].Volumes, []string{"shop_data:/data", "shop_a_scratch:/scratch", "/srv/shop/conf:/conf"})
	if len(p.Volumes) != 2 {
		t.Fatalf("down --volumes would miss some: %v", p.Volumes)
	}
}
