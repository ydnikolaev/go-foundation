#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""cache-lru: cap a Go-layout cache (GOCACHE, golangci-lint's cache) by last use, never touching a recent entry.

    python3 cache-lru.py <root> --cap-kb N --keep-hours H [--low 0.8] [--now <epoch>] [--dry-run]

Size: allocated bytes (st_blocks * 512) of every file and symlink under <root>, nothing followed: what the disk holds.
Entries: Go's rule (cmd/go/internal/cache/cache.go, trimSubdir): a name `<hex>-a` or `<hex>-d` directly inside a two-hex
subdirectory `00`..`ff` of <root>, a regular file or a directory (a cached executable, removed whole). Nothing else is
ever deleted: README, trim.txt, other names, a symlink, a file outside the two-hex subdirectories.
Trim: only when the size is over the cap. Entries go oldest mtime first (Go marks an entry used by its mtime, at most an
hour late), ties by path, until the size is at most `low x cap`; an entry with an mtime newer than `now - H hours` is
never deleted, so the size may stay over the cap. Each entry is stat-ed again just before it goes: one a go command
used meanwhile (a fresh mtime) stays, one already gone is skipped. `--dry-run` deletes nothing and prints the numbers a
real run would. A missing <root> is an empty cache.
Output: one JSON object on stdout, integers: `root` (the path), `cap` (bytes), `before`, `after` (bytes), `deleted`
(entries), `deleted_bytes`, `recent_bytes` (the part of `after` this run may not delete: entries newer than the floor and
files that are no entry), `over` (`after > cap`; then every entry left is newer than the floor).
Exit: 0; 1 when <root> is a symlink or not a directory (nothing touched); 2 on bad usage. Stdlib only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
import time

SUBDIR = re.compile(r"[0-9a-f]{2}")
ENTRY = re.compile(r"[0-9a-f]+-[ad]")


def allocated(st: os.stat_result) -> int:
    return st.st_blocks * 512


def tree_bytes(path: str) -> int:
    """Allocated bytes of every file and symlink under a directory (lstat, nothing followed); a vanished one is 0."""
    total = 0
    for top, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += allocated(os.lstat(os.path.join(top, name)))
            except OSError:
                continue
    return total


def scan(root: str) -> tuple[int, list[tuple[int, str, int, bool]]]:
    """(total bytes under root, entries as (mtime_ns, path, bytes, is_dir) oldest first)."""
    total, entries = 0, []
    try:
        tops = list(os.scandir(root))
    except OSError:
        return 0, []
    for top in tops:
        try:
            st = top.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            total += allocated(st)
            continue
        if not SUBDIR.fullmatch(top.name):
            total += tree_bytes(top.path)
            continue
        try:
            names = list(os.scandir(top.path))
        except OSError:
            continue
        for e in names:
            try:
                est = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(est.st_mode):
                size = tree_bytes(e.path)
            else:
                size = allocated(est)
            total += size
            if ENTRY.fullmatch(e.name) and (stat.S_ISREG(est.st_mode) or stat.S_ISDIR(est.st_mode)):
                entries.append((est.st_mtime_ns, e.path, size, stat.S_ISDIR(est.st_mode)))
    entries.sort()
    return total, entries


def remove(path: str, was_dir: bool, floor_ns: int) -> bool:
    """Delete one entry unless it changed kind, turned recent since the scan, or is gone. True when it went."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if st.st_mtime_ns >= floor_ns or stat.S_ISDIR(st.st_mode) != was_dir:
        return False
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        return False
    try:
        if was_dir:
            shutil.rmtree(path)
        else:
            os.unlink(path)
    except FileNotFoundError:
        return False
    except OSError:
        return not os.path.lexists(path)
    return True


def trim(root: str, cap: int, low: float, keep_s: float, now: float, dry: bool) -> dict:
    before, entries = scan(root)
    floor_ns = int((now - keep_s) * 1e9)
    after, deleted, deleted_bytes = before, 0, 0
    if before > cap:
        target = int(low * cap)
        for mtime_ns, path, size, is_dir in entries:
            if after <= target or mtime_ns >= floor_ns:
                break
            if dry or remove(path, is_dir, floor_ns):
                after -= size
                deleted += 1
                deleted_bytes += size
    old_left = sum(size for mtime_ns, _p, size, _d in entries if mtime_ns < floor_ns) - deleted_bytes
    after = max(after, 0)
    return {"root": root, "cap": cap, "before": before, "after": after, "deleted": deleted, "deleted_bytes": deleted_bytes,
            "recent_bytes": max(after - max(old_left, 0), 0), "over": after > cap}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="cache-lru.py", description=__doc__.splitlines()[0])
    ap.add_argument("root")
    ap.add_argument("--cap-kb", type=int, required=True)
    ap.add_argument("--keep-hours", type=float, required=True)
    ap.add_argument("--low", type=float, default=0.8)
    ap.add_argument("--now", type=float, default=None)
    ap.add_argument("--dry-run", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2
    if a.cap_kb < 0 or a.keep_hours < 0 or not 0 <= a.low <= 1:
        print("cache-lru: --cap-kb and --keep-hours must be >= 0 and --low within 0..1", file=sys.stderr)
        return 2
    root = os.path.abspath(a.root)
    if os.path.islink(root) or (os.path.lexists(root) and not os.path.isdir(root)):
        print(f"cache-lru: refusing {root}: a symlink or not a directory (nothing touched)", file=sys.stderr)
        return 1
    now = time.time() if a.now is None else a.now
    print(json.dumps(trim(root, a.cap_kb * 1024, a.low, a.keep_hours * 3600, now, a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
