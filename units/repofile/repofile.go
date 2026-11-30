// Package repofile reads one file named by a repo-relative path: the path rule
// (nothing absolute, under the home, a URL or holding `..`), a refusal of a
// symlink, and a size cap. It imports nothing outside the standard library.
package repofile

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"slices"
	"strings"
)

// The refusals of Read; match them with errors.Is.
var (
	// ErrOutside: the path leaves the repo (see Outside).
	ErrOutside = errors.New("path is outside the repo")
	// ErrSymlink: the file is a symbolic link.
	ErrSymlink = errors.New("path is a symlink")
	// ErrNotRegular: the path is not a regular file (a directory, a device).
	ErrNotRegular = errors.New("path is not a regular file")
	// ErrTooLarge: the file is over the limit.
	ErrTooLarge = errors.New("file is over the size limit")
)

// Outside reports whether a path leaves the repo: absolute, under the home, a
// URL, or holding `..`.
func Outside(p string) bool {
	if strings.HasPrefix(p, "/") || strings.HasPrefix(p, "~") || strings.Contains(p, "://") || strings.HasPrefix(p, "git@") {
		return true
	}
	return slices.Contains(strings.Split(strings.ReplaceAll(p, "\\", "/"), "/"), "..")
}

// Read returns the bytes of the regular file rel under root, at most limit
// bytes. rel that is Outside is ErrOutside; a symlink is ErrSymlink; anything
// but a regular file is ErrNotRegular; a file over limit, at the stat or once
// read (it grew), is ErrTooLarge. A symlinked parent directory that leads out
// of root is refused by the root itself. A missing file returns an error that
// matches fs.ErrNotExist.
func Read(root, rel string, limit int64) ([]byte, error) {
	if Outside(rel) {
		return nil, ErrOutside
	}
	r, err := os.OpenRoot(root)
	if err != nil {
		return nil, fmt.Errorf("repofile: open the repo: %w", err)
	}
	defer func() { _ = r.Close() }()

	info, err := r.Lstat(rel)
	if err != nil {
		return nil, fmt.Errorf("repofile: %w", err)
	}
	switch {
	case info.Mode()&fs.ModeSymlink != 0:
		return nil, ErrSymlink
	case !info.Mode().IsRegular():
		return nil, ErrNotRegular
	case info.Size() > limit:
		return nil, ErrTooLarge
	}

	f, err := r.Open(rel)
	if err != nil {
		return nil, fmt.Errorf("repofile: %w", err)
	}
	defer func() { _ = f.Close() }()

	data, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, fmt.Errorf("repofile: read %s: %w", rel, err)
	}
	if int64(len(data)) > limit {
		return nil, ErrTooLarge
	}
	return data, nil
}
