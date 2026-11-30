package repofile

import (
	"bytes"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"testing"
)

func TestOutside(t *testing.T) {
	t.Parallel()
	tests := []struct {
		path string
		want bool
	}{
		{"menu/commands.yaml", false},
		{"commands.yaml", false},
		{"./menu/commands.yaml", false},
		{"a..b/c.yaml", false},
		{"/etc/passwd", true},
		{"~/m.yaml", true},
		{"~", true},
		{"https://x/m.yaml", true},
		{"git@host:repo/m.yaml", true},
		{"../m.yaml", true},
		{"a/../../m.yaml", true},
		{"a/..", true},
		{`a\..\m.yaml`, true},
		{"", false},
	}
	for _, tc := range tests {
		t.Run(tc.path, func(t *testing.T) {
			t.Parallel()
			if got := Outside(tc.path); got != tc.want {
				t.Errorf("Outside(%q) = %v, want %v", tc.path, got, tc.want)
			}
		})
	}
}

func write(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestReadReturnsTheFile(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	write(t, filepath.Join(root, "menu", "commands.yaml"), []byte("- command: start\n"))
	got, err := Read(root, "menu/commands.yaml", 1024)
	if err != nil {
		t.Fatalf("Read error = %v", err)
	}
	if string(got) != "- command: start\n" {
		t.Errorf("Read = %q", got)
	}
}

func TestReadMissingMatchesNotExist(t *testing.T) {
	t.Parallel()
	_, err := Read(t.TempDir(), "nope.yaml", 1024)
	if !errors.Is(err, fs.ErrNotExist) {
		t.Errorf("Read error = %v, want fs.ErrNotExist", err)
	}
}

func TestReadRefusesOutside(t *testing.T) {
	t.Parallel()
	for _, p := range []string{"/abs.yaml", "~/m.yaml", "https://x/m.yaml", "../m.yaml"} {
		if _, err := Read(t.TempDir(), p, 1024); !errors.Is(err, ErrOutside) {
			t.Errorf("Read(%q) error = %v, want ErrOutside", p, err)
		}
	}
}

func TestReadRefusesSymlink(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	write(t, filepath.Join(root, "real.yaml"), []byte("[]"))
	if err := os.Symlink("real.yaml", filepath.Join(root, "link.yaml")); err != nil {
		t.Fatalf("symlink: %v", err)
	}
	if _, err := Read(root, "link.yaml", 1024); !errors.Is(err, ErrSymlink) {
		t.Errorf("Read error = %v, want ErrSymlink", err)
	}
}

func TestReadRefusesSymlinkedParentEscape(t *testing.T) {
	t.Parallel()
	outer := t.TempDir()
	root := filepath.Join(outer, "repo")
	secret := filepath.Join(outer, "secret")
	write(t, filepath.Join(secret, "m.yaml"), []byte("[]"))
	if err := os.MkdirAll(root, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(secret, filepath.Join(root, "menu")); err != nil {
		t.Fatalf("symlink: %v", err)
	}
	got, err := Read(root, "menu/m.yaml", 1024)
	if err == nil {
		t.Fatalf("Read followed a symlinked parent out of the root: %q", got)
	}
}

func TestReadRefusesOverLimit(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	write(t, filepath.Join(root, "big.yaml"), bytes.Repeat([]byte("a"), 11))
	write(t, filepath.Join(root, "edge.yaml"), bytes.Repeat([]byte("a"), 10))
	if _, err := Read(root, "big.yaml", 10); !errors.Is(err, ErrTooLarge) {
		t.Errorf("Read(11 bytes, limit 10) error = %v, want ErrTooLarge", err)
	}
	if got, err := Read(root, "edge.yaml", 10); err != nil || len(got) != 10 {
		t.Errorf("Read(10 bytes, limit 10) = %d bytes, %v; want the file", len(got), err)
	}
}

func TestReadRefusesDirectory(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "menu"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := Read(root, "menu", 1024); !errors.Is(err, ErrNotRegular) {
		t.Errorf("Read error = %v, want ErrNotRegular", err)
	}
}
