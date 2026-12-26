package compose

import (
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

// Compose files expect a service to reach another by its name. The CLI's own
// name service needs a domain that only an administrator can register. So every
// service gets its own hosts file, kept on the Mac and mounted over /etc/hosts.
// Dependencies start first, so their addresses are in place before a service
// boots, and later changes show up inside running containers at once.

func (r Runner) hostsPath(service Service) string {
	if r.HostsDir == "" || service.NetworkMode != "" {
		return ""
	}
	return filepath.Join(r.HostsDir, r.Project.Name, service.Name)
}

// hosts is the content of a service's hosts file, given what is running.
func (p Project) hosts(service Service, running map[string]containercli.Container) string {
	var out strings.Builder
	out.WriteString("127.0.0.1 localhost\n::1 localhost ip6-localhost\n")
	line := func(address string, names ...string) {
		if address != "" {
			out.WriteString(address + " " + strings.Join(slices.Compact(names), " ") + "\n")
		}
	}

	self := running[p.ContainerNameFor(service)]
	gateway := ""
	for _, network := range self.Status.Networks {
		gateway = first(gateway, network.IPv4Gateway)
	}
	for _, other := range p.Services {
		neighbour, ok := running[p.ContainerNameFor(other)]
		if !ok {
			continue
		}
		address := ""
		for _, network := range neighbour.Status.Networks {
			shared := slices.ContainsFunc(service.Networks, func(name string) bool { return p.Networks[name].Name == network.Network })
			if !shared {
				continue
			}
			ip, _, _ := strings.Cut(network.IPv4Address, "/")
			address = first(address, ip)
			gateway = first(gateway, network.IPv4Gateway)
		}
		line(address, other.Name, neighbour.Name())
	}
	for _, entry := range service.ExtraHosts {
		name, address, _ := strings.Cut(entry, ":")
		if address == "host-gateway" {
			address = gateway
		}
		line(address, name)
	}
	line(gateway, "host.docker.internal", "host.container.internal")
	return out.String()
}

// SyncHosts updates the hosts file of every service to match what is running. It
// is cheap when nothing changed.
func (r Runner) SyncHosts(containers []containercli.Container) error {
	if r.HostsDir == "" {
		return nil
	}
	running := map[string]containercli.Container{}
	for _, c := range containers {
		if c.State() == "running" {
			running[c.Name()] = c
		}
	}
	for _, service := range r.Project.Services {
		path := r.hostsPath(service)
		if path == "" {
			continue
		}
		_, exists := running[r.Project.ContainerNameFor(service)]
		current, err := os.ReadFile(path)
		if !exists && os.IsNotExist(err) {
			continue // written when the service first starts
		}
		if content := r.Project.hosts(service, running); content != string(current) {
			if err := writeHosts(path, content); err != nil {
				return err
			}
		}
	}
	return nil
}

// writeHosts replaces the content but keeps the file. A mounted file is followed
// by identity, so a new file under the same name would not be seen inside.
func writeHosts(path string, content string) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, []byte(content), 0o644)
}
