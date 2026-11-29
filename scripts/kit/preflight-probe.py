#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""preflight-probe: the probes preflight's rows call (`preflight-probe <verb>` in a row's command; standards/make.md
## Preflight). Each reads, never writes, exits 0 when ready and 1 with the cause as its last line:
  make --min <x.y>                $KIT_MAKE (else make) --version is GNU make at least x.y
  conflict                        no line starts a merge conflict marker in a tracked or unignored file (kit-check's pattern:
                                  `git grep --untracked -I -n -E`; outside a git repo `git grep --no-index --exclude-standard`)
  disk --min-gb <n> --path <p>    at least n GiB free where p lives
  tools <name>...                 each name is on PATH
  docker                          the daemon answers `docker info --format {{.ServerVersion}}`; ready with a naming line, no call, when
                                  DOCKER_HOST carries check-units.py's FENCE_MARK (a fenced light unit has no docker by design, FB-1419)
Exit: 0 ready, 1 not, 2 usage. Stdlib only, python3 >= 3.9, POSIX."""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

MARKER = "^(<<<<<<<|>>>>>>>)( |$)"
SHOW = 10  # matches printed before the naming line


def last(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def make(minimum: str) -> int:
    words = shlex.split(os.environ.get("KIT_MAKE") or "make") + ["--version"]
    try:
        out = subprocess.run(words, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        print(f"{words[0]} not found")
        return 1
    m = re.search(r"GNU Make (\d+)\.(\d+)", out.stdout)
    if not m:
        print(f"{words[0]} is not GNU make: {last(out.stdout + out.stderr) or 'no version'}")
        return 1
    have, want = (int(m.group(1)), int(m.group(2))), tuple(int(x) for x in minimum.split(".")[:2])
    if have < want:
        print(f"{words[0]} is GNU make {have[0]}.{have[1]}, older than {minimum}")
        return 1
    return 0


def conflict() -> int:
    grep = ["git", "grep", "-I", "-n", "-E", MARKER]
    out = subprocess.run([*grep[:2], "--untracked", *grep[2:]], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if out.returncode == 128:  # not a work tree: the files under the cwd, .gitignore honoured
        out = subprocess.run([*grep[:2], "--no-index", "--exclude-standard", *grep[2:]], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL)
    if out.returncode == 1:
        return 0
    if out.returncode != 0:
        print(f"git grep failed: {last(out.stderr) or f'exit {out.returncode}'}")
        return 1
    hits = out.stdout.splitlines()
    files = sorted({h.split(":", 1)[0] for h in hits})
    for h in hits[:SHOW]:
        print(h)
    print(f"conflict markers in {len(files)} file(s): {', '.join(files)}")
    return 1


def disk(min_gb: float, path: str) -> int:
    try:
        free = shutil.disk_usage(path).free / 2**30
    except OSError as exc:
        print(f"cannot read free space at {path}: {exc.strerror}")
        return 1
    if free < min_gb:
        print(f"{free:.1f} GiB free at {path}, below {min_gb:g} GiB")
        return 1
    return 0


def tools(names: list) -> int:
    missing = [n for n in names if shutil.which(n) is None]
    if missing:
        print(f"not on PATH: {', '.join(missing)}")
        return 1
    return 0


def fence_mark() -> str:
    """check-units.py's FENCE_MARK, loaded by path from beside this script (its one home); empty when the file is absent."""
    path = Path(__file__).resolve().parent / "check-units.py"
    if not path.is_file():
        return ""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("kit_units_fence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FENCE_MARK


def docker() -> int:
    mark = fence_mark()
    if mark and mark in os.environ.get("DOCKER_HOST", ""):
        print(f"docker.daemon skipped: DOCKER_HOST is fenced ({mark}); a light check unit has no docker by design")
        return 0
    try:
        out = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        print("docker not found")
        return 1
    if out.returncode != 0 or not out.stdout.strip():
        print(f"the docker daemon does not answer: {last(out.stderr) or last(out.stdout) or f'exit {out.returncode}'}")
        return 1
    return 0


def main(args: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="preflight-probe.py")
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("make").add_argument("--min", required=True)
    sub.add_parser("conflict")
    d = sub.add_parser("disk")
    d.add_argument("--min-gb", type=float, required=True)
    d.add_argument("--path", default=".")
    sub.add_parser("tools").add_argument("names", nargs="+")
    sub.add_parser("docker")
    ns = ap.parse_args(args)
    if ns.verb == "make":
        return make(ns.min)
    if ns.verb == "conflict":
        return conflict()
    if ns.verb == "disk":
        return disk(ns.min_gb, ns.path)
    if ns.verb == "tools":
        return tools(ns.names)
    return docker()


if __name__ == "__main__":
    sys.exit(main())
