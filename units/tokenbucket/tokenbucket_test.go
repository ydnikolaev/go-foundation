// size: small
package tokenbucket_test

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/ydnikolaev/go-foundation/units/tokenbucket"
)

func TestLimiter(t *testing.T) {
	now := time.Unix(1000, 0)
	b, err := tokenbucket.NewWithClock(2, func() time.Time { return now })
	if err != nil {
		t.Fatal(err)
	}
	if b.Take() != 0 || b.Take() != 0 {
		t.Fatal("the bucket starts full: two tokens at rate 2")
	}
	if d := b.Take(); d != 500*time.Millisecond {
		t.Fatalf("third take must wait 500ms, got %v", d)
	}
	now = now.Add(500 * time.Millisecond)
	if d := b.Take(); d != 0 {
		t.Fatalf("after 500ms one token is back, got wait %v", d)
	}
	now = now.Add(time.Hour)
	if b.Take() != 0 || b.Take() != 0 || b.Take() == 0 {
		t.Fatal("the bucket is capped at the rate, not at elapsed time")
	}
}

func TestWaitHonoursTheContext(t *testing.T) {
	now := time.Unix(1000, 0)
	b, err := tokenbucket.NewWithClock(1, func() time.Time { return now })
	if err != nil {
		t.Fatal(err)
	}
	if err := b.Wait(context.Background()); err != nil {
		t.Fatalf("a full bucket must not wait: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := b.Wait(ctx); !errors.Is(err, context.Canceled) {
		t.Errorf("wait on a cancelled context = %v", err)
	}
}

func TestNewRefusesANonPositiveRate(t *testing.T) {
	for _, rate := range []float64{0, -1} {
		if _, err := tokenbucket.New(rate); !errors.Is(err, tokenbucket.ErrRate) {
			t.Errorf("New(%v) = %v, want ErrRate", rate, err)
		}
	}
}
