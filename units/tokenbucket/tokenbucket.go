// Package tokenbucket is a process-local token bucket that paces work: a caller waits for a token, the bucket refills
// at a steady rate and holds at most one second of tokens. It is a pacer for one process (sends to a relay), not a
// per-client request limiter shared by processes.
package tokenbucket

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"
)

// ErrRate is returned by New for a rate that is not positive.
var ErrRate = errors.New("tokenbucket: rate must be positive")

// Bucket is safe for concurrent use. It starts full.
type Bucket struct {
	mu     sync.Mutex
	tokens float64
	rate   float64
	last   time.Time
	now    func() time.Time
}

// New returns a full bucket that refills rate tokens per second and holds at most rate tokens.
func New(rate float64) (*Bucket, error) {
	return NewWithClock(rate, time.Now)
}

// NewWithClock is New reading time from now, so a test drives the refill without sleeping.
func NewWithClock(rate float64, now func() time.Time) (*Bucket, error) {
	if rate <= 0 {
		return nil, ErrRate
	}
	return &Bucket{tokens: rate, rate: rate, last: now(), now: now}, nil
}

// Wait blocks until a token is available, then takes it, or returns the context's error when ctx ends first.
func (b *Bucket) Wait(ctx context.Context) error {
	for {
		delay := b.Take()
		if delay == 0 {
			return nil
		}
		t := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			t.Stop()
			return fmt.Errorf("tokenbucket: wait: %w", ctx.Err())
		case <-t.C:
		}
	}
}

// Take consumes a token and returns 0, or returns how long to wait before the next one is there.
func (b *Bucket) Take() time.Duration {
	b.mu.Lock()
	defer b.mu.Unlock()
	now := b.now()
	b.tokens = min(b.rate, b.tokens+now.Sub(b.last).Seconds()*b.rate)
	b.last = now
	if b.tokens >= 1 {
		b.tokens--
		return 0
	}
	return time.Duration((1 - b.tokens) / b.rate * float64(time.Second))
}
