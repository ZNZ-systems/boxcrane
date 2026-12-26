package term

import "testing"

func TestReplies(t *testing.T) {
	for _, tt := range []struct {
		reply string
		want  Abilities
	}{
		{"\x1b]11;rgb:0000/0000/0000\x1b\\\x1b_Gi=31;OK\x1b\\\x1b[?62;22;52c", Abilities{Images: true}},
		{"\x1b]11;rgb:ffff/fafa/f0f0\a\x1b[?1;2c", Abilities{Light: true}},
		{"\x1b]11;rgb:f/f/f\x1b\\\x1b[?1;2c", Abilities{Light: true}},
		{"\x1b_Gi=31;ENOTSUPPORTED\x1b\\\x1b[?1;2c", Abilities{}},
		{"\x1b[?1;2c", Abilities{}},
	} {
		if got := understand([]byte(tt.reply)); got != tt.want {
			t.Errorf("%q: %+v, want %+v", tt.reply, got, tt.want)
		}
		if !complete([]byte(tt.reply)) {
			t.Errorf("%q: still waiting", tt.reply)
		}
	}
	if complete([]byte("\x1b_Gi=31;OK\x1b\\\x1b[?62")) {
		t.Fatal("stopped reading before the answer was complete")
	}
}
