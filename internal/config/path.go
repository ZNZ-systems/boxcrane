package config

import (
	"os"
	"path/filepath"

	"github.com/pzep1/boxcrane/internal/appmeta"
)

func configPath(dir, name string) string {
	return filepath.Join(dir, name, "config.json")
}

// DefaultPath returns the config file path. Someone who used this under an
// earlier name keeps that directory, because running Compose projects have files
// in it mounted.
func DefaultPath() (string, error) {
	dir, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return defaultPathFrom(dir)
}

func defaultPathFrom(configDir string) (string, error) {
	for _, name := range append([]string{appmeta.ConfigDir}, appmeta.LegacyConfigDirs...) {
		info, err := os.Stat(filepath.Join(configDir, name))
		if err == nil && info.IsDir() {
			return configPath(configDir, name), nil
		}
		if err != nil && !os.IsNotExist(err) {
			return "", err
		}
	}
	return configPath(configDir, appmeta.ConfigDir), nil
}
