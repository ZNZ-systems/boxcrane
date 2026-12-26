//go:build js

// This file is added to a copy of Bubble Tea when the website is built. The
// library has no browser version, and lacks only these. Nothing here is used:
// the page delivers keys and window sizes itself.
package tea

import (
	"errors"
	"os"
)

const suspendSupported = false

func suspendProcess() {}

func (p *Program) initInput() error { return nil }

func (p *Program) listenForResize(done chan struct{}) { close(done) }

func openInputTTY() (*os.File, error) { return nil, errors.New("there is no terminal in a browser") }
