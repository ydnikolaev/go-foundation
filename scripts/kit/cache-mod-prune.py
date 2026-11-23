#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""cache-mod-prune: cap a Go module cache (GOMODCACHE) by go.sum membership, never touching a recent module version.

    python3 cache-mod-prune.py <modcache> --cap-kb N --keep-hours H --sums <go.sum>... [--now <epoch>] [--dry-run]

Go keeps no use mark on module files, so the signal is the go.sums: a build refuses a package whose module version no
go.sum names, so a version that no named go.sum holds, as `<path> <ver>` or `<path> <ver>/go.mod`, is read by no build of
the checkouts those go.sums belong to (`--sums` with no file: no checkout needs any; a go.mod with no go.sum needs none).
Size: allocated bytes (st_blocks * 512) of every file and symlink under <modcache>, nothing followed.
A module version is its extracted directory `<path>@<ver>` (anywhere outside `cache/`) and its download files
`cache/download/<path>/@v/<ver>.{info,mod,zip,ziphash,lock,partial}`; paths and versions are `!`-escaped on disk (`!a` is
`A`). Its age is the newest mtime of any of those files and directories.
Prune: only when the size is over the cap. Every version no go.sum names and older than `now - H hours` goes: its
directory (made writable first: the module cache is read-only) and its download files. Never `cache/vcs`,
`cache/download/sumdb`, a `list` file or anything else. `--dry-run` deletes nothing and prints the numbers a real run would.
A missing <modcache> is an empty cache.
Output: one JSON object on stdout, integers: `root`, `cap` (bytes), `before`, `after` (bytes), `deleted` (versions),
`deleted_bytes`, `recent_bytes` (the part of `after` this run may not delete: versions a go.sum names or newer than the
floor, and everything that is no module version), `over` (`after > cap`).
Exit: 0; 1 when a go.sum cannot be read or <modcache> is a symlink or not a directory (nothing touched); 2 on bad usage.
Stdlib only, Python 3.9+.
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

DOWNLOAD_EXT = ("info", "mod", "zip", "ziphash", "lock", "partial")


def allocated(st: os.stat_result) -> int:
    return st.st_blocks * 512


def unescape(s: str) -> str:
    """Go's module path escaping, undone: `!x` is `X`."""
    return re.sub(r"!([a-z])", lambda m: m.group(1).upper(), s)


def read_sums(paths: list[str]) -> set[tuple[str, str]]:
    named = set()
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    ver = parts[1][: -len("/go.mod")] if parts[1].endswith("/go.mod") else parts[1]
                    named.add((parts[0], ver))
    return named


class Version:
    def __init__(self) -> None:
        self.dirs: list[str] = []
        self.files: list[str] = []
        self.bytes = 0
        self.mtime_ns = 0


def measure_tree(path: str, v: Version) -> None:
    """Add the allocated bytes and the newest mtime of a directory and everything under it to `v`."""
    for top, dirs, files in os.walk(path, followlinks=False):
        for name in [*dirs, *files, None]:
            p = top if name is None else os.path.join(top, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            v.mtime_ns = max(v.mtime_ns, st.st_mtime_ns)
            if name is not None and not stat.S_ISDIR(st.st_mode):
                v.bytes += allocated(st)


def scan(root: str) -> tuple[int, dict[tuple[str, str], Version]]:
    """(total bytes under root, module versions by (path, version))."""
    total, versions = 0, {}
    cache = os.path.join(root, "cache")
    download = os.path.join(cache, "download")
    for top, dirs, files in os.walk(root, followlinks=False):
        keep = []
        for d in sorted(dirs):
            p = os.path.join(top, d)
            if os.path.islink(p):
                try:
                    total += allocated(os.lstat(p))
                except OSError:
                    pass
                continue
            if top == root and d == "cache":
                keep.append(d)
                continue
            if "@" in d and not (p + os.sep).startswith(cache + os.sep):
                rel = os.path.relpath(p, root)
                mod, _, ver = rel.rpartition("@")
                v = versions.setdefault((unescape(mod.replace(os.sep, "/")), unescape(ver)), Version())
                v.dirs.append(p)
                measure_tree(p, v)  # its bytes join the total below, once per version
                continue
            if top == download and d == "sumdb":
                total += tree_bytes(p)
                continue
            keep.append(d)
        dirs[:] = keep
        in_atv = os.path.basename(top) == "@v" and (top + os.sep).startswith(download + os.sep)
        for name in files:
            p = os.path.join(top, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            ver, _, ext = name.rpartition(".")
            if in_atv and ver and ext in DOWNLOAD_EXT and stat.S_ISREG(st.st_mode):
                mod = os.path.relpath(os.path.dirname(top), download).replace(os.sep, "/")
                v = versions.setdefault((unescape(mod), unescape(ver)), Version())
                v.files.append(p)
                v.bytes += allocated(st)
                v.mtime_ns = max(v.mtime_ns, st.st_mtime_ns)
                continue
            total += allocated(st)
    total += sum(v.bytes for v in versions.values())
    return total, versions


def tree_bytes(path: str) -> int:
    total = 0
    for top, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += allocated(os.lstat(os.path.join(top, name)))
            except OSError:
                continue
    return total


def writable(path: str) -> None:
    """Give the owner write on a directory and every directory under it, so its entries can be unlinked."""
    for top, dirs, _files in os.walk(path, followlinks=False):
        for d in [top, *(os.path.join(top, x) for x in dirs)]:
            try:
                st = os.lstat(d)
                if stat.S_ISDIR(st.st_mode) and not st.st_mode & stat.S_IWUSR:
                    os.chmod(d, st.st_mode | stat.S_IWUSR)
            except OSError:
                continue


def delete(v: Version) -> None:
    for d in v.dirs:
        writable(d)
        shutil.rmtree(d, ignore_errors=True)
    for f in v.files:
        try:
            os.unlink(f)
        except OSError:
            continue


def prune(root: str, cap: int, named: set[tuple[str, str]], keep_s: float, now: float, dry: bool) -> dict:
    before, versions = scan(root)
    floor_ns = int((now - keep_s) * 1e9)
    gone = sorted((v.mtime_ns, key) for key, v in versions.items() if key not in named and v.mtime_ns < floor_ns)
    deleted, deleted_bytes = 0, 0
    if before > cap:
        for _mtime, key in gone:
            if not dry:
                delete(versions[key])
            deleted += 1
            deleted_bytes += versions[key].bytes
    after = max(before - deleted_bytes, 0)
    left = sum(versions[key].bytes for _m, key in gone) - deleted_bytes
    return {"root": root, "cap": cap, "before": before, "after": after, "deleted": deleted, "deleted_bytes": deleted_bytes,
            "recent_bytes": max(after - left, 0), "over": after > cap}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="cache-mod-prune.py", description=__doc__.splitlines()[0])
    ap.add_argument("root")
    ap.add_argument("--cap-kb", type=int, required=True)
    ap.add_argument("--keep-hours", type=float, required=True)
    ap.add_argument("--sums", nargs="*", required=True)  # none: no checkout needs a module (a go.mod with no go.sum has none)
    ap.add_argument("--now", type=float, default=None)
    ap.add_argument("--dry-run", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2
    if a.cap_kb < 0 or a.keep_hours < 0:
        print("cache-mod-prune: --cap-kb and --keep-hours must be >= 0", file=sys.stderr)
        return 2
    root = os.path.abspath(a.root)
    if os.path.islink(root) or (os.path.lexists(root) and not os.path.isdir(root)):
        print(f"cache-mod-prune: refusing {root}: a symlink or not a directory (nothing touched)", file=sys.stderr)
        return 1
    try:
        named = read_sums(a.sums)
    except OSError as e:
        print(f"cache-mod-prune: cannot read a go.sum ({e}): nothing touched", file=sys.stderr)
        return 1
    now = time.time() if a.now is None else a.now
    print(json.dumps(prune(root, a.cap_kb * 1024, named, a.keep_hours * 3600, now, a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
