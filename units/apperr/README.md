# apperr

A typed application error: a stable machine code, the HTTP status it maps to, a message that is safe to show a client,
the refused input fields, and a cause kept for the logs. Standard library only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/apperr@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. Return an `*apperr.Error` where a failure may reach a client: `apperr.NotFound("note")`, `apperr.Conflict(msg)`,
   `apperr.InvalidField(field, reason, msg)`, or `apperr.New(code, status, msg)` for a code of your own. Attach the
   real failure with `WithCause`.
2. Wrap it on the way up with `%w`; the type survives the chain.
3. Write one function at the HTTP boundary: `apperr.As(err)`; when it finds none, answer `apperr.Internal` with a
   generic message and the error as its cause. Send `Status`, then `Code`, `Message` and `Fields` in your own body, and
   `RetryAfter`, when positive, as the `Retry-After` header. The unit writes no response; `Example` below holds such a
   function.
4. Log the error there: `Error()` includes the code, the message and the cause.

## Configure

Nothing to configure: no options, no environment, no globals. `BusyRetryAfter` (2 seconds) is the wait `Busy` asks;
call `WithRetryAfter` for another one.

## API

<!-- api: devkit foundation api; do not edit -->
```go
CONSTANTS
const BusyRetryAfter = 2 * time.Second
TYPES
type Code string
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
type Error struct {
	Code       Code
	Status     int
	Message    string
	Fields     Fields
	Cause      error
	RetryAfter time.Duration
}
func As(err error) (*Error, bool)
func Busy() *Error
func Conflict(msg string) *Error
func Forbidden(msg string) *Error
func Internal(msg string) *Error
func Invalid(msg string) *Error
func InvalidField(field, reason, msg string) *Error
func New(code Code, status int, msg string) *Error
func NotFound(entity string) *Error
func TooLarge(msg string) *Error
func TooMany(msg string) *Error
func Unauthorized(msg string) *Error
func (e *Error) Error() string
func (e *Error) Is(target error) bool
func (e *Error) Unwrap() error
func (e *Error) WithCause(cause error) *Error
func (e *Error) WithFields(fs ...FieldError) *Error
func (e *Error) WithRetryAfter(d time.Duration) *Error
type FieldError struct {
	Field   string `json:"field"`
	Reason  string `json:"reason,omitempty"`
	Message string `json:"message"`
}
type Fields []FieldError
```

## Example

A boundary function and a refused field sent through it (`Example` in `example_test.go` runs the same function):

```go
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

writeError(w, fmt.Errorf("create note: %w", apperr.InvalidField("title", "too_long", "title is too long")))
// 422 {"error":{"code":"invalid","message":"title is too long","fields":[{"field":"title","reason":"too_long","message":"title is too long"}]}}
```

## Extension points

- `Code` is a string type and `New` takes any code and status: a module declares its own codes next to the generic ones.
- `WithCause`, `WithFields` and `WithRetryAfter` return copies, so a package-level error value can be specialised per
  request.
- `errors.Is` matches two `*Error` values by code alone: `errors.Is(err, apperr.NotFound(""))` means any not-found.

## Do not

- Do not marshal an `*Error` itself into a response: the struct has no JSON tags, so `Cause` would go along with it.
  Build the body from `Code`, `Message` and `Fields`.
- Do not put a driver error, a query or a path in `Message` or in a field's message: the client reads them. That goes in
  `WithCause`.
- Do not rename a code once a client switches on it.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: apperr@<sha>` and a removal row.
