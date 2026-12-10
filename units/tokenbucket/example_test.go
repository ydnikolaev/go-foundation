package tokenbucket_test

import (
	"fmt"
	"time"

	"github.com/ydnikolaev/go-foundation/units/tokenbucket"
)

// Example takes from a bucket of two tokens a second. The clock is fixed so the output never moves; a service calls
// New and Wait instead.
func Example() {
	now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	bucket, err := tokenbucket.NewWithClock(2, func() time.Time { return now })
	if err != nil {
		fmt.Println(err)
		return
	}
	for range 3 {
		fmt.Println(bucket.Take())
	}
	now = now.Add(500 * time.Millisecond)
	fmt.Println(bucket.Take())
	// Output:
	// 0s
	// 0s
	// 500ms
	// 0s
}
