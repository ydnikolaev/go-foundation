# repofile

A guarded read of one file under a root, for a relative path that the caller did not write (a path named in a config
file or typed by a user). It applies a path rule, refuses a symlink and anything but a regular file, and caps the size.
It reads through `os.Root`. Standard library only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/repofile@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. Call `repofile.Read(root, rel, limit)`: `root` is a directory you trust, `rel` is the supplied path.
2. Tell the refusals apart with `errors.Is`: `ErrOutside`, `ErrSymlink`, `ErrNotRegular` and `ErrTooLarge`. A missing
   file matches `fs.ErrNotExist`.
3. `Outside(p)` applies the path rule alone, for validating a path before anything is read: absolute, starting with `~`,
   a URL (`://` or a `git@` prefix) or holding a `..` segment. It looks at the text only, not at the disk.

## Configure

There are no options and no package state. The size cap is the `limit` argument of each `Read`, in bytes; a file of
exactly `limit` bytes is returned, a larger one is refused.

## API

<!-- api: devkit foundation api; do not edit -->
```go
VARIABLES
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
FUNCTIONS
func Outside(p string) bool
func Read(root, rel string, limit int64) ([]byte, error)
```

## Example

This is `Example`, compiled and run by the unit's tests; it reads from the unit's own directory:

```go
// go.mod is a regular file under the root ".".
data, err := repofile.Read(".", "go.mod", 1<<16)
fmt.Println(len(data) > 0, err)

// A path that leaves the root is refused before anything is opened.
_, err = repofile.Read(".", "../secret.yaml", 1<<16)
fmt.Println(errors.Is(err, repofile.ErrOutside))

// A file over the limit is refused, not truncated.
_, err = repofile.Read(".", "go.mod", 1)
fmt.Println(errors.Is(err, repofile.ErrTooLarge))
// Output:
// true <nil>
// true
// true
```

## Extension points

- `Outside` is exported, so a caller can reject a path early with the same rule `Read` uses.
- The refusals are sentinel errors: a caller maps them with `errors.Is` to its own messages.

## Do not

- Do not take `root` from the same untrusted source as `rel`: the guard is relative to `root`.
- Do not rely on the symlink refusal while another process can change the tree: it is checked before the open, so a file
  swapped for a symlink in between is followed if its target stays under `root`.
- Do not expect a symlinked parent directory to be refused when it stays under `root`: it is followed.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: repofile@<sha>` and a removal row.
