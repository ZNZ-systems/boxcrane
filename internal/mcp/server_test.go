package mcp

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/pzep1/lazycontainer/internal/ops"
	"github.com/pzep1/lazycontainer/internal/ops/opstest"
)

type session struct {
	t   *testing.T
	in  io.WriteCloser
	out *bufio.Scanner
	end chan error
}

func start(t *testing.T, o *ops.Ops, opts Options) *session {
	t.Helper()
	inRead, inWrite := io.Pipe()
	outRead, outWrite := io.Pipe()
	s := &session{t: t, in: inWrite, out: bufio.NewScanner(outRead), end: make(chan error, 1)}
	go func() {
		err := New(o, opts).Serve(context.Background(), inRead, outWrite)
		_ = outWrite.Close()
		s.end <- err
	}()
	t.Cleanup(func() { _ = inWrite.Close(); go io.Copy(io.Discard, outRead) })
	return s
}

func (s *session) send(message string) {
	if _, err := io.WriteString(s.in, message+"\n"); err != nil {
		s.t.Fatal(err)
	}
}

func (s *session) read() map[string]any {
	s.t.Helper()
	if !s.out.Scan() {
		s.t.Fatal("the server closed its output")
	}
	var message map[string]any
	if err := json.Unmarshal(s.out.Bytes(), &message); err != nil {
		s.t.Fatalf("not one JSON message per line: %q", s.out.Text())
	}
	return message
}

func TestHandshakeAndTools(t *testing.T) {
	o, _ := opstest.New()
	s := start(t, o, Options{Version: "1.2.3"})
	s.send(`{"jsonrpc":"2.0","id":"a","method":"initialize","params":{"protocolVersion":"2025-06-18","clientInfo":{"name":"some-agent"}}}`)
	result := s.read()["result"].(map[string]any)
	if result["protocolVersion"] != "2025-06-18" || o.Owner != "some-agent" {
		t.Fatalf("handshake: %v, owner %q", result, o.Owner)
	}
	s.send(`{"jsonrpc":"2.0","method":"notifications/initialized"}`)
	s.send(`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`)
	for _, entry := range s.read()["result"].(map[string]any)["tools"].([]any) {
		tool := entry.(map[string]any)
		schema := tool["inputSchema"].(map[string]any)
		if schema["type"] != "object" || tool["description"] == "" {
			t.Errorf("tool %v is badly described", tool["name"])
		}
		props := schema["properties"].(map[string]any)
		if required, ok := schema["required"].([]any); ok {
			for _, name := range required {
				if props[name.(string)] == nil {
					t.Errorf("tool %v requires %v, which it does not define", tool["name"], name)
				}
			}
		}
	}
}

func TestModesLimitTools(t *testing.T) {
	o, _ := opstest.New()
	for _, tool := range New(o, Options{ReadOnly: true}).tools {
		if !tool.readOnly {
			t.Errorf("read-only mode offers %s", tool.name)
		}
	}
	for _, tool := range New(o, Options{SandboxOnly: true}).tools {
		if !strings.HasPrefix(tool.name, "sandbox_") {
			t.Errorf("sandbox-only mode offers %s", tool.name)
		}
	}
	// A hidden tool must not be callable either.
	s := start(t, o, Options{SandboxOnly: true})
	s.send(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"container_control","arguments":{"name":"web","action":"stop"}}}`)
	if s.read()["error"] == nil {
		t.Fatal("a tool outside the mode ran")
	}
}

func TestToolCallsAnswerWithStructuredResults(t *testing.T) {
	o, cli := opstest.New(opstest.Container("web", "running"))
	cli.OnExec = func(context.Context, string, []string) (ops.Output, error) {
		return ops.Output{Stdout: []byte("<ok> & done"), ExitCode: 1}, nil
	}
	s := start(t, o, Options{})
	call := func(tool string, arguments string) (map[string]any, bool) {
		t.Helper()
		s.send(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"` + tool + `","arguments":` + arguments + `}}`)
		result := s.read()["result"].(map[string]any)
		text := result["content"].([]any)[0].(map[string]any)["text"].(string)
		var parsed map[string]any
		if err := json.Unmarshal([]byte(text), &parsed); err != nil {
			t.Fatalf("text content is not the JSON result: %q", text)
		}
		failed, _ := result["isError"].(bool)
		return result["structuredContent"].(map[string]any), failed
	}
	created, failed := call("sandbox_create", `{"purpose":"test"}`)
	if failed {
		t.Fatalf("create failed: %v", created)
	}
	name := created["name"].(string)
	// A failing command is an answer, not a tool error.
	result, failed := call("sandbox_exec", `{"sandbox":"`+name+`","script":"false"}`)
	if failed || result["exitCode"] != 1.0 || result["stdout"] != "<ok> & done" {
		t.Fatalf("exec = %v, failed %v", result, failed)
	}
	for arguments, code := range map[string]string{
		`{"sandbox":"web","script":"ls"}`:           ops.CodeNotSandbox,
		`{"sandbox":"nope","script":"ls"}`:          ops.CodeNotFound,
		`{"sandbox":"` + name + `","scrip":"typo"}`: ops.CodeInvalid,
		`{"sandbox":"` + name + `"}`:                ops.CodeInvalid,
	} {
		result, failed := call("sandbox_exec", arguments)
		if !failed || result["error"].(map[string]any)["code"] != code {
			t.Errorf("%s = %v, want %s", arguments, result, code)
		}
	}
}

func TestSlowCallsDoNotBlockAndCanBeCancelled(t *testing.T) {
	o, cli := opstest.New()
	sandbox, _ := o.CreateSandbox(context.Background(), ops.SandboxRequest{})
	stopped := make(chan struct{})
	cli.OnExec = func(ctx context.Context, _ string, _ []string) (ops.Output, error) {
		<-ctx.Done()
		close(stopped)
		return ops.Output{}, ctx.Err()
	}
	s := start(t, o, Options{})
	s.send(`{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"sandbox_exec","arguments":{"sandbox":"` + sandbox.Name + `","script":"sleep 99"}}}`)
	s.send(`{"jsonrpc":"2.0","id":8,"method":"ping"}`)
	if got := s.read()["id"]; got != 8.0 {
		t.Fatalf("ping waited for the slow call; got %v first", got)
	}
	s.send(`{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":7}}`)
	select {
	case <-stopped:
	case <-time.After(2 * time.Second):
		t.Fatal("cancelling did not stop the command")
	}
	_ = s.in.Close()
	if err := <-s.end; err != nil {
		t.Fatal(err)
	}
}

func TestBadMessages(t *testing.T) {
	o, _ := opstest.New()
	s := start(t, o, Options{})
	for _, tt := range []struct {
		message string
		code    float64
	}{
		{`{oops`, parseError},
		{`{"jsonrpc":"2.0","id":1,"method":"nope"}`, unknownMethod},
		{`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"nope"}}`, invalidParams},
		{`{"jsonrpc":"2.0","id":1}`, invalidRequest},
	} {
		message, code := tt.message, tt.code
		s.send(message)
		answer := s.read()
		if answer["error"] == nil || answer["error"].(map[string]any)["code"] != code {
			t.Errorf("%s: %v, want code %v", message, answer, code)
		}
	}
}

func TestServeStopsWhenAsked(t *testing.T) {
	o, _ := opstest.New()
	in, _ := io.Pipe() // never closed, like an agent that is still there
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- New(o, Options{}).Serve(ctx, in, io.Discard) }()
	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("the server ignored the request to stop")
	}
}
