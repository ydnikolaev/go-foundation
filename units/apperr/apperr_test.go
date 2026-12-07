package apperr_test

import (
	"errors"
	"fmt"
	"net/http"
	"testing"
	"time"

	"github.com/ydnikolaev/go-foundation/units/apperr"
)

func TestConstructors(t *testing.T) {
	t.Parallel()
	tests := []struct {
		name       string
		err        *apperr.Error
		wantCode   apperr.Code
		wantStatus int
		wantMsg    string
	}{
		{"NotFound", apperr.NotFound("order"), apperr.CodeNotFound, http.StatusNotFound, "order not found"},
		{"Invalid", apperr.Invalid("bad name"), apperr.CodeInvalid, http.StatusUnprocessableEntity, "bad name"},
		{"Conflict", apperr.Conflict("taken"), apperr.CodeConflict, http.StatusConflict, "taken"},
		{"Unauthorized", apperr.Unauthorized("sign in"), apperr.CodeUnauthorized, http.StatusUnauthorized, "sign in"},
		{"Forbidden", apperr.Forbidden("no"), apperr.CodeForbidden, http.StatusForbidden, "no"},
		{"TooLarge", apperr.TooLarge("big"), apperr.CodeTooLarge, http.StatusRequestEntityTooLarge, "big"},
		{"TooMany", apperr.TooMany("slow down"), apperr.CodeTooMany, http.StatusTooManyRequests, "slow down"},
		{"Busy", apperr.Busy(), apperr.CodeBusy, http.StatusServiceUnavailable, "the service is busy, try again shortly"},
		{"Internal", apperr.Internal("oops"), apperr.CodeInternal, http.StatusInternalServerError, "oops"},
		{"New", apperr.New("not_ready", http.StatusConflict, "wait"), apperr.Code("not_ready"), http.StatusConflict, "wait"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()
			if tt.err.Code != tt.wantCode || tt.err.Status != tt.wantStatus || tt.err.Message != tt.wantMsg {
				t.Errorf("got {%s %d %q}, want {%s %d %q}", tt.err.Code, tt.err.Status, tt.err.Message,
					tt.wantCode, tt.wantStatus, tt.wantMsg)
			}
		})
	}
}

func TestInvalidField(t *testing.T) {
	t.Parallel()
	err := apperr.InvalidField("author", "too_long", "author is too long")
	want := apperr.FieldError{Field: "author", Reason: "too_long", Message: "author is too long"}
	if err.Code != apperr.CodeInvalid || err.Status != http.StatusUnprocessableEntity || err.Message != "author is too long" ||
		len(err.Fields) != 1 || err.Fields[0] != want {
		t.Errorf("got %+v", err)
	}
	if !errors.Is(err, apperr.Invalid("")) {
		t.Error("an InvalidField must match any Invalid by code")
	}
	if plain := apperr.Invalid("bad"); plain.Fields != nil {
		t.Errorf("a plain Invalid names no field: %+v", plain)
	}
}

func TestWithFieldsDoesNotShare(t *testing.T) {
	t.Parallel()
	base := apperr.InvalidField("a", "", "a is bad")
	more := base.WithFields(apperr.FieldError{Field: "b", Message: "b is bad"})
	if len(base.Fields) != 1 || len(more.Fields) != 2 || more.Fields[1].Field != "b" {
		t.Errorf("base %+v, more %+v", base.Fields, more.Fields)
	}
}

func TestCauseAndMatching(t *testing.T) {
	t.Parallel()
	root := errors.New("connection reset")
	err := apperr.Internal("storage failed").WithCause(root)

	if !errors.Is(err, root) {
		t.Error("errors.Is(err, cause) = false, want true")
	}
	if !errors.Is(err, apperr.Internal("")) {
		t.Error("errors.Is matches by code: want true for any internal error")
	}
	if errors.Is(err, apperr.NotFound("x")) {
		t.Error("errors.Is matched a different code")
	}
	if got := err.Error(); got != "internal: storage failed: connection reset" {
		t.Errorf("Error() = %q", got)
	}
	if got := apperr.Conflict("taken").Error(); got != "conflict: taken" {
		t.Errorf("Error() without cause = %q", got)
	}

	orig := apperr.Internal("storage failed")
	_ = orig.WithCause(root)
	if orig.Cause != nil {
		t.Error("WithCause mutated the receiver")
	}
}

func TestAs(t *testing.T) {
	t.Parallel()
	wrapped := fmt.Errorf("create order: %w", apperr.Conflict("taken"))
	ae, ok := apperr.As(wrapped)
	if !ok || ae.Code != apperr.CodeConflict {
		t.Errorf("As(wrapped) = %v, %v", ae, ok)
	}
	if ae, ok := apperr.As(errors.New("plain")); ok || ae != nil {
		t.Errorf("As(plain) = %v, %v, want nil,false", ae, ok)
	}
	if _, ok := apperr.As(nil); ok {
		t.Error("As(nil) = true")
	}
}

func TestRetryAfter(t *testing.T) {
	t.Parallel()
	if got := apperr.Busy().RetryAfter; got != 2*time.Second {
		t.Errorf("Busy().RetryAfter = %v, want 2s", got)
	}
	orig := apperr.TooMany("slow")
	waited := orig.WithRetryAfter(7 * time.Second)
	if waited.RetryAfter != 7*time.Second || waited.Code != apperr.CodeTooMany {
		t.Errorf("WithRetryAfter = %+v", waited)
	}
	if orig.RetryAfter != 0 {
		t.Error("WithRetryAfter mutated the receiver")
	}
}
