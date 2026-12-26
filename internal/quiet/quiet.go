// Package quiet keeps a library from talking to the terminal while the program
// is still loading.
//
// Bubble Tea asks the terminal for its background colour in an init function and
// waits up to five seconds for the answer. A terminal that does not answer, such
// as the ones agents run commands in, would make every command that slow, even
// --version. The question is skipped when TERM is "dumb", so that is what TERM
// says until main calls Restore.
//
// This has to happen before the library's own init. Go initialises packages in
// order of import path, each as soon as everything it imports is ready. This one
// imports only the standard library, so it is ready early, and its path sorts
// before github.com/rivo/uniseg, which the library has to wait for. Keep it that
// way: a test in cmd/lazycontainer fails if the question comes back.
package quiet

import "os"

var original, wasSet = os.LookupEnv("TERM")

func init() { _ = os.Setenv("TERM", "dumb") }

// Restore puts TERM back. Call it before anything looks at the terminal.
func Restore() {
	if wasSet {
		_ = os.Setenv("TERM", original)
	} else {
		_ = os.Unsetenv("TERM")
	}
}
