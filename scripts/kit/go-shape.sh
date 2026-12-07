#!/usr/bin/env bash
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Purpose: the go pack's code-shape gate (FB-878, FB-879): an entry package (`package main`, or a dir under cmd/) holds the wiring, not
#          the features, and no package outgrows its budget. standards/code-shape.md, rules #composition-root and #size-budget.
# Usage:   scripts/kit/go-shape.sh     (whole tree: tracked and untracked-not-ignored *.go; vendor/, testdata/, docs/features/archive/ and _test.go skipped)
# Archive: docs/features/archive/ is never measured and a ceiling line naming a package under it is ignored (FB-1385): an R-307 sparse lane
#          tree has no archive on disk, so measuring it made a ceiling for an archive package green in the full tree and red in the lane.
# Count:   code lines per package (a directory). A line counts when any character on it sits outside a comment: blank lines, `//` lines and
#          lines wholly inside a /* */ block do not; code with a trailing comment does. `//` or `/*` inside "..." or a `raw string` is text.
# Generated: a file with `// Code generated ... DO NOT EDIT.` before its package clause nobody may shrink (FB-1481): the awk still prints its rows and
#          ratchet.py (drop_generated) takes them out, so the baseline and the rank never hold it and its lines leave its package's count.
# Bounds:  KIT_GO_ENTRY_LINES (entry package, default 300), KIT_GO_PKG_LINES (any package, default 2000), KIT_GO_FILE_LINES (one file, default 800;
#          a bound that does not opt the repo in: its `file-lines` measure is advisory until recorded); the environment first, then
#          .devkit/config.env. config/go-shape.ceiling (project-owned) lists `<pkg> <max lines>`: a listed package may be at most that
#          (it replaces the default bound for it); a line above the package's size is a finding too (the judge names the number to go down to), so the number only falls.
# Judge:   the awk below only counts and prints one row per package (`<pkg>\t<entry-lines|pkg-lines>\t<n>\t`), one per file (`<file>\tfile-lines\t<n>\t`) and
#          one per package named like a grab-bag (`<pkg>\tpackage-names\t1\t`: util, utils, common, helpers, helper, misc, base, shared, lib; standards/package-design.md
#          section 4); scripts/kit/ratchet.py judges them
#          (standards/ratchet.md): the bounds, the ceiling file, the lowering prompt, and the base check of config/go-shape.ceiling on every run.
#          KIT_GO_CEILING=write records the file from today's counts (a line per package over its bound; refuses one that exists), KIT_GO_CEILING=new
#          is `record --new-only` (a measure the file lacks; make kit-go-baseline picks the one that fits).
# Opt-in:  the gate fails (exit 1) only when config/go-shape.ceiling exists (even empty) or a KIT_GO_* bound is set. Until then it prints the
#          findings and an `advisory` line and exits 0, so the first update of a repo with a large package leaves `make check` green.
# Output:  one `kit-go-shape: <pkg> <n> lines > <bound> (#composition-root|#size-budget, standards/code-shape.md)` line per finding (stderr when it fails, stdout
#          in advisory mode), then one summary line. Exit 0 clean or advisory, 1 a finding, 2 a bad bound. No Go toolchain needed.
set -uo pipefail
set -f

top="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$top" || exit 2

CEILING="config/go-shape.ceiling"
optin=0
[ -f "$CEILING" ] && optin=1

# bound NAME DEFAULT: the environment first, then .devkit/config.env (as leak-gate.sh reads its keys); a set value opts the repo in.
bound() {
  local val="${!1-}"
  if [ -z "$val" ] && [ -f .devkit/config.env ]; then
    val="$(sed -n "s/^$1=//p" .devkit/config.env | sed -n 1p | tr -d "\"'")"
  fi
  if [ -z "$val" ]; then
    printf '%s' "$2"
    return 0
  fi
  case "$val" in
    *[!0-9]*)
      echo "kit-go-shape: $1=$val is not a number of lines" >&2
      return 1 ;;
  esac
  printf '%s' "$val"
  return 3
}

entry_bound="$(bound KIT_GO_ENTRY_LINES 300)"; rc=$?
[ "$rc" -eq 1 ] && exit 2
[ "$rc" -eq 3 ] && optin=1
pkg_bound="$(bound KIT_GO_PKG_LINES 2000)"; rc=$?
[ "$rc" -eq 1 ] && exit 2
[ "$rc" -eq 3 ] && optin=1
file_bound="$(bound KIT_GO_FILE_LINES 800)"; rc=$?  # a set file bound does not opt in (LR-5 finding 10): `file-lines` is a new measure, advisory until recorded
[ "$rc" -eq 1 ] && exit 2

kept=""
while IFS= read -r -d '' f; do
  [ -f "$f" ] || continue  # tracked but deleted from the work tree
  case "/$f" in */vendor/*|*/testdata/*) continue ;; esac
  case "$f" in docs/features/archive/*) continue ;; esac  # FB-1385: the archive is off disk in a sparse lane tree
  case "$f" in *_test.go) continue ;; esac
  kept+="$f"$'\n'
done < <(git ls-files -co --exclude-standard -z -- '*.go')

rows="$(
  printf '%s' "$kept" |
  LC_ALL=C awk '
    # count(f): sets cnt (code lines) and ismain (first code line is `package main`).
    function count(f,   line, n, i, c, c2, d, has, code, seen) {
      cnt = 0; ismain = 0; seen = 0; inblock = 0; inraw = 0
      while ((getline line < f) > 0) {
        n = length(line); has = inraw ? 1 : 0; code = ""; i = 1
        while (i <= n) {
          c = substr(line, i, 1); c2 = substr(line, i, 2)
          if (inblock) { if (c2 == "*/") { inblock = 0; i += 2 } else i++; continue }
          if (inraw)   { if (c == "`") inraw = 0; i++; continue }
          if (c2 == "//") break
          if (c2 == "/*") { inblock = 1; i += 2; continue }
          if (c == " " || c == "\t" || c == "\r") { i++; continue }
          has = 1; code = code c
          if (c == "\"") {
            i++
            while (i <= n) {
              d = substr(line, i, 1)
              if (d == "\\") i += 2
              else if (d == "\"") { i++; break }
              else i++
            }
            continue
          }
          if (c == "`") { inraw = 1; i++; continue }
          if (c == "\047") {                     # a rune literal such as the quote in the single quotes
            i++
            if (substr(line, i, 1) == "\\") i += 2; else i++
            while (i <= n && substr(line, i, 1) != "\047") i++
            i++
            continue
          }
          i++
        }
        if (has) {
          cnt++
          if (!seen) { seen = 1; ismain = (code ~ /^package[ \t]*main([^A-Za-z0-9_]|$)/) }
        }
      }
      close(f)
    }
    function isentry(p) { return p == "cmd" || p ~ /^cmd\// || p ~ /\/cmd$/ || p ~ /\/cmd\// }
    {
      f = $0; d = f; sub(/\/[^\/]*$/, "", d); if (d == f) d = "."
      count(f)
      printf "%s\tfile-lines\t%d\t\n", f, cnt
      if (!(d in size)) { order[++np] = d; size[d] = 0; main[d] = 0 }
      size[d] += cnt
      if (ismain) main[d] = 1
    }
    END {
      n = split("util utils common helpers helper misc base shared lib", grab, " ")
      for (j = 1; j <= n; j++) bad[grab[j]] = 1
      for (j = 1; j <= np; j++) {
        p = order[j]
        printf "%s\t%s\t%d\t\n", p, (main[p] || isentry(p)) ? "entry-lines" : "pkg-lines", size[p]
        b = p; sub(/^.*\//, "", b)
        if (b in bad) printf "%s\tpackage-names\t1\t\n", p
      }
    }
  '
)"

common=(--tag kit-go-shape --file "$CEILING" --bound "entry-lines=$entry_bound" --bound "pkg-lines=$pkg_bound" --bound "file-lines=$file_bound")
case "${KIT_GO_CEILING:-}" in
  write) printf '%s' "$rows" | KIT_CEILING_TOOL="go-shape.sh" python3 "$here/ratchet.py" record "${common[@]}"; exit $? ;;
  new) printf '%s' "$rows" | KIT_CEILING_TOOL="go-shape.sh" python3 "$here/ratchet.py" record --new-only "${common[@]}"; exit $? ;;
esac
if [ -f "$CEILING" ]; then
  printf '%s' "$rows" | python3 "$here/ratchet.py" check "${common[@]}"
elif [ "$optin" -eq 1 ]; then
  printf '%s' "$rows" | python3 "$here/ratchet.py" check "${common[@]}" --allow-missing
else
  printf '%s' "$rows" | python3 "$here/ratchet.py" check "${common[@]}" --allow-missing --advisory="write it to enforce, standards/code-shape.md#adopt"
fi
exit $?
