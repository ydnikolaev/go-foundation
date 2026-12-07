#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""preflight: `python3 scripts/kit/preflight.py`, the cheap readiness rows that run before every heavy entry (standards/make.md
## Preflight). The managed GNUmakefile runs it once as `kit-preflight` (after kit-verbs) before any other target of a
`check`, a heavy goal or a `kit-*-test`; a red row ends the run in seconds with one line an agent can act on.

Sources, in order: `.devkit/preflight.d/core.ini`, the other `.devkit/preflight.d/*.ini` by name (managed, one per module),
then the project's `config/preflight.ini` and `config/preflight.d/*.ini` by name; `--rows <file>` (repeatable) replaces the
list. A row is an INI section `[<id>]` with checks.toml's names where they mean the same (`command`, `next`, `fix`,
`owner`) plus `kind` (infra | preflight), `goals` (fnmatch patterns over the goals, default `*`), `marker` (a path: absent,
the row does not run), `timeout` (default 2, at most 10), `timeout_next` (the `next` of a probe that gave no answer in time,
when the command's own hang has another cause than the thing probed), and for `fix = safe` only `repair` (required) and
`repair_timeout` (default 60, at most 300). A command is argv by shlex, never a shell, run in the root (the cwd); a first
word `preflight-probe` is the kit's probes script beside this file. `[skip]` in a project file: `<id> = <reason>`.
An unknown or missing key, a bad id, an id twice, a value out of range: exit 2 naming the file and the section.

Run: serially, the rows whose goals match (`--goals`, else KIT_GOALS) and whose marker exists. A probe exits 0 green, else
red with its last output line as the cause; a probe line `next: <cmd>` overrides the row's `next`. Past `timeout` its
process group is killed (red `timeout`, its `next` the row's `timeout_next` when set). The first red stops: no later row runs. A red `fix = safe` row takes the lock
`<git common dir>/kit/preflight-<id>.lock`, probes again (a run that waited on the lock finds it repaired), runs `repair`
once and probes once more. Lines: red `preflight: <id> <kind|timeout>: <cause> · next: <next>` (stderr), repaired
`preflight: <id> fixed: <cause> · repaired by: <repair>`, green `preflight: ok <n> rows in <s> s (skipped <k>: ...)`; over
5 s a `note:` line names the slowest row (never a refusal). `--json`: a line per row and a `summary` line. `--list`: the
matched rows and their state, none run. Each row run is a line of `<git common dir>/kit/preflight.jsonl`.
Exit: 0 green or fixed, 1 red, 2 malformed or usage. Stdlib only, python3 >= 3.9, POSIX."""
from __future__ import annotations

import argparse
import configparser
import fcntl
import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# One vocabulary with lib/devkit/checks/checks.py (a test pins them): two loaders because there are two runtimes.
FIXES = ("safe", "agent", "owner")
ID_RE = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)*$")
SHARED_KEYS = ("command", "next", "fix", "owner")
KINDS = ("infra", "preflight")
REQUIRED = ("command", "next", "fix", "owner", "kind")
OPTIONAL = ("goals", "marker", "timeout", "timeout_next", "repair", "repair_timeout")
TIMEOUT_S, TIMEOUT_MAX = 2.0, 10.0
REPAIR_S, REPAIR_MAX = 60.0, 300.0
NOTE_S = 5.0  # a note past it, never a refusal (LIGHT_BUDGET_S precedent)
SKIP = "skip"
PROBE_WORD = "preflight-probe"
HERE = Path(__file__).resolve().parent
NO_DEFAULT = "\x00none"  # configparser's DEFAULT section is a plain section here: `[DEFAULT]` is a bad id

clock = time.monotonic  # injected by a test (#injected-time, standards/testing.md)
now = time.time


class Malformed(Exception):
    """A source that cannot be read as rows: exit 2."""


class Parser(configparser.ConfigParser):
    """Keys keep their case: a `[skip]` key is a row id."""

    def optionxform(self, optionstr: str) -> str:
        return optionstr


@dataclass
class Row:
    id: str
    kind: str
    command: list
    next: str
    fix: str
    owner: str
    source: str
    goals: list = field(default_factory=lambda: ["*"])
    marker: str = ""
    timeout: float = TIMEOUT_S
    timeout_next: str = ""
    repair: list = field(default_factory=list)
    repair_timeout: float = REPAIR_S

    def wanted(self, goals: list) -> bool:
        return "*" in self.goals or any(fnmatch.fnmatchcase(g, p) for g in goals for p in self.goals)


def default_sources(root: Path) -> list:
    managed = root / ".devkit" / "preflight.d"
    core = managed / "core.ini"
    out = [core] if core.is_file() else []
    out += sorted(p for p in managed.glob("*.ini") if p.name != "core.ini" and p.is_file())
    seed = root / "config" / "preflight.ini"
    out += [seed] if seed.is_file() else []
    out += sorted(p for p in (root / "config" / "preflight.d").glob("*.ini") if p.is_file())
    return out


def label(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def managed(path: Path) -> bool:
    return ".devkit/preflight.d/" in path.resolve().as_posix()


def seconds(value: str, cap: float, where: str, key: str) -> float:
    try:
        v = float(value)
    except ValueError:
        raise Malformed(f"{where}: {key} = {value!r} is not a number") from None
    if not 0 < v <= cap:
        raise Malformed(f"{where}: {key} = {value} is out of range (0, {cap:g}]")
    return v


def argv(value: str, where: str, key: str) -> list:
    try:
        words = shlex.split(value)
    except ValueError as exc:
        raise Malformed(f"{where}: {key}: {exc}") from None
    if not words:
        raise Malformed(f"{where}: {key} is empty")
    return words


def row_of(section: configparser.SectionProxy, src: str) -> Row:
    where = f"{src} [{section.name}]"
    if not ID_RE.match(section.name):
        raise Malformed(f"{where}: bad id (want {ID_RE.pattern})")
    keys = set(section.keys())
    unknown = sorted(keys - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise Malformed(f"{where}: unknown key {', '.join(unknown)}")
    missing = [k for k in REQUIRED if not section.get(k, "").strip()]
    if missing:
        raise Malformed(f"{where}: missing key {', '.join(missing)}")
    kind, fix = section["kind"].strip(), section["fix"].strip()
    if kind not in KINDS:
        raise Malformed(f"{where}: kind = {kind} is not one of {', '.join(KINDS)}")
    if fix not in FIXES:
        raise Malformed(f"{where}: fix = {fix} is not one of {', '.join(FIXES)}")
    row = Row(id=section.name, kind=kind, command=argv(section["command"], where, "command"), next=section["next"].strip(),
              fix=fix, owner=section["owner"].strip(), source=src)
    if "goals" in keys:
        row.goals = section["goals"].split()
        if not row.goals:
            raise Malformed(f"{where}: goals is empty")
    row.marker = section.get("marker", "").strip()
    if "timeout" in keys:
        row.timeout = seconds(section["timeout"], TIMEOUT_MAX, where, "timeout")
    row.timeout_next = section.get("timeout_next", "").strip()
    if "timeout_next" in keys and not row.timeout_next:
        raise Malformed(f"{where}: timeout_next is empty")
    if fix == "safe":
        if not section.get("repair", "").strip():
            raise Malformed(f"{where}: fix = safe needs repair")
        row.repair = argv(section["repair"], where, "repair")
        if "repair_timeout" in keys:
            row.repair_timeout = seconds(section["repair_timeout"], REPAIR_MAX, where, "repair_timeout")
    else:
        extra = [k for k in ("repair", "repair_timeout") if k in keys]
        if extra:
            raise Malformed(f"{where}: {', '.join(extra)} only with fix = safe")
    return row


def load(paths: list, root: Path) -> tuple:
    """(rows in source order, {id: reason} skipped); Malformed on the first problem."""
    rows, seen, skips = [], {}, []
    for path in paths:
        src = label(path, root)
        if not path.is_file():
            raise Malformed(f"{src}: not found")
        cp = Parser(interpolation=None, strict=True, default_section=NO_DEFAULT, empty_lines_in_values=False)
        try:
            cp.read(path, encoding="utf-8")
        except configparser.Error as exc:
            raise Malformed(f"{src}: {' '.join(str(exc).split())}") from None
        for name in cp.sections():
            if name == SKIP:
                if managed(path):
                    raise Malformed(f"{src} [{SKIP}]: a skip belongs in a project file (config/preflight.ini)")
                skips += [(src, rid, reason.strip()) for rid, reason in cp[name].items()]
                continue
            row = row_of(cp[name], src)
            if row.id in seen:
                raise Malformed(f"{src} [{row.id}]: id already in {seen[row.id]}")
            seen[row.id] = src
            rows.append(row)
    skipped = {}
    for src, rid, reason in skips:
        if rid not in seen:
            raise Malformed(f"{src} [{SKIP}]: {rid} is no row")
        if not reason:
            raise Malformed(f"{src} [{SKIP}]: {rid} has no reason")
        skipped[rid] = reason
    return rows, skipped


def kit_dir(root: Path) -> Path | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    d = (root / out.stdout.strip()) / "kit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run(words: list, root: Path, limit: float) -> tuple:
    """(code or None on timeout, output text); a missing program is code 127 with its cause."""
    if words[0] == PROBE_WORD:
        words = [sys.executable, str(HERE / "preflight-probe.py"), *words[1:]]
    elif shutil.which(words[0], path=os.environ.get("PATH")) is None and not (root / words[0]).is_file():
        return 127, f"{words[0]} not found"  # before the exec: an unreadable PATH dir would say "Permission denied"
    try:
        p = subprocess.Popen(words, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True)
    except FileNotFoundError:
        return 127, f"{words[0]} not found"
    except OSError as exc:
        return 126, f"{words[0]}: {exc.strerror}"
    try:
        out, _ = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            out, _ = p.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            out = b""
        return None, out.decode(errors="replace")
    return p.returncode, out.decode(errors="replace")


def judge(code, out: str, row: Row, limit: float) -> tuple:
    """(verdict, cause, next) of one probe run."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    nexts = [ln[len("next:"):].strip() for ln in lines if ln.startswith("next:")]
    causes = [ln for ln in lines if not ln.startswith("next:")]
    nxt = nexts[-1] if nexts else row.next
    if code is None:
        return "timeout", f"no answer in {limit:g} s", row.timeout_next or nxt  # FB-1516: the probe's own binary may be what hung
    if code == 0:
        return "ok", "", nxt
    return "red", causes[-1] if causes else f"exit {code}", nxt


def lock(kit: Path | None, rid: str) -> int:
    base = kit if kit is not None else Path(tempfile.gettempdir())
    fd = os.open(str(base / f"preflight-{rid}.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def unlock(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def probe_row(row: Row, root: Path, kit: Path | None) -> dict:
    t0 = clock()
    verdict, cause, nxt = judge(*run(row.command, root, row.timeout), row, row.timeout)
    if verdict != "ok" and row.fix == "safe":
        fd = lock(kit, row.id)
        try:
            verdict, cause, nxt = judge(*run(row.command, root, row.timeout), row, row.timeout)
            if verdict != "ok":
                first = cause if verdict == "red" else f"timeout: {cause}"
                run(row.repair, root, row.repair_timeout)
                verdict, cause, nxt = judge(*run(row.command, root, row.timeout), row, row.timeout)
                if verdict == "ok":
                    verdict, cause = "fixed", first
        finally:
            unlock(fd)
    return {"id": row.id, "kind": row.kind, "verdict": verdict, "cause": cause, "next": nxt,
            "wall_s": round(clock() - t0, 3), "source": row.source}


def line_of(res: dict, row: Row) -> str:
    if res["verdict"] == "fixed":
        return f"preflight: {row.id} fixed: {res['cause']} · repaired by: {shlex.join(row.repair)}"
    word = "timeout" if res["verdict"] == "timeout" else row.kind
    return f"preflight: {row.id} {word}: {res['cause']} · next: {res['next']}"


def record(kit: Path | None, results: list, goals: list) -> None:
    if kit is None or not results:
        return
    ts = round(now(), 3)
    with open(kit / "preflight.jsonl", "a", encoding="utf-8") as f:
        for res in results:
            f.write(json.dumps({"ts": ts, "goals": " ".join(goals), **res}, sort_keys=True) + "\n")


def listing(rows: list, skipped: dict, goals: list, root: Path) -> int:
    for row in rows:
        if not row.wanted(goals):
            continue
        if row.id in skipped:
            state = f"skipped ({skipped[row.id]})"
        elif row.marker and not (root / row.marker).exists():
            state = f"no {row.marker}"
        else:
            state = "runs"
        print(f"{row.id} {row.kind} {state} · {row.source} · goals {' '.join(row.goals)}")
    return 0


def main(args: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="preflight.py", description="Run the preflight rows (standards/make.md ## Preflight).")
    ap.add_argument("--rows", action="append", type=Path, help="a rows file; repeatable; replaces the default sources")
    ap.add_argument("--goals", help="the goals, space separated (default: KIT_GOALS)")
    ap.add_argument("--json", action="store_true", help="a JSON line per row and a summary line")
    ap.add_argument("--list", action="store_true", help="the matched rows and their state; none run")
    ns = ap.parse_args(args)
    root = Path.cwd()
    goals = (ns.goals if ns.goals is not None else os.environ.get("KIT_GOALS", "")).split()
    try:
        rows, skipped = load(ns.rows if ns.rows else default_sources(root), root)
    except Malformed as exc:
        print(f"preflight: {exc}", file=sys.stderr)
        return 2
    if ns.list:
        return listing(rows, skipped, goals, root)
    kit = kit_dir(root)
    t0 = clock()
    results, skips, red = [], [], None
    for row in rows:
        if not row.wanted(goals):
            continue
        if row.id in skipped:
            skips.append((row.id, skipped[row.id]))
            continue
        if row.marker and not (root / row.marker).exists():
            continue
        res = probe_row(row, root, kit)
        results.append(res)
        if not ns.json and res["verdict"] == "fixed":
            print(line_of(res, row), flush=True)
        if res["verdict"] in ("red", "timeout"):
            red = (res, row)
            break
    total = round(clock() - t0, 3)
    record(kit, results, goals)
    note = ""
    if total > NOTE_S and results:
        slow = max(results, key=lambda r: r["wall_s"])
        note = f"note: preflight took {total:.1f} s; slowest {slow['id']} {slow['wall_s']:.1f} s"
    if ns.json:
        for res in results:
            print(json.dumps(res, sort_keys=True))
        for rid, reason in skips:
            src = next(r.source for r in rows if r.id == rid)
            print(json.dumps({"id": rid, "kind": next(r.kind for r in rows if r.id == rid), "verdict": "skipped",
                              "cause": reason, "next": "", "wall_s": 0.0, "source": src}, sort_keys=True))
        print(json.dumps({"summary": {"verdict": "red" if red else "ok", "rows": len(results), "wall_s": total,
                                      "stopped": red[0]["id"] if red else "", "skipped": [s[0] for s in skips],
                                      "note": note}}, sort_keys=True))
        return 1 if red else 0
    if note:
        print(note, flush=True)
    if red:
        print(line_of(*red), file=sys.stderr, flush=True)
        return 1
    tail = f" (skipped {len(skips)}: {', '.join(f'{rid} ({why})' for rid, why in skips)})" if skips else ""
    print(f"preflight: ok {len(results)} rows in {total:.1f} s{tail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
