package appmeta

const (
	// Name is the CLI and TUI display name.
	Name = "boxcrane"

	// ConfigDir is the application support directory for new installs.
	ConfigDir = "boxcrane"
)

// LegacyConfigDirs are the directories from when this had other names, newest
// first. Whoever has one keeps using it.
var LegacyConfigDirs = []string{"lazycontainer", "lazycont"}
