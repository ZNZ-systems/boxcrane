package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/pzep1/lazycontainer/internal/ops"
)

type tool struct {
	name        string
	title       string
	description string
	input       map[string]any
	readOnly    bool
	sandbox     bool // acts on sandboxes only
	run         func(ctx context.Context, o *ops.Ops, arguments json.RawMessage) (any, error)
}

func (s *Server) describe() []map[string]any {
	out := make([]map[string]any, 0, len(s.tools))
	for _, t := range s.tools {
		out = append(out, map[string]any{
			"name":        t.name,
			"title":       t.title,
			"description": t.description,
			"inputSchema": t.input,
			"annotations": map[string]any{
				"readOnlyHint": t.readOnly,
				// Sandboxes are disposable, so losing one is not destructive.
				"destructiveHint": !t.readOnly && !t.sandbox,
				"openWorldHint":   false,
			},
		})
	}
	return out
}

// typed adapts a handler with a concrete argument type. Unknown arguments are an
// error, so a misspelled option is not silently ignored.
func typed[T any](run func(ctx context.Context, o *ops.Ops, in T) (any, error)) func(context.Context, *ops.Ops, json.RawMessage) (any, error) {
	return func(ctx context.Context, o *ops.Ops, arguments json.RawMessage) (any, error) {
		var in T
		if trimmed := bytes.TrimSpace(arguments); len(trimmed) > 0 && !bytes.Equal(trimmed, []byte("null")) {
			decoder := json.NewDecoder(bytes.NewReader(trimmed))
			decoder.DisallowUnknownFields()
			if err := decoder.Decode(&in); err != nil {
				return nil, &ops.Error{Code: ops.CodeInvalid, Message: strings.TrimPrefix(err.Error(), "json: ")}
			}
		}
		return run(ctx, o, in)
	}
}

type properties map[string]any

func object(props properties, required ...string) map[string]any {
	schema := map[string]any{"type": "object", "properties": props, "additionalProperties": false}
	if len(required) > 0 {
		schema["required"] = required
	}
	return schema
}

func text(description string) map[string]any {
	return map[string]any{"type": "string", "description": description}
}

func integer(description string) map[string]any {
	return map[string]any{"type": "integer", "minimum": 0, "description": description}
}

func boolean(description string) map[string]any {
	return map[string]any{"type": "boolean", "description": description}
}

func texts(description string) map[string]any {
	return map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": description}
}

type sandboxInput struct {
	Name       string   `json:"name"`
	Image      string   `json:"image"`
	Mounts     []string `json:"mounts"`
	Env        []string `json:"env"`
	CPUs       int      `json:"cpus"`
	Memory     string   `json:"memory"`
	TTLMinutes int      `json:"ttlMinutes"`
	Offline    bool     `json:"offline"`
	Purpose    string   `json:"purpose"`
}

func (in sandboxInput) request() ops.SandboxRequest {
	return ops.SandboxRequest{
		Name: in.Name, Image: in.Image, Mounts: in.Mounts, Env: in.Env, CPUs: in.CPUs, Memory: in.Memory,
		TTL: time.Duration(in.TTLMinutes) * time.Minute, Offline: in.Offline, Purpose: in.Purpose,
	}
}

func sandboxProperties() properties {
	return properties{
		"image":   text("Image to start from. Default " + ops.DefaultImage + ". Pick one with the tools you need, such as python:3.13-slim or node:22"),
		"mounts":  texts("Folders to share, as absolute HOST[:GUEST][:ro]. The first goes to /workspace, which is also where commands start. Changes there are real changes on the Mac unless you add :ro"),
		"env":     texts("Environment variables as KEY=VALUE"),
		"cpus":    integer("Number of CPUs"),
		"memory":  text("Memory limit, such as 2G"),
		"offline": boolean("Cut off all networking. Use it for code you do not trust"),
		"purpose": text("A few words on what this is for. The person at the Mac sees it"),
	}
}

type execInput struct {
	Command        []string `json:"command"`
	Script         string   `json:"script"`
	Stdin          string   `json:"stdin"`
	Workdir        string   `json:"workdir"`
	Env            []string `json:"env"`
	TimeoutSeconds int      `json:"timeoutSeconds"`
}

func (in execInput) request(name string) ops.ExecRequest {
	req := ops.ExecRequest{
		Name: name, Command: in.Command, Script: in.Script, Workdir: in.Workdir, Env: in.Env,
		Timeout: time.Duration(in.TimeoutSeconds) * time.Second,
	}
	if in.Stdin != "" {
		req.Stdin = strings.NewReader(in.Stdin)
	}
	return req
}

func execProperties() properties {
	return properties{
		"script":         text("Shell script to run with sh -c. Use this for pipes, && and redirects"),
		"command":        texts("Or a program and its arguments, run without a shell"),
		"stdin":          text("Text to send to standard input"),
		"timeoutSeconds": integer("Stop the command after this long. Default 120"),
	}
}

func allTools() []tool {
	runProps := execProperties()
	for key, value := range sandboxProperties() {
		runProps[key] = value
	}
	createProps := sandboxProperties()
	createProps["name"] = text("Name to use instead of a generated one")
	createProps["ttlMinutes"] = integer("Delete it after this many minutes. Default 60, at most 1440")
	execProps := execProperties()
	execProps["sandbox"] = text("Sandbox name")
	execProps["workdir"] = text("Folder to run in")
	execProps["env"] = texts("Environment variables as KEY=VALUE")

	return []tool{
		{
			name: "fleet_status", title: "Fleet status", readOnly: true, input: object(properties{}),
			description: "Every container with its state, address, ports, CPU and memory, plus disk use. Takes about two seconds.",
			run: typed(func(ctx context.Context, o *ops.Ops, _ struct{}) (any, error) {
				return o.Status(ctx)
			}),
		},
		{
			name: "container_logs", title: "Container logs", readOnly: true,
			description: "The last lines a container printed, optionally only those matching a pattern.",
			input: object(properties{
				"name": text("Container name"),
				"tail": integer("How many lines to read from the end. Default 100"),
				"grep": text("Keep only lines matching this regular expression"),
				"boot": boolean("Read the VM's boot log instead"),
			}, "name"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Name string `json:"name"`
				Tail int    `json:"tail"`
				Grep string `json:"grep"`
				Boot bool   `json:"boot"`
			}) (any, error) {
				return o.Logs(ctx, ops.LogsRequest{Name: in.Name, Tail: in.Tail, Grep: in.Grep, Boot: in.Boot})
			}),
		},
		{
			name: "container_diagnose", title: "Diagnose a container", readOnly: true,
			description: "Find out why a container misbehaves. Checks its state, errors in its output, memory, and whether anything answers on its ports, and suggests fixes.",
			input:       object(properties{"name": text("Container name")}, "name"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Name string `json:"name"`
			}) (any, error) {
				return o.Diagnose(ctx, in.Name)
			}),
		},
		{
			name: "container_wait", title: "Wait for a container", readOnly: true,
			description: "Block until one condition holds: a state, an open port, an HTTP path that answers, or a log line. Use it instead of sleeping.",
			input: object(properties{
				"name":           text("Container name"),
				"state":          map[string]any{"type": "string", "enum": []string{"running", "stopped"}, "description": "Wait for this state"},
				"port":           integer("Wait until this container port accepts connections"),
				"http":           text("Wait until this path answers with a status below 500, such as /health"),
				"log":            text("Wait for a log line matching this regular expression"),
				"timeoutSeconds": integer("Give up after this long. Default 60"),
			}, "name"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Name           string `json:"name"`
				State          string `json:"state"`
				Port           int    `json:"port"`
				HTTP           string `json:"http"`
				Log            string `json:"log"`
				TimeoutSeconds int    `json:"timeoutSeconds"`
			}) (any, error) {
				return o.Wait(ctx, ops.WaitRequest{Name: in.Name, State: in.State, Port: in.Port, HTTP: in.HTTP, Log: in.Log, Timeout: time.Duration(in.TimeoutSeconds) * time.Second})
			}),
		},
		{
			name: "container_control", title: "Start, stop or restart",
			description: "Start, stop or restart an existing container. This affects containers the person made, so do it only when asked to.",
			input: object(properties{
				"name":   text("Container name"),
				"action": map[string]any{"type": "string", "enum": []string{"start", "stop", "restart"}},
			}, "name", "action"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Name   string `json:"name"`
				Action string `json:"action"`
			}) (any, error) {
				return o.Control(ctx, in.Name, in.Action)
			}),
		},
		{
			name: "sandbox_run", title: "Run once in a fresh sandbox", sandbox: true,
			description: "Run one command in a new Linux VM and delete the VM afterwards. The quickest way to run code safely. Needs script or command.",
			input:       object(runProps),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Image          string   `json:"image"`
				Mounts         []string `json:"mounts"`
				Env            []string `json:"env"`
				CPUs           int      `json:"cpus"`
				Memory         string   `json:"memory"`
				Offline        bool     `json:"offline"`
				Purpose        string   `json:"purpose"`
				Command        []string `json:"command"`
				Script         string   `json:"script"`
				Stdin          string   `json:"stdin"`
				TimeoutSeconds int      `json:"timeoutSeconds"`
			}) (any, error) {
				create := sandboxInput{Image: in.Image, Mounts: in.Mounts, Env: in.Env, CPUs: in.CPUs, Memory: in.Memory, Offline: in.Offline, Purpose: in.Purpose}.request()
				exec := execInput{Command: in.Command, Script: in.Script, Stdin: in.Stdin, TimeoutSeconds: in.TimeoutSeconds}.request("")
				if exec.Timeout > 0 {
					create.TTL = min(exec.Timeout+time.Minute, 24*time.Hour)
				}
				return o.RunSandbox(ctx, create, exec)
			}),
		},
		{
			name: "sandbox_create", title: "Create a sandbox", sandbox: true,
			description: "Start a Linux VM that stays up for several commands. It boots in about half a second once the image is on this Mac, and deletes itself when it expires.",
			input:       object(createProps),
			run: typed(func(ctx context.Context, o *ops.Ops, in sandboxInput) (any, error) {
				return o.CreateSandbox(ctx, in.request())
			}),
		},
		{
			name: "sandbox_exec", title: "Run in a sandbox", sandbox: true,
			description: "Run a command in a sandbox and get its exit code and output. Files and installed packages stay for the next command; the working folder and variables do not. Needs script or command.",
			input:       object(execProps, "sandbox"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Sandbox string `json:"sandbox"`
				execInput
			}) (any, error) {
				return o.ExecSandbox(ctx, in.request(in.Sandbox))
			}),
		},
		{
			name: "sandbox_write_file", title: "Write a file", sandbox: true,
			description: "Write a text file into a sandbox, creating its folder.",
			input: object(properties{
				"sandbox": text("Sandbox name"), "path": text("Absolute path"), "content": text("The whole file"),
			}, "sandbox", "path", "content"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Sandbox string `json:"sandbox"`
				Path    string `json:"path"`
				Content string `json:"content"`
			}) (any, error) {
				if err := o.WriteFile(ctx, in.Sandbox, in.Path, strings.NewReader(in.Content)); err != nil {
					return nil, err
				}
				return map[string]any{"sandbox": in.Sandbox, "path": in.Path, "bytes": len(in.Content)}, nil
			}),
		},
		{
			name: "sandbox_read_file", title: "Read a file", sandbox: true, readOnly: true,
			description: "Read a text file from a sandbox.",
			input: object(properties{
				"sandbox": text("Sandbox name"), "path": text("Path of the file"), "maxBytes": integer("Read at most this much. Default 65536"),
			}, "sandbox", "path"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Sandbox  string `json:"sandbox"`
				Path     string `json:"path"`
				MaxBytes int    `json:"maxBytes"`
			}) (any, error) {
				content, truncated, err := o.ReadFile(ctx, in.Sandbox, in.Path, in.MaxBytes)
				if err != nil {
					return nil, err
				}
				return map[string]any{"sandbox": in.Sandbox, "path": in.Path, "content": content, "truncated": truncated}, nil
			}),
		},
		{
			name: "sandbox_snapshot", title: "Snapshot a sandbox", sandbox: true,
			description: "Save a sandbox's filesystem as an image. Create new sandboxes from it to try several things from the same starting point, or to skip installing packages again. Mounted folders are not included.",
			input: object(properties{
				"sandbox": text("Sandbox name"), "image": text("Image name to save as. A name is made up if you leave it out"),
			}, "sandbox"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Sandbox string `json:"sandbox"`
				Image   string `json:"image"`
			}) (any, error) {
				image, err := o.SnapshotSandbox(ctx, in.Sandbox, in.Image)
				if err != nil {
					return nil, err
				}
				return map[string]string{"sandbox": in.Sandbox, "image": image}, nil
			}),
		},
		{
			name: "sandbox_list", title: "List sandboxes", sandbox: true, readOnly: true, input: object(properties{}),
			description: "Sandboxes that exist now, who made them and when they expire.",
			run: typed(func(ctx context.Context, o *ops.Ops, _ struct{}) (any, error) {
				sandboxes, err := o.Sandboxes(ctx)
				return map[string]any{"sandboxes": sandboxes}, err
			}),
		},
		{
			name: "sandbox_delete", title: "Delete a sandbox", sandbox: true,
			description: "Delete a sandbox now instead of waiting for it to expire. Refuses anything that is not a sandbox.",
			input:       object(properties{"sandbox": text("Sandbox name")}, "sandbox"),
			run: typed(func(ctx context.Context, o *ops.Ops, in struct {
				Sandbox string `json:"sandbox"`
			}) (any, error) {
				if err := o.DeleteSandbox(ctx, in.Sandbox); err != nil {
					return nil, err
				}
				return map[string]string{"deleted": in.Sandbox}, nil
			}),
		},
	}
}
