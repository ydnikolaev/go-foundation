# tokenbucket

A process-local token bucket that paces work: a caller waits for a token, the bucket refills at a steady rate and holds
at most one second of tokens. It paces one process (sends to a mail relay, calls to an API). It is not a per-client
request limiter and its state is not shared between processes. Standard library only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/tokenbucket@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. Build one bucket per thing you pace, at start-up: `b, err := tokenbucket.New(rate)`. Share it between every
   goroutine that sends to that target; it is safe for concurrent use.
2. Call `b.Wait(ctx)` before each send. It returns `nil` once it has taken a token.
3. When `ctx` ends first, `Wait` returns an error that matches `errors.Is(err, context.Canceled)` or
   `context.DeadlineExceeded`: do not send.
4. A caller with its own scheduler uses `Take` instead: `0` means a token was taken, any other value is how long to
   wait before asking again.

## Configure

| argument | meaning | default |
|---|---|---|
| `rate` | tokens per second, and also the most the bucket holds; use 1 or more; zero or negative is `ErrRate` | none |
| `now` (`NewWithClock` only) | the time the refill is computed from | `time.Now` |

The bucket starts full, so the first `rate` calls (whole tokens) pass at once and the pace applies after them.

## API

<!-- api: devkit foundation api; do not edit -->
```go
VARIABLES
var ErrRate = errors.New("tokenbucket: rate must be positive")
TYPES
type Bucket struct {
	// Has unexported fields.
}
func New(rate float64) (*Bucket, error)
func NewWithClock(rate float64, now func() time.Time) (*Bucket, error)
func (b *Bucket) Take() time.Duration
func (b *Bucket) Wait(ctx context.Context) error
```

## Example

Two tokens a second, read from a fixed clock (this is `Example`, compiled and run by the unit's tests):

```go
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
	// prints 0s, 0s, 500ms, 0s
```

## Extension points

- `NewWithClock` takes the clock the refill reads, so a test drives the refill through `Take` without sleeping.
- `Take` is the non-blocking half of `Wait`: build another waiting policy (a retry queue, a skip) on top of it.

## Do not

- Do not pass a rate below 1: the bucket then never holds a whole token, `Take` never returns 0 and `Wait` blocks until
  the context ends.
- Do not rely on the `NewWithClock` clock to drive `Wait`: `Wait` sleeps on real timers, so with a frozen clock and an
  empty bucket it loops until the context ends.
- Do not use it to limit incoming requests per user or address: it is one bucket with no key.
- Do not treat it as a limit across processes: each process has its own bucket, so N processes send at N times the rate.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: tokenbucket@<sha>` and a removal row.
