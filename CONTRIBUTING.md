# Contributing

You need Go 1.26 or newer. You do not need Apple's `container` for most work:

```sh
go run ./cmd/boxcrane --demo    # the whole interface on made-up containers
go test ./...
```

Before opening a pull request, run `gofmt -l .`, `go vet ./...` and `go test -race ./...`. Keep each pull request to one thing, and add a test when behaviour changes.

## Where things are

| Folder | What is in it |
| --- | --- |
| `internal/tui` | the interface. `layout.go` decides where things go, `view.go` draws them, `yard.go` is the Yard |
| `internal/ops` | operations for scripts and agents, including sandboxes |
| `internal/cli`, `internal/mcp` | the command line and the MCP server, both thin layers over `ops` |
| `internal/compose` | reading and running Compose files |
| `internal/containercli` | calls to Apple's `container` and what it answers |
| `internal/demo` | the made-up containers |
| `web` | the same demo for a browser, used by the website in `docs` |

If `container` changes its output, add what it prints now to `internal/containercli/testdata` and make the tests pass for old and new.

After changing how something looks, update the README pictures with `go run ./tools/media`. After changing the agent guide, run `go run ./cmd/boxcrane guide > docs/agent-guide.md`.
