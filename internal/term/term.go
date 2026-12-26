// Package term asks the terminal what it can do.
package term

import (
	"bytes"
	"math"
	"os"
	"regexp"
	"strconv"
	"time"

	xterm "github.com/charmbracelet/x/term"
	"golang.org/x/sys/unix"
)

// Abilities is what a terminal said about itself.
type Abilities struct {
	Images bool // it understands the Kitty graphics protocol
	Light  bool // it has a light background
}

// Probe asks the terminal for its background colour, whether it can show images,
// and finally a question every terminal answers, so that silence on the first two
// means no. It has to run before anything else reads the terminal.
func Probe(in *os.File, out *os.File) Abilities {
	if !xterm.IsTerminal(in.Fd()) || !xterm.IsTerminal(out.Fd()) || os.Getenv("TERM") == "dumb" {
		return Abilities{}
	}
	state, err := xterm.MakeRaw(in.Fd())
	if err != nil {
		return Abilities{}
	}
	defer func() { _ = xterm.Restore(in.Fd(), state) }()

	question := "\x1b]11;?\x1b\\"
	if os.Getenv("TMUX") == "" && os.Getenv("STY") == "" { // a multiplexer would garble pictures
		question += "\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"
	}
	if _, err := out.WriteString(question + "\x1b[c"); err != nil {
		return Abilities{}
	}
	return understand(readReply(int(in.Fd()), 700*time.Millisecond))
}

var backgroundReply = regexp.MustCompile(`\x1b\]11;rgba?:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)`)

func understand(reply []byte) Abilities {
	abilities := Abilities{Images: bytes.Contains(reply, []byte("\x1b_Gi=31;OK"))}
	if color := backgroundReply.FindSubmatch(reply); color != nil {
		// Each part has one to four digits, and the largest value is full.
		part := func(digits []byte) float64 {
			value, _ := strconv.ParseUint(string(digits), 16, 32)
			return float64(value) / (math.Pow(16, float64(len(digits))) - 1)
		}
		abilities.Light = 0.299*part(color[1])+0.587*part(color[2])+0.114*part(color[3]) > 0.5
	}
	return abilities
}

// complete reports whether the answer to the second question has arrived.
func complete(reply []byte) bool {
	start := bytes.LastIndex(reply, []byte("\x1b[?"))
	return start >= 0 && bytes.IndexByte(reply[start:], 'c') > 0
}

func readReply(fd int, patience time.Duration) []byte {
	deadline := time.Now().Add(patience)
	var reply []byte
	buffer := make([]byte, 256)
	for !complete(reply) {
		left := time.Until(deadline)
		if left <= 0 {
			break
		}
		var ready unix.FdSet
		ready.Set(fd)
		timeout := unix.NsecToTimeval(left.Nanoseconds())
		n, err := unix.Select(fd+1, &ready, nil, nil, &timeout)
		if err == unix.EINTR {
			continue
		}
		if err != nil || n == 0 {
			break
		}
		count, err := unix.Read(fd, buffer)
		if err != nil || count <= 0 {
			break
		}
		reply = append(reply, buffer[:count]...)
	}
	return reply
}

// CellSize is the size of one character in pixels, or zeros when the terminal
// does not say.
func CellSize(out *os.File) (width int, height int) {
	size, err := unix.IoctlGetWinsize(int(out.Fd()), unix.TIOCGWINSZ)
	if err != nil || size.Col == 0 || size.Row == 0 {
		return 0, 0
	}
	return int(size.Xpixel) / int(size.Col), int(size.Ypixel) / int(size.Row)
}
