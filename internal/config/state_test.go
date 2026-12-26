package config

import "testing"

func TestStateIsRemembered(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", "")
	if LoadState() != (State{}) {
		t.Fatal("state appeared from nowhere")
	}
	if err := SaveState(State{Theme: "nord"}); err != nil {
		t.Fatal(err)
	}
	if LoadState().Theme != "nord" {
		t.Fatal("the theme was forgotten")
	}
}
