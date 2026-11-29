#!/usr/bin/env bash
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Purpose: the go pack's grep gates (FB-725, R-214): no `//nolint` and no `time.Sleep(` in a _test.go file.
#          A suppression in a test hides a finding instead of fixing it; a sleep is a race waiting for a slow host.
#          Code keeps the explained `//nolint:<linter> // <why>`: .golangci.yml (nolintlint) polices it, not this gate.
#          A third pattern, `count` (R-271): a line with `go test` and `-count` in the project's own test lines (the root Makefile, mk/*.mk but
#          mk/kit-*, scripts/ but scripts/kit/, config/check-map, .devkit/config.env) turns the test cache off; use `make kit-go-test-flaky COUNT=<n>`.
# Usage:   scripts/kit/go-test-grep.sh     (whole tree: tracked and untracked-not-ignored *.go, hits only in *_test.go; vendor/, testdata/ and .artifacts/ skipped)
# Output:  one `file:line:text` line per hit on stderr, one summary line. Exit 0 clean, 1 a hit. A red run with a `count` hit ends with a `next:` pointer.
# The one hatch is the adoption ceiling (FB-932, R-259), which only goes down: with config/go-grep.ceiling (project-owned, written once by
#          `make kit-go-baseline`) the hits are counted per package and pattern (`nolint`, `sleep`, `count`) and judged by scripts/kit/ratchet.py
#          (standards/ratchet.md): a key over its ceiling is red, a ceiling above its count is asked to be lowered, and the file is compared with
#          its text at the base on every run. KIT_GO_CEILING=write writes that file (refuses one that exists), KIT_GO_CEILING=new is `record --new-only`.
#          Without the file every hit is red, and a red run ends with a pointer to standards/adopt.md#go-baseline.
#          Fix the finding, or poll with a deadline (a channel, a ticker, `eventually`) not a sleep.
set -uo pipefail
set -f

top="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$top" || exit 2
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CEILING="config/go-grep.ceiling"
write=0
case "${KIT_GO_CEILING:-}" in write) write=1 ;; new) write=2 ;; esac
mode=plain
{ [ -f "$CEILING" ] || [ "$write" -ne 0 ]; } && mode=ceiling

hits=0
files=0
rows=""
tab="$(printf '\t')"
# hit PATH CHECK LINE MESSAGE: a plain run prints the hit; a ceiling run keeps it as a row for ratchet.py (`<path>\t<check>\t<text>`, one hit).
hit() {
  if [ "$mode" = ceiling ]; then
    rows+="$1$tab$2$tab$1:$3"$'\n'
  else
    printf 'go-test-grep: %s:%s  [%s]%s\n' "$1" "$3" "$4" "${5:+ $5}" >&2
  fi
  hits=$((hits + 1))
}
while IFS= read -r -d '' f; do
  [ -f "$f" ] || continue  # tracked but deleted from the work tree
  case "/$f" in */vendor/*|*/testdata/*) continue ;; esac
  files=$((files + 1))
  case "$f" in
    *_test.go)
      out="$(grep -nE '//[[:space:]]*nolint' -- "$f" 2>/dev/null || true)"
      if [ -n "$out" ]; then
        while IFS= read -r line; do
          hit "$f" nolint "$line" "//nolint in a test: fix the finding, do not suppress it"
        done <<<"$out"
      fi
      out="$(grep -nE 'time\.Sleep\(' -- "$f" 2>/dev/null || true)"
      if [ -n "$out" ]; then
        while IFS= read -r line; do
          hit "$f" sleep "$line" "time.Sleep in a test: wait on a signal or poll with a deadline" "(#injected-time, standards/testing.md)"
        done <<<"$out"
      fi ;;
  esac
done < <(git ls-files -co --exclude-standard -z -- '*.go' ':(exclude).artifacts')  # .artifacts/ is scratch no commit holds (FB-1285)

# The `count` pattern: a `go test` line with `-count` in the project's own test lines (not the managed kit files). Not in the Go file figure.
counthits=0
while IFS= read -r -d '' f; do
  [ -f "$f" ] || continue  # tracked but deleted from the work tree
  case "$f" in
    Makefile|config/check-map|.devkit/config.env) ;;
    mk/kit-*) continue ;;
    mk/*.mk) case "${f#mk/}" in */*) continue ;; esac ;;
    scripts/kit/*) continue ;;
    scripts/*) ;;
    *) continue ;;
  esac
  out="$(grep -nIE 'go test.*-count([=[:space:]]|$)|-count([=[:space:]]|$).*go test' -- "$f" 2>/dev/null || true)"
  if [ -n "$out" ]; then
    while IFS= read -r line; do
      hit "$f" count "$line" "-count in a go test line disables the test cache: use make kit-go-test-flaky COUNT=<n>" "(#content-cache, standards/testing.md)"
      counthits=$((counthits + 1))
    done <<<"$out"
  fi
done < <(git ls-files -co --exclude-standard -z -- . ':(exclude).artifacts')

if [ "$mode" = ceiling ]; then
  judge=(python3 "$here/ratchet.py")
  if [ "$write" -eq 1 ]; then
    printf '%s' "$rows" | KIT_CEILING_TOOL="go-test-grep.sh" "${judge[@]}" record --tag kit-go-grep --file "$CEILING"
  elif [ "$write" -eq 2 ]; then
    printf '%s' "$rows" | KIT_CEILING_TOOL="go-test-grep.sh" "${judge[@]}" record --new-only --tag kit-go-grep --file "$CEILING"
  else
    printf '%s' "$rows" | "${judge[@]}" check --tag kit-go-grep --file "$CEILING"
  fi
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$counthits" -gt 0 ]; then echo "next: standards/testing-go.md#adopt-in-a-devkit-repo" >&2; fi
  exit "$rc"
fi

if [ "$hits" -gt 0 ]; then
  echo "go-test-grep: $hits hit(s) in $files Go file(s): red" >&2
  echo "kit-go-grep: adopting with old findings? standards/adopt.md#go-baseline" >&2
  if [ "$counthits" -gt 0 ]; then echo "next: standards/testing-go.md#adopt-in-a-devkit-repo" >&2; fi
  exit 1
fi
echo "go-test-grep: $files Go file(s) clean"
exit 0
