<!-- managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit -->
# Go idiom
- Errors: wrap with `%w`; log or return, never both; map typed errors at the boundary; no swallowed error. [kit-go-lint]
- `context.Context` is the first parameter; no goroutine without an owner that stops it. ~
- Adding to a package, cutting or naming one: `~/.devkit/current/standards/package-design.md`. ~
- Stdlib first; `log/slog` for logs. ~
- Tests: table-driven per package; no `//nolint`. [kit-go-lint,kit-go-grep]
- Tests hermetic (`~/.devkit/current/standards/testing.md`): `t.Setenv`, an injected clock; wait on a condition, never `time.Sleep`. [kit-go-grep]
- A test takes the shared world (`~/.devkit/current/standards/testing-go.md#worlds`): the binary built once in `TestMain`, git and files in memory; never a repo, binary or temp tree per test, and an existing site is never added to. [kit-test-grep]
- CLI e2e: run the built binary through `os/exec`, one testscript per behaviour, hermetic. ~
- Dependencies: add one with the kit's `kit-go-add PKG=<module>[@version]` goal, never a bare `go get`. ~
- Interactive prompts: `charm.land/huh`, gated on `term.IsTerminal`, with a headless path; none in a flags-only CLI. ~
