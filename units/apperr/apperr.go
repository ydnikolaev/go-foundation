// Package apperr is a typed application error: a stable machine code, the HTTP status it maps to, a message that is
// safe to show a client, and the refused input fields. The cause (a driver error, a wrapped failure) travels with the
// error for logs and is never meant for the client.
//
// Use it when a handler or a module returns an error a client may see: give it a code, a status and a safe message
// here, keep the cause for the logs, and let the HTTP layer write the response.
//
// The package writes no response. The HTTP layer builds one from Code, Message and Fields, never from Cause; a common
// shape is {"error":{"code","message","fields":[{"field","reason","message"}]}}, with "fields" left out when empty.
package apperr

import (
	"errors"
	"fmt"
	"net/http"
	"time"
)

// Code is the stable, machine-readable error code the client switches on.
type Code string

// The generic codes. They are part of the API contract: renaming one is a breaking change. A module defines its
// own codes ("not_ready", ...) as further Code values.
const (
	CodeNotFound     Code = "not_found"
	CodeInvalid      Code = "invalid"
	CodeConflict     Code = "conflict"
	CodeUnauthorized Code = "unauthorized"
	CodeForbidden    Code = "forbidden"
	CodeTooLarge     Code = "too_large"
	CodeTooMany      Code = "too_many_requests"
	CodeBusy         Code = "busy"
	CodeInternal     Code = "internal"
)

// BusyRetryAfter is the wait Busy asks of the client: long enough for a saturated pool to drain a little, short
// enough that a client that retries does not give up.
const BusyRetryAfter = 2 * time.Second

// FieldError names one refused input field: its path, a stable machine reason the client maps to its own wording,
// and the client-facing English message.
type FieldError struct {
	Field   string `json:"field"`
	Reason  string `json:"reason,omitempty"`
	Message string `json:"message"`
}

// Fields is the list of refused input fields; it renders as the JSON array "fields".
type Fields []FieldError

// Error is an application error. Message is client-facing; Cause is for logs only. A positive RetryAfter is for the
// HTTP layer to send as the Retry-After header (429 and 503 answers, and a poll that is not ready yet).
type Error struct {
	Code       Code
	Status     int
	Message    string
	Fields     Fields
	Cause      error
	RetryAfter time.Duration
}

// Error renders the code, message and (when present) the cause, for logs.
func (e *Error) Error() string {
	if e.Cause != nil {
		return fmt.Sprintf("%s: %s: %v", e.Code, e.Message, e.Cause)
	}
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

// Unwrap exposes the cause to errors.Is / errors.As.
func (e *Error) Unwrap() error { return e.Cause }

// Is matches another *Error by code, so errors.Is(err, apperr.NotFound("")) means "any not-found".
func (e *Error) Is(target error) bool {
	t, ok := target.(*Error)
	return ok && e.Code == t.Code
}

// WithCause returns a copy of e that carries cause for logs.
func (e *Error) WithCause(cause error) *Error {
	c := *e
	c.Cause = cause
	return &c
}

// WithRetryAfter returns a copy of e that tells the client to wait d before trying again.
func (e *Error) WithRetryAfter(d time.Duration) *Error {
	c := *e
	c.RetryAfter = d
	return &c
}

// WithFields returns a copy of e that also names fs as refused fields. The receiver's list is not shared.
func (e *Error) WithFields(fs ...FieldError) *Error {
	c := *e
	c.Fields = append(append(Fields(nil), e.Fields...), fs...)
	return &c
}

// New is an error with a module's own code and status.
func New(code Code, status int, msg string) *Error {
	return &Error{Code: code, Status: status, Message: msg}
}

// NotFound is a 404 for the named entity ("order" -> "order not found").
func NotFound(entity string) *Error {
	return &Error{Code: CodeNotFound, Status: http.StatusNotFound, Message: entity + " not found"}
}

// Invalid is a 422: the request was understood but its content is not acceptable.
func Invalid(msg string) *Error {
	return &Error{Code: CodeInvalid, Status: http.StatusUnprocessableEntity, Message: msg}
}

// InvalidField is an Invalid that names one refused field and a stable reason ("too_long", "no_text"), so a form
// can put its own message under that field. msg is both the error's and the field's client-facing text.
func InvalidField(field, reason, msg string) *Error {
	return Invalid(msg).WithFields(FieldError{Field: field, Reason: reason, Message: msg})
}

// Conflict is a 409: the request clashes with current state.
func Conflict(msg string) *Error {
	return &Error{Code: CodeConflict, Status: http.StatusConflict, Message: msg}
}

// Unauthorized is a 401: the caller is not authenticated.
func Unauthorized(msg string) *Error {
	return &Error{Code: CodeUnauthorized, Status: http.StatusUnauthorized, Message: msg}
}

// Forbidden is a 403: authenticated, but not allowed.
func Forbidden(msg string) *Error {
	return &Error{Code: CodeForbidden, Status: http.StatusForbidden, Message: msg}
}

// TooLarge is a 413: the request body exceeds the limit.
func TooLarge(msg string) *Error {
	return &Error{Code: CodeTooLarge, Status: http.StatusRequestEntityTooLarge, Message: msg}
}

// TooMany is a 429: the caller is rate limited.
func TooMany(msg string) *Error {
	return &Error{Code: CodeTooMany, Status: http.StatusTooManyRequests, Message: msg}
}

// Busy is a 503: the service is saturated (the database pool is exhausted, a statement hit its timeout). It carries
// BusyRetryAfter. The client retries; nothing is wrong with the request.
func Busy() *Error {
	return &Error{
		Code: CodeBusy, Status: http.StatusServiceUnavailable, Message: "the service is busy, try again shortly",
		RetryAfter: BusyRetryAfter,
	}
}

// Internal is a 500. msg is shown to the client, so keep it generic; attach the real failure with WithCause.
func Internal(msg string) *Error {
	return &Error{Code: CodeInternal, Status: http.StatusInternalServerError, Message: msg}
}

// As returns the *Error in err's chain, if any.
func As(err error) (*Error, bool) {
	var ae *Error
	if errors.As(err, &ae) {
		return ae, true
	}
	return nil, false
}
