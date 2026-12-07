package apperr_test

import (
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strconv"

	"github.com/ydnikolaev/go-foundation/units/apperr"
)

// writeError is the one place a service turns an error into a response. It never writes Cause.
func writeError(w http.ResponseWriter, err error) {
	ae, ok := apperr.As(err)
	if !ok {
		ae = apperr.Internal("something went wrong").WithCause(err)
	}
	if ae.RetryAfter > 0 {
		w.Header().Set("Retry-After", strconv.Itoa(int(ae.RetryAfter.Seconds())))
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(ae.Status)
	body := struct {
		Code    apperr.Code   `json:"code"`
		Message string        `json:"message"`
		Fields  apperr.Fields `json:"fields,omitempty"`
	}{ae.Code, ae.Message, ae.Fields}
	if err := json.NewEncoder(w).Encode(map[string]any{"error": body}); err != nil {
		slog.Error("write the error response", "err", err)
	}
}

func Example() {
	invalid := apperr.InvalidField("title", "too_long", "title is too long")
	for _, err := range []error{
		fmt.Errorf("create note: %w", invalid),
		errors.New("dial tcp: connection refused"),
	} {
		rec := httptest.NewRecorder()
		writeError(rec, err)
		fmt.Print(rec.Code, " ", rec.Body.String())
	}
	// Output:
	// 422 {"error":{"code":"invalid","message":"title is too long","fields":[{"field":"title","reason":"too_long","message":"title is too long"}]}}
	// 500 {"error":{"code":"internal","message":"something went wrong"}}
}
