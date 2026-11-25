#!/usr/bin/env bash
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Purpose: keep the Go caches under their caps by last use: the host's build and module caches ($HOME/.devkit/cache/go-build, go-mod,
#          one pair for every repo), the repo's golangci-lint cache, and the Go temp dir small. Safe when none exists yet.
# Usage:   scripts/kit/cache-trim.sh [--dry-run] [--force] [--auto]
#   a run      the build and golangci caches go to cache-lru.py (over its cap: oldest mtime first, down to 0.8 x cap), the
#              mod cache to cache-mod-prune.py (over its cap: each version no go.sum of the family names, the go.sum of every
#              go.mod dir of the main checkout and of each worktree git lists). Neither deletes anything newer than the floor,
#              KIT_CACHE_KEEP_HOURS (Go marks an entry used by its mtime, at most an hour late; its own trim runs beside go
#              commands the same way), so a run waits for no build, and no mode wipes a cache: nothing here runs `go clean`
#              or `golangci-lint cache clean`. A cache left over its cap (all newer than the floor) is named in the line.
#              Then GOTMPDIR's top-level entries older than a day go.
#   --auto     skips (one line, no stamp, no record) when the stamp <main checkout>/.artifacts/stamps/cache-trim is under 24h
#              and no cache is over its cap (du -sk); over a cap it runs past a fresh stamp, at most once an hour (the
#              record's last `t`). The stamp sits beside the shared caches: a trim from any worktree counts (FB-545)
#   --force    the same run with the stamp ignored (`make cache-trim`); a run without --auto ignores it too
#   lock       one trim at a time per family (mkdir <stamp dir>/cache-trim.lock, held for the run, stale after 1h): the
#              loser prints one skip line, exit 0, no stamp; --force does not override
#   --dry-run  report what a run would delete, change nothing, write no stamp and no record
#   legacy     DK-176: the Go caches used to live in <main checkout>/.cache/go. Every run (a skip too) removes that one directory
#              when it is a real directory and none of GOCACHE, GOMODCACHE, GOTMPDIR points into it; nothing else of .cache/ is
#              touched, and with it gone this does nothing. Its own line, `cache-trim: removed the old <dir> ...`; --dry-run names it only.
# Record:  a run that is no skip and no dry-run appends one line to <main checkout>/.artifacts/cache-trim.jsonl: {"t": <UTC
#          ISO>, "mode": "auto"|"force", "cwd": <toplevel>, "kit": <_commit of its .copier-answers.devkit.yml or null>,
#          "keep_h": H, "build", "golangci", "mod": <each helper's JSON object, null when it could not run>}; lines older
#          than 30 days are dropped as it appends. Read: standards/testing-go.md#cache-cap.
# Env:     KIT_CACHE_CAP_GB=10 (build)  KIT_MODCACHE_CAP_GB=10  KIT_GOLANGCI_CAP_GB=1  KIT_CACHE_KEEP_HOURS=3 (the floor)
#          (10: one cache for the host, as the uv cache's cap)
#          GOCACHE GOMODCACHE GOTMPDIR GOLANGCI_LINT_CACHE (default: $HOME/.devkit/cache/go-build, $HOME/.devkit/cache/go-mod,
#          <main checkout>/.cache/golangci, and GOTMPDIR <base>/devkit-go/<main checkout path, `_` doubled then `/` made `_-`>, the Makefile's path)
#          DEVKIT_TMP_BASE (<base>; default $HOME/Developer/.tmp when $HOME/Developer is a directory, else ${TMPDIR:-/tmp})
#          KIT_STAMP_DIR (default <main checkout>/.artifacts/stamps)
# Mod cache: the host's go-mod is shared by every repo, but only this checkout family's go.sums are known: a version only
#          another repo needs, older than the floor, goes when the cache is over its cap, and that repo fetches it again.
# Safety:  GOCACHE, GOMODCACHE and GOLANGCI_LINT_CACHE must lie strictly inside <main checkout>/.cache/ (main from `git rev-parse
#          --git-common-dir`) or, for GOCACHE and GOMODCACHE, strictly inside $HOME/.devkit/cache/; GOTMPDIR strictly inside <main checkout>/.cache/ (the old layout, still accepted) or strictly
#          inside <base>/devkit-go/. Paths are canonicalised first, so a symlink or `..` escape is refused. Anything else: one line
#          is printed and nothing is touched (exit 1). The helpers get only these checked roots.
# Output:  one summary line. Exit 0 (64 on bad usage or a cap that is not a number, 1 on a refused path).
set -uo pipefail

dry=0; force=0; auto=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;;
    --force) force=1 ;;
    --auto) auto=1 ;;
    *) echo "usage: cache-trim.sh [--dry-run] [--force] [--auto]" >&2; exit 64 ;;
  esac
done

build_cap="${KIT_CACHE_CAP_GB:-10}"
mod_cap="${KIT_MODCACHE_CAP_GB:-10}"
lint_cap="${KIT_GOLANGCI_CAP_GB:-1}"
keep_h="${KIT_CACHE_KEEP_HOURS:-3}"
for v in "KIT_CACHE_CAP_GB=$build_cap" "KIT_MODCACHE_CAP_GB=$mod_cap" "KIT_GOLANGCI_CAP_GB=$lint_cap" "KIT_CACHE_KEEP_HOURS=$keep_h"; do
  case "${v#*=}" in
    ""|.|*[!0-9.]*|*.*.*) echo "cache-trim: ${v%%=*} must be a number, not '${v#*=}'" >&2; exit 64 ;;
  esac
done

common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
if [ -z "$common" ]; then echo "cache-trim: refusing to run outside a git checkout (cannot locate <main>/.cache/)" >&2; exit 1; fi
main="$(dirname "$common")"
top="$(git rev-parse --show-toplevel 2>/dev/null || pwd -P)"
# FB-545: the stamp and lock sit beside the shared caches they guard, so every worktree of the family sees them
stamp_dir="${KIT_STAMP_DIR:-$main/.artifacts/stamps}"
stamp="$stamp_dir/cache-trim"
lock="$stamp_dir/cache-trim.lock"
record="$main/.artifacts/cache-trim.jsonl"
: "${GOCACHE:=${HOME:-}/.devkit/cache/go-build}"
: "${GOMODCACHE:=${HOME:-}/.devkit/cache/go-mod}"
# DK-061: GOTMPDIR lives outside the work tree and outside /var/folders (Spotlight indexes it): <base>/devkit-go/<leaf>,
# the same path the Makefile makes (<base>: DEVKIT_TMP_BASE, else $HOME/Developer/.tmp when $HOME/Developer is a directory, else
# ${TMPDIR:-/tmp}; the leaf is the main checkout path with each `_` doubled and then each `/` made `_-`: prefix-free, so injective, no hash).
if [ -n "${DEVKIT_TMP_BASE:-}" ]; then tmp_base="${DEVKIT_TMP_BASE%/}"
elif [ -n "${HOME:-}" ] && [ -d "$HOME/Developer" ]; then tmp_base="${HOME%/}/Developer/.tmp"
else tmp_base="${TMPDIR:-/tmp}"; tmp_base="${tmp_base%/}"; fi
go_key="$(printf '%s' "$main" | sed -e 's/_/__/g' -e 's#/#_-#g')"
: "${GOTMPDIR:=$tmp_base/devkit-go/$go_key}"
: "${GOLANGCI_LINT_CACHE:=$main/.cache/golangci}"
export GOCACHE GOMODCACHE GOTMPDIR GOLANGCI_LINT_CACHE

# canon <path>: physical absolute path, also for a path that does not exist yet (deepest existing ancestor resolved).
canon() {
  local p="$1" rest="" d
  while [ ! -d "$p" ] && [ "$p" != / ] && [ "$p" != . ]; do rest="/$(basename "$p")$rest"; p="$(dirname "$p")"; done
  d="$(cd "$p" 2>/dev/null && pwd -P)" || return 1
  printf '%s%s' "$d" "$rest"
}
allowed="$(canon "$main")/.cache"
allowed_tmp="$(canon "$tmp_base")/devkit-go"
allowed_host=""
if [ -n "${HOME:-}" ] && h="$(canon "$HOME/.devkit/cache")"; then allowed_host="$h"; fi
for var in GOCACHE GOMODCACHE GOTMPDIR GOLANGCI_LINT_CACHE; do
  c="$(canon "${!var}")" || c=""
  case "$c" in
    ""|*/..|*/../*) c="" ;;
    "$allowed"/*) continue ;;
    "$allowed_tmp"/*) [ "$var" = GOTMPDIR ] && continue ;;
    "$allowed_host"/*) case "$var" in GOCACHE|GOMODCACHE) [ -n "$allowed_host" ] && continue ;; esac ;;
  esac
  case "$var" in
    GOTMPDIR) where="$allowed/ or $allowed_tmp/" ;;
    GOCACHE|GOMODCACHE) where="$allowed/ or ${allowed_host:-\$HOME/.devkit/cache}/" ;;
    *) where="$allowed/" ;;
  esac
  echo "cache-trim: refusing $var=${!var}: not inside $where (nothing touched)" >&2
  exit 1
done

# DK-176 legacy: the old repo-local Go caches, <main>/.cache/go. Only that one real directory (a symlink is left, with a note), and
# only when no cache variable still points into it (an owner's override of the old layout stays whole).
legacy="$main/.cache/go"
if [ -d "$legacy" ] && [ ! -L "$legacy" ]; then
  legacy_c="$(canon "$legacy")" || legacy_c=""
  in_use=0
  for var in GOCACHE GOMODCACHE GOTMPDIR; do
    c="$(canon "${!var}")" || c=""
    case "$c" in "$legacy_c"|"$legacy_c"/*) in_use=1 ;; esac
  done
  if [ -n "$legacy_c" ] && [ "$legacy_c" = "$allowed/go" ] && [ "$in_use" -eq 0 ]; then
    if [ "$dry" -eq 1 ]; then
      echo "cache-trim (dry-run): would remove the old $legacy (the Go caches live in ${allowed_host:-\$HOME/.devkit/cache} now)"
    else
      chmod -R u+w "$legacy" 2>/dev/null   # the module cache is read-only unless -modcacherw made it
      rm -rf "$legacy"
      echo "cache-trim: removed the old $legacy (the Go caches live in ${allowed_host:-\$HOME/.devkit/cache} now)"
    fi
  fi
fi

kb() { if [ -d "$1" ]; then du -sk "$1" 2>/dev/null | awk '{print $1}'; else echo 0; fi; }
cap_kb() { awk -v gb="$1" 'BEGIN { printf "%d", gb * 1048576 }'; }
build_kb="$(cap_kb "$build_cap")"; mod_kb="$(cap_kb "$mod_cap")"; lint_kb="$(cap_kb "$lint_cap")"
pre=""; [ "$dry" -eq 1 ] && pre=" (dry-run)"
here="$(cd "$(dirname "$0")" && pwd)"
have_py=0; command -v python3 >/dev/null 2>&1 && have_py=1

# The record's reader and writer: `last <file>` prints the epoch of the last line's t; `finish ...` prints the summary line
# and, unless a dry-run, appends the record line, dropping lines older than 30 days. (No single quote inside: bash quotes it.)
rec_py='
import json, os, re, sys
from datetime import datetime, timezone

def epoch(t):
    try:
        return datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None

def t_of(line):
    try:
        o = json.loads(line)
    except ValueError:
        return None
    return epoch(o.get("t")) if isinstance(o, dict) else None

def lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []

def obj(s):
    try:
        o = json.loads(s) if s else None
    except ValueError:
        return None
    return o if isinstance(o, dict) else None

def mb(n):
    return "%.1fM" % (n / 1048576)

def kit_commit(answers):
    try:
        with open(answers, encoding="utf-8") as f:
            m = re.search(r"^_commit:\s*(\S+)", f.read(), re.M)
    except OSError:
        return None
    return m.group(1).strip(chr(34) + chr(39)) if m else None

def tilde(o):
    # DK-176: a host cache root sits under HOME; the record is written as ~/..., so a repo (or a render) never names the host user
    home = os.environ.get("HOME", "").rstrip("/")
    if o and home and str(o.get("root", "")).startswith(home + "/"):
        return dict(o, root="~" + o["root"][len(home):])
    return o

def finish(path, dry, mode, cwd, answers, keep_h, build, golangci, mod, notes):
    caches = {"build": obj(build), "golangci": obj(golangci), "mod": obj(mod)}
    kh = float(keep_h)
    kh = int(kh) if kh == int(kh) else kh
    verb = "would remove" if dry == "1" else "removed"
    parts, over, sizes = [], [], []
    for name, o in caches.items():
        if o is None:
            sizes.append(name + " ?")
            continue
        if o.get("deleted"):
            unit = "versions" if name == "mod" else "entries"
            parts.append("%s: %s %d %s (%s)" % (name, verb, o["deleted"], unit, mb(o["deleted_bytes"])))
        if o.get("over"):
            tail = " or in a go.sum" if name == "mod" else ""
            over.append("%s over cap, all newer than %sh%s" % (name, kh, tail))
        sizes.append("%s %s/%s" % (name, mb(o["after"]), mb(o["cap"])))
    parts += [n for n in notes.split("\n") if n]
    line = "cache-trim%s: %s | %s" % (" (dry-run)" if dry == "1" else "", ", ".join(parts) or "nothing to trim", " ".join(sizes))
    if over:
        line += " | " + ", ".join(over) + "; next: standards/testing-go.md#cache-cap"
    if dry != "1":
        now = datetime.now(timezone.utc)
        rec = {"t": now.isoformat(timespec="seconds"), "mode": mode, "cwd": cwd, "kit": kit_commit(answers), "keep_h": kh}
        rec.update({k: tilde(v) for k, v in caches.items()})
        cut = now.timestamp() - 30 * 86400
        kept = [l for l in lines(path) if (t_of(l) or 0) >= cut]
        kept.append(json.dumps(rec))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write("\n".join(kept) + "\n")
        os.replace(path + ".tmp", path)
    print(line)

if sys.argv[1] == "last":
    for l in reversed(lines(sys.argv[2])):
        e = t_of(l)
        if e is not None:
            print(int(e))
            break
else:
    finish(*sys.argv[2:12])
'

if [ "$auto" -eq 1 ] && [ "$force" -eq 0 ] && [ -f "$stamp" ] && [ -n "$(find "$stamp" -mtime -1 -print 2>/dev/null)" ]; then
  overs=""
  [ "$(kb "$GOCACHE")" -gt "$build_kb" ] 2>/dev/null && overs="$overs build"
  [ "$(kb "$GOLANGCI_LINT_CACHE")" -gt "$lint_kb" ] 2>/dev/null && overs="$overs golangci"
  [ "$(kb "$GOMODCACHE")" -gt "$mod_kb" ] 2>/dev/null && overs="$overs mod"
  if [ -z "$overs" ]; then
    echo "cache-trim: skipped (ran within the last 24h, no cache over its cap)"
    exit 0
  fi
  last_t=""; [ "$have_py" -eq 1 ] && last_t="$(python3 -c "$rec_py" last "$record" 2>/dev/null)"
  if [ -n "$last_t" ] && [ $(( $(date +%s) - last_t )) -lt 3600 ]; then
    echo "cache-trim: skipped (over cap:$overs; trimmed within the last hour)"
    exit 0
  fi
fi

# Trim lock (FB-545): two runs of one family must not trim together. An atomic mkdir in the stamp dir, held until this
# process exits; the loser prints one skip line and leaves everything (no stamp). A lock older than 1h is stale (its owner
# died) and is removed. A dry-run changes nothing, so it takes no lock.
if [ "$dry" -eq 0 ]; then
  mkdir -p "$stamp_dir" 2>/dev/null || true
  [ -n "$(find "$lock" -maxdepth 0 -mmin +60 -print 2>/dev/null)" ] && rmdir "$lock" 2>/dev/null
  if mkdir "$lock" 2>/dev/null; then
    trap 'rmdir "$lock" 2>/dev/null' EXIT
  elif [ -d "$lock" ]; then
    echo "cache-trim: skipped (another trim is running in this checkout family)"
    exit 0
  fi
fi

notes=""
note() { notes="${notes:+$notes
}$1"; }
dryflag=""; [ "$dry" -eq 1 ] && dryflag="--dry-run"

# helper <name> <script> <root> <cap_kb> [args...]: sets helper_out to the helper's JSON object, or to nothing with a note
helper_out=""
helper() {
  local name="$1" script="$here/$2" root="$3" capk="$4" rc
  shift 4
  helper_out=""
  if [ "$have_py" -eq 0 ]; then note "$name: python3 missing, not trimmed"; return; fi
  if [ ! -f "$script" ]; then note "$name: $(basename "$script") missing beside cache-trim.sh, not trimmed"; return; fi
  helper_out="$(python3 "$script" "$root" --cap-kb "$capk" --keep-hours "$keep_h" ${dryflag:+"$dryflag"} "$@" 2>/dev/null)"; rc=$?
  if [ "$rc" -ne 0 ]; then helper_out=""; note "$name: $(basename "$script") failed (exit $rc), not trimmed"; fi
}
helper build cache-lru.py "$GOCACHE" "$build_kb"; build_o="$helper_out"
helper golangci cache-lru.py "$GOLANGCI_LINT_CACHE" "$lint_kb"; lint_o="$helper_out"

# The go.sum of every go.mod dir of the family: the main checkout and each worktree git lists. A checkout that cannot be
# listed leaves the mod cache alone (a version only its go.sum names might go).
sums=(); listed=1
while IFS= read -r w; do
  [ -d "$w" ] || continue   # a worktree whose directory is gone builds nothing
  files="$(git -C "$w" ls-files -z --cached --others --exclude-standard -- go.mod '*/go.mod' 2>/dev/null | tr '\0' '\n')" || { listed=0; break; }
  while IFS= read -r f; do
    [ -n "$f" ] && [ -f "$w/$(dirname "$f")/go.sum" ] && sums+=("$w/$(dirname "$f")/go.sum")
  done <<<"$files"
done < <(git worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')
if [ "$listed" -eq 1 ]; then
  helper mod cache-mod-prune.py "$GOMODCACHE" "$mod_kb" --sums ${sums[@]+"${sums[@]}"}; mod_o="$helper_out"
else
  mod_o=""; note "mod: a checkout of the family could not be listed, not pruned"
fi

# GOTMPDIR: top-level entries (one go-build dir per command) older than one day
tmp_n=0
if [ -d "$GOTMPDIR" ]; then
  tmp_n="$(find "$GOTMPDIR" -mindepth 1 -maxdepth 1 -mtime +0 2>/dev/null | wc -l | tr -d ' ')"
  if [ "$dry" -eq 0 ] && [ "$tmp_n" -gt 0 ]; then
    find "$GOTMPDIR" -mindepth 1 -maxdepth 1 -mtime +0 -exec rm -rf {} + 2>/dev/null
  fi
fi
verb="removed"; [ "$dry" -eq 1 ] && verb="would remove"
[ "$tmp_n" -gt 0 ] && note "tmp: $verb $tmp_n entries >1d"

mode="force"; [ "$auto" -eq 1 ] && [ "$force" -eq 0 ] && mode="auto"
if [ "$dry" -eq 0 ]; then
  mkdir -p "$stamp_dir" "$main/.artifacts" && touch "$stamp"
  # .artifacts/ ignores itself, so a repo needs no .gitignore edit for it
  [ -f "$main/.artifacts/.gitignore" ] || printf '*\n' >"$main/.artifacts/.gitignore"
fi
if [ "$have_py" -eq 1 ]; then
  python3 -c "$rec_py" finish "$record" "$dry" "$mode" "$top" "$top/.copier-answers.devkit.yml" "$keep_h" \
    "$build_o" "$lint_o" "$mod_o" "$notes"
else
  echo "cache-trim${pre}: $(printf '%s' "$notes" | tr '\n' ' ')(no record: python3 missing)"
fi
exit 0
