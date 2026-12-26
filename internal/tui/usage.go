package tui

// imageInUseCount is how many loaded containers run from the named image.
func (m Model) imageInUseCount(name string) int {
	n := 0
	for _, c := range m.containers {
		if c.ImageName() == name {
			n++
		}
	}
	return n
}

// volumeInUseCount is how many loaded containers mount the named volume.
func (m Model) volumeInUseCount(name string) int {
	n := 0
	for _, c := range m.containers {
		for _, mount := range c.Configuration.Mounts {
			if mount.VolumeName() == name || mount.Source == name {
				n++
				break
			}
		}
	}
	return n
}

// networkInUseCount is how many loaded containers attach to the named network.
func (m Model) networkInUseCount(name string) int {
	n := 0
	for _, c := range m.containers {
		for _, net := range c.Configuration.Networks {
			if net.Network == name {
				n++
				break
			}
		}
	}
	return n
}
