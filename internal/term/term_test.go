package term

import "testing"

func TestReplies(t *testing.T) {
	yes := []byte("\x1b_Gi=31;OK\x1b\\\x1b[?62;22;52c")
	no := []byte("\x1b[?1;2c")
	if !answersYes(yes) || !complete(yes) {
		t.Fatal("a terminal with graphics was not recognised")
	}
	if answersYes(no) || !complete(no) {
		t.Fatal("a terminal without graphics was misread")
	}
	if complete([]byte("\x1b_Gi=31;OK\x1b\\\x1b[?62")) {
		t.Fatal("stopped reading before the answer was complete")
	}
}
