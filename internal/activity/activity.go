// Package activity keeps a local journal of the commands run in sandboxes, so a
// person can see what their agents did. It never leaves the machine.
package activity

import (
	"bufio"
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"

	"github.com/pzep1/lazycontainer/internal/config"
	"github.com/pzep1/lazycontainer/internal/ops"
)

const maxSize = 2 << 20

// Journal is an append-only file with one JSON object per line.
type Journal struct {
	Path string
}

// Default is the journal next to the config file.
func Default() (Journal, error) {
	path, err := config.DefaultPath()
	if err != nil {
		return Journal{}, err
	}
	return Journal{Path: filepath.Join(filepath.Dir(path), "activity.jsonl")}, nil
}

// Append records one command. The file is private to the user, because commands
// can contain secrets.
func (j Journal) Append(entry ops.Activity) error {
	if err := os.MkdirAll(filepath.Dir(j.Path), 0o700); err != nil {
		return err
	}
	j.trim()
	file, err := os.OpenFile(j.Path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer file.Close()
	line, err := json.Marshal(entry)
	if err != nil {
		return err
	}
	_, err = file.Write(append(line, '\n'))
	return err
}

// trim drops the older half once the journal is full.
func (j Journal) trim() {
	info, err := os.Stat(j.Path)
	if err != nil || info.Size() < maxSize {
		return
	}
	data, err := os.ReadFile(j.Path)
	if err != nil {
		return
	}
	data = data[len(data)/2:]
	if i := bytes.IndexByte(data, '\n'); i >= 0 {
		data = data[i+1:]
	}
	next := j.Path + ".new"
	if os.WriteFile(next, data, 0o600) == nil {
		_ = os.Rename(next, j.Path)
	}
}

// Recent returns up to limit entries, oldest first. An empty sandbox name
// matches all of them.
func (j Journal) Recent(sandbox string, limit int) ([]ops.Activity, error) {
	file, err := os.Open(j.Path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer file.Close()
	var entries []ops.Activity
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 0, 64*1024), 1<<20)
	for scanner.Scan() {
		var entry ops.Activity
		if json.Unmarshal(scanner.Bytes(), &entry) != nil || (sandbox != "" && entry.Sandbox != sandbox) {
			continue
		}
		entries = append(entries, entry)
		if limit > 0 && len(entries) > limit {
			entries = entries[1:]
		}
	}
	return entries, scanner.Err()
}
