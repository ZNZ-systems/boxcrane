package config

import (
	"encoding/json"
	"os"
	"path/filepath"
)

// State is what the interface remembers on its own. It lives next to the config
// file, which only people edit.
type State struct {
	Theme string `json:"theme,omitempty"`
}

func statePath() (string, error) {
	path, err := DefaultPath()
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(path), "state.json"), nil
}

// LoadState returns what was remembered, or nothing.
func LoadState() State {
	var state State
	if path, err := statePath(); err == nil {
		if data, err := os.ReadFile(path); err == nil {
			_ = json.Unmarshal(data, &state)
		}
	}
	return state
}

func SaveState(state State) error {
	path, err := statePath()
	if err != nil {
		return err
	}
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o600)
}
