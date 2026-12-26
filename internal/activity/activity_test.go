package activity

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/pzep1/lazycontainer/internal/ops"
)

func TestJournal(t *testing.T) {
	journal := Journal{Path: filepath.Join(t.TempDir(), "new", "activity.jsonl")}
	if entries, err := journal.Recent("", 10); err != nil || entries != nil {
		t.Fatalf("empty journal: %v %v", entries, err)
	}
	for _, entry := range []ops.Activity{{Sandbox: "a", Command: "one"}, {Sandbox: "b", Command: "two"}, {Sandbox: "a", Command: "three"}} {
		if err := journal.Append(entry); err != nil {
			t.Fatal(err)
		}
	}
	entries, err := journal.Recent("a", 1)
	if err != nil || len(entries) != 1 || entries[0].Command != "three" {
		t.Fatalf("recent = %+v, %v", entries, err)
	}
	info, _ := os.Stat(journal.Path)
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("the journal can be read by others: %v", info.Mode())
	}
}

func TestJournalStaysSmall(t *testing.T) {
	journal := Journal{Path: filepath.Join(t.TempDir(), "activity.jsonl")}
	line := `{"sandbox":"old","command":"` + strings.Repeat("x", 1000) + `"}` + "\n"
	if err := os.WriteFile(journal.Path, []byte(strings.Repeat(line, maxSize/len(line)+1)), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := journal.Append(ops.Activity{Sandbox: "new"}); err != nil {
		t.Fatal(err)
	}
	info, _ := os.Stat(journal.Path)
	if info.Size() > maxSize*3/4 {
		t.Fatalf("journal is still %d bytes", info.Size())
	}
	if entries, err := journal.Recent("new", 0); err != nil || len(entries) != 1 {
		t.Fatalf("lost the new entry: %v %v", entries, err)
	}
}
