// Package mcp serves boxcrane's operations to agents over the Model Context
// Protocol: JSON-RPC 2.0, one message per line, on standard input and output.
package mcp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"sync"

	"github.com/pzep1/boxcrane/internal/appmeta"
	"github.com/pzep1/boxcrane/internal/ops"
)

// protocolVersions this server can speak, newest first. 2025-03-26 is missing on
// purpose: only that version sends several messages as one.
var protocolVersions = []string{"2025-11-25", "2025-06-18", "2024-11-05"}

const instructions = `Tools for Apple containers on this Mac. Each container is its own lightweight Linux VM.

Use a sandbox to run code you do not want on the Mac: sandbox_run for one command, or sandbox_create followed by sandbox_exec for several. Mount the project folder to work on real files. Sandboxes delete themselves when they expire; delete them earlier with sandbox_delete when you are done.

After starting something, call container_wait instead of sleeping. When a container misbehaves, call container_diagnose first.

A command that exits non-zero is a normal result: read exitCode, stdout and stderr. Errors carry a code and usually a hint.

The person at this Mac can see every sandbox and the commands you ran by opening boxcrane.`

// Options limit what the server offers.
type Options struct {
	Version     string
	ReadOnly    bool
	SandboxOnly bool
	KeepOwner   bool // do not name sandboxes after the client
}

type Server struct {
	ops   *ops.Ops
	opts  Options
	tools []tool

	write sync.Mutex
	out   io.Writer

	mu      sync.Mutex
	running map[string]context.CancelFunc
}

func New(o *ops.Ops, opts Options) *Server {
	s := &Server{ops: o, opts: opts, running: map[string]context.CancelFunc{}}
	for _, t := range allTools() {
		if opts.ReadOnly && !t.readOnly || opts.SandboxOnly && !t.sandbox {
			continue
		}
		s.tools = append(s.tools, t)
	}
	return s
}

type request struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type response struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

const (
	parseError     = -32700
	invalidRequest = -32600
	unknownMethod  = -32601
	invalidParams  = -32602
)

// Serve answers messages until in ends. Tool calls run concurrently, so a long
// command does not hold up a quick question.
func (s *Server) Serve(ctx context.Context, in io.Reader, out io.Writer) error {
	s.out = out
	ctx, cancel := context.WithCancel(ctx)
	var calls sync.WaitGroup
	defer calls.Wait()
	defer cancel() // input is gone, so nobody is waiting for the answers

	// Reading happens on the side, so that a request to stop is not held up by
	// waiting for input.
	type input struct {
		line []byte
		err  error
	}
	lines := make(chan input)
	go func() {
		reader := bufio.NewReader(in)
		for {
			line, err := reader.ReadBytes('\n')
			select {
			case lines <- input{line, err}:
			case <-ctx.Done():
				return
			}
			if err != nil {
				return
			}
		}
	}()
	for {
		select {
		case <-ctx.Done():
			return nil
		case next := <-lines:
			if message := bytes.TrimSpace(next.line); len(message) > 0 {
				s.handle(ctx, &calls, message)
			}
			if errors.Is(next.err, io.EOF) {
				return nil
			}
			if next.err != nil {
				return next.err
			}
		}
	}
}

func (s *Server) handle(ctx context.Context, calls *sync.WaitGroup, message []byte) {
	var req request
	if err := json.Unmarshal(message, &req); err != nil {
		s.fail(json.RawMessage("null"), parseError, "not valid JSON")
		return
	}
	if req.Method == "" {
		if len(req.ID) > 0 && !bytes.Contains(message, []byte(`"result"`)) && !bytes.Contains(message, []byte(`"error"`)) {
			s.fail(req.ID, invalidRequest, "method is missing")
		}
		return // a response to something we never asked
	}
	if len(req.ID) == 0 {
		s.notified(req)
		return
	}
	switch req.Method {
	case "initialize":
		s.initialize(req)
	case "ping":
		s.reply(req.ID, struct{}{})
	case "tools/list":
		s.reply(req.ID, map[string]any{"tools": s.describe()})
	case "tools/call":
		// Registered here and not in the goroutine, so a cancellation that
		// follows immediately finds it.
		callCtx, cancel := context.WithCancel(ctx)
		s.mu.Lock()
		s.running[string(req.ID)] = cancel
		s.mu.Unlock()
		calls.Add(1)
		go func() {
			defer calls.Done()
			defer func() {
				s.mu.Lock()
				delete(s.running, string(req.ID))
				s.mu.Unlock()
				cancel()
			}()
			s.call(callCtx, req)
		}()
	default:
		s.fail(req.ID, unknownMethod, "unknown method "+req.Method)
	}
}

func (s *Server) notified(req request) {
	if req.Method != "notifications/cancelled" {
		return
	}
	var params struct {
		RequestID json.RawMessage `json:"requestId"`
	}
	if json.Unmarshal(req.Params, &params) != nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if cancel := s.running[string(params.RequestID)]; cancel != nil {
		cancel()
	}
}

func (s *Server) initialize(req request) {
	var params struct {
		ProtocolVersion string `json:"protocolVersion"`
		ClientInfo      struct {
			Name string `json:"name"`
		} `json:"clientInfo"`
	}
	_ = json.Unmarshal(req.Params, &params)
	if name := strings.TrimSpace(params.ClientInfo.Name); name != "" && !s.opts.KeepOwner {
		s.ops.Owner = name
	}
	version := protocolVersions[0]
	if slices.Contains(protocolVersions, params.ProtocolVersion) {
		version = params.ProtocolVersion
	}
	s.reply(req.ID, map[string]any{
		"protocolVersion": version,
		"capabilities":    map[string]any{"tools": map[string]any{}},
		"serverInfo":      map[string]string{"name": appmeta.Name, "version": s.opts.Version},
		"instructions":    instructions,
	})
}

func (s *Server) call(ctx context.Context, req request) {
	var params struct {
		Name      string          `json:"name"`
		Arguments json.RawMessage `json:"arguments"`
	}
	if err := json.Unmarshal(req.Params, &params); err != nil {
		s.fail(req.ID, invalidParams, "params are not an object")
		return
	}
	i := slices.IndexFunc(s.tools, func(t tool) bool { return t.name == params.Name })
	if i < 0 {
		s.fail(req.ID, invalidParams, fmt.Sprintf("unknown tool %q", params.Name))
		return
	}
	result, err := s.tools[i].run(ctx, s.ops, params.Arguments)
	if ctx.Err() != nil {
		return // cancelled: the client no longer wants an answer
	}
	if err != nil {
		result = map[string]*ops.Error{"error": ops.AsError(err)}
	}
	text, marshalErr := encode(result)
	if marshalErr != nil {
		s.fail(req.ID, invalidRequest, marshalErr.Error())
		return
	}
	answer := map[string]any{
		"content":           []map[string]string{{"type": "text", "text": text}},
		"structuredContent": result,
	}
	if err != nil {
		answer["isError"] = true
	}
	s.reply(req.ID, answer)
}

func encode(value any) (string, error) {
	var b strings.Builder
	encoder := json.NewEncoder(&b)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return "", err
	}
	return strings.TrimSpace(b.String()), nil
}

func (s *Server) reply(id json.RawMessage, result any) {
	s.send(response{JSONRPC: "2.0", ID: id, Result: result})
}

func (s *Server) fail(id json.RawMessage, code int, message string) {
	s.send(response{JSONRPC: "2.0", ID: id, Error: &rpcError{Code: code, Message: message}})
}

func (s *Server) send(message response) {
	text, err := encode(message)
	if err != nil {
		return
	}
	s.write.Lock()
	defer s.write.Unlock()
	_, _ = io.WriteString(s.out, text+"\n")
}
