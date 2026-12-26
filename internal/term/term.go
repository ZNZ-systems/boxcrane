// Package term asks the terminal what it can do.
package term

import (
	"bytes"
	"os"
	"time"

	xterm "github.com/charmbracelet/x/term"
	"golang.org/x/sys/unix"
)

// SupportsImages asks whether the terminal understands the Kitty graphics
// protocol, by sending it a one pixel question followed by one every terminal
// answers. If only the second answer arrives, there are no graphics. It has to
// run before anything else reads the terminal.
func SupportsImages(in *os.File, out *os.File) bool {
	if os.Getenv("TMUX") != "" || os.Getenv("STY") != "" {
		return false // a multiplexer would swallow or garble the pictures
	}
	if !xterm.IsTerminal(in.Fd()) || !xterm.IsTerminal(out.Fd()) {
		return false
	}
	state, err := xterm.MakeRaw(in.Fd())
	if err != nil {
		return false
	}
	defer func() { _ = xterm.Restore(in.Fd(), state) }()

	if _, err := out.WriteString("\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c"); err != nil {
		return false
	}
	return answersYes(readReply(int(in.Fd()), 400*time.Millisecond))
}

func answersYes(reply []byte) bool {
	return bytes.Contains(reply, []byte("\x1b_Gi=31;OK"))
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
