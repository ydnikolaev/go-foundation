package repofile_test

import (
	"errors"
	"fmt"

	"github.com/ydnikolaev/go-foundation/units/repofile"
)

func Example() {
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
}
