package compose

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

const (
	labelProject = "com.docker.compose.project"
	labelService = "com.docker.compose.service"
	// labelConfig fingerprints the options a container was created with, so a
	// changed file recreates it and an unchanged one does not.
	labelConfig = "dev.boxcrane.compose.config"
	// labelConfigBefore is the same from when this was called lazycontainer.
	labelConfigBefore = "dev.lazycontainer.compose.config"
)

// imageRef is the image a service runs: its own, or the tag its build gets.
func (p Project) imageRef(service Service) string {
	if service.Image != "" {
		return service.Image
	}
	return p.ContainerNameFor(service)
}

// BuildArgs returns the `container build` invocation for a service, or nil when
// it uses a ready-made image.
func (p Project) BuildArgs(service Service) []string {
	if service.Build == "" {
		return nil
	}
	args := []string{"build", "--tag", p.imageRef(service)}
	if service.Dockerfile != "" {
		// Compose looks for the file in the context, the CLI in the working
		// directory.
		file := service.Dockerfile
		if !filepath.IsAbs(file) {
			file = filepath.Join(service.Build, file)
		}
		args = append(args, "--file", file)
	}
	if service.BuildTarget != "" {
		args = append(args, "--target", service.BuildTarget)
	}
	for _, value := range service.BuildArgs {
		args = append(args, "--build-arg", value)
	}
	return append(args, service.Build)
}

// RunArgs returns the `container run` invocation that creates and starts a
// service's container. hosts is the file with its neighbours' addresses, if any.
func (p Project) RunArgs(service Service, hosts string) []string {
	args := []string{"run"}
	if !p.runsToCompletion(service) {
		args = append(args, "--detach")
	}
	args = append(args, "--name", p.ContainerNameFor(service))
	options := p.options(service)
	args = append(args,
		"--label", labelProject+"="+p.Name,
		"--label", labelService+"="+service.Name,
		"--label", labelConfig+"="+p.Fingerprint(service),
	)
	if hosts != "" {
		args = append(args, "--volume", hosts+":/etc/hosts:ro")
	}
	return append(args, options...)
}

// runsToCompletion reports whether another service waits for this one to finish,
// as with a database migration. The CLI does not remember how a container ended,
// so such a service is run in the foreground, where its exit code is seen.
func (p Project) runsToCompletion(service Service) bool {
	return slices.ContainsFunc(p.Services, func(other Service) bool { return other.Conditions[service.Name] == conditionCompleted })
}

// Fingerprint is the value of labelConfig a service would get now.
// It covers what the options point at too: the contents of env files, and
// variables passed on from the Mac.
func (p Project) Fingerprint(service Service) string {
	hash := sha256.New()
	add := func(value string) { fmt.Fprintf(hash, "%d:%s", len(value), value) }
	for _, option := range p.options(service) {
		add(option)
	}
	for _, path := range service.EnvFiles {
		data, _ := os.ReadFile(path)
		add(string(data))
	}
	for _, entry := range service.Environment {
		if !strings.Contains(entry, "=") {
			add(os.Getenv(entry))
		}
	}
	return hex.EncodeToString(hash.Sum(nil)[:8])
}

func (p Project) options(service Service) []string {
	var args []string
	each := func(flag string, values []string) {
		for _, value := range values {
			args = append(args, flag, value)
		}
	}
	one := func(flag string, value string) {
		if value != "" {
			args = append(args, flag, value)
		}
	}
	if service.NetworkMode == "none" {
		args = append(args, "--network", "none")
	}
	for _, network := range service.Networks {
		name := network
		if known, ok := p.Networks[network]; ok {
			name = known.Name
		}
		args = append(args, "--network", name)
	}
	each("--publish", service.Ports)
	each("--env-file", service.EnvFiles)
	each("--env", service.Environment)
	each("--volume", service.Volumes)
	each("--tmpfs", service.Tmpfs)
	each("--label", service.Labels)
	each("--dns", service.DNS)
	each("--cap-add", service.CapAdd)
	each("--cap-drop", service.CapDrop)
	one("--workdir", service.WorkingDir)
	one("--user", service.User)
	one("--memory", service.Memory)
	one("--shm-size", service.ShmSize)
	one("--platform", service.Platform)
	if service.CPUs > 0 {
		args = append(args, "--cpus", strconv.Itoa(service.CPUs))
	}
	if service.Init {
		args = append(args, "--init")
	}
	if service.ReadOnly {
		args = append(args, "--read-only")
	}
	// The CLI takes one word as the entrypoint. The rest lead the arguments.
	var leading []string
	if len(service.Entrypoint) > 0 {
		args = append(args, "--entrypoint", service.Entrypoint[0])
		leading = service.Entrypoint[1:]
	}
	args = append(args, p.imageRef(service))
	args = append(args, leading...)
	return append(args, service.Command...)
}

// Ordered returns the services with dependencies before dependents. Services
// that do not depend on each other keep their order in the file, and a cycle is
// broken rather than followed.
func (p Project) Ordered() []Service {
	visited := map[string]bool{}
	var ordered []Service
	var visit func(name string)
	visit = func(name string) {
		if visited[name] {
			return
		}
		visited[name] = true
		service, ok := p.Service(name)
		if !ok {
			return
		}
		for _, dependency := range service.DependsOn {
			visit(dependency)
		}
		ordered = append(ordered, service)
	}
	for _, service := range p.Services {
		visit(service.Name)
	}
	return ordered
}

// Select returns the named services and everything they depend on, in start
// order. Without names it returns all of them except those behind a profile.
func (p Project) Select(names ...string) []Service {
	wanted := map[string]bool{}
	var want func(name string)
	want = func(name string) {
		if wanted[name] {
			return
		}
		wanted[name] = true
		if service, ok := p.Service(name); ok {
			for _, dependency := range service.DependsOn {
				want(dependency)
			}
		}
	}
	if len(names) == 0 {
		for _, service := range p.Services {
			if len(service.Profiles) == 0 {
				want(service.Name)
			}
		}
	}
	for _, name := range names {
		want(name)
	}
	var out []Service
	for _, service := range p.Ordered() {
		if wanted[service.Name] {
			out = append(out, service)
		}
	}
	return out
}
