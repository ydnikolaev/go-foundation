#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""kit-units: `python3 scripts/kit/check-units.py <stack> [--filter EXPR] [<unit>...]`, the one driver of a stack's unit set,
and `check-units.py --tests [--filter EXPR] <unit>...`, which finds each unit's stack; also the tier rule that check-select.py loads by path.

A stack registers `@units <target> <adapter>` in .devkit/check-map.d/<stack>.map (the stack id is the file's stem); the set's
recipe is this driver. The adapter has two verbs: `<adapter> units --list` (one JSON line per unit: id, inputs, needs, tier,
optional covers) and `<adapter> units --run --tier <light|full> --out FILE [--filter EXPR] <id>...` (one result line per unit:
id, exit, wall_s, cached, tests, skips, tier, optional cover and judged). A unit id is a repo-relative path, `<stack>:<id>` its
target in the store.

A tier is derived, in this order: needs (docker, a browser, a database) is slow; else the declared marker (`unit` is unit, any
other marker slow); else unit. A price decides nothing; a name (the heavy class) decides a target of check-select only. A unit runs unless `green(digest, tier)` answers: a light row answers a light ask
only, a full row both; a full ask on a stack with a floors file reuses a green full row that carries its `cover` figure and
hands every such unit's `<id> <covered> <total> reused` line to cover-gate.py, which refuses one under a floor raised since (REUSE);
a row with no `cover` answers only when every floors file of the stack is in the unit's inputs (a raised floor moves its digest)
and the row says `judged: true` (the call that wrote it judged every coverage unit it covers green), and hands no line (RESULTS).
A Go unit's inputs hold no floors file, so Go keeps the `cover` rule. When the units list `covers` (the coverage units a unit
reaches), each digest gains a part `peers`, the sorted ids of the other listed units sharing a covers entry, so adding or
deleting a test moves the digest of every test reaching its directories; and a floored full ask runs, with each unit it runs,
every unit linked to it through shared covers entries (reason `peer`), so each directory it touches is complete in that call. A
light ask with changed paths runs, beside the units the diff re-keyed, each green unit whose covers hold the directory of a changed
path (reason `peer`, not transitively; a slow one stays unrun), so the adapter judges that directory's floor (FLOORJUDGE).
Known limit: covers is the adapter's static graph, so a test that reaches a directory only dynamically is no peer, and deleting
it moves no digest; only a run that reuses nothing judges that directory then.
The digest holds the Go test tags (FB-1217) and the values of KIT_GO_TEST_FLAGS and KIT_GO_TEST_RUNNER (FB-1303). The light tier runs every unit-tier unit with no green row, whatever its price, and prints `left for check-full: <stack>:<id>`
for the slow ones only; the full tier runs every unit with no full row. The run line tallies by reason why the units that ran had
no answer: `ran 1 (inputs 1) · reused 66` (check-select.py `miss`, `measure` for a green row a floored stack cannot answer from,
`peer` for a unit run with a linked one). A set run (no typed unit, no --filter) then appends one row of the run line's counts,
`{"target": "units:<stack>", "tier", "asked", "ran", "reused", "cached", "why"}` (asked: ran + reused + left; why: the tallies;
cached: the result lines whose `cached` is true, null when no line of the run carries a boolean one, as a stack with no cache).
A directory in KIT_CHECK_PATHS narrows either tier to the units under it (a file there narrows the light tier only).
A run with --filter proves no unit and writes no row; typed units always run, at full. `--tests` asks each stack that registers
`@units` and whose map inputs hold a file the typed paths name (or that no map row names) which units it lists, hands each typed
unit to the stack that lists it (none, or two: usage) and drives each stack with its own units; it is `make test TESTS=<unit>...`,
whose RUN= is the --filter. Exit: 0 green, 1 red, 2 usage.
Stdlib only, python3 >= 3.9, POSIX."""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import posixpath
import subprocess
import sys
import tempfile
from pathlib import Path

TAG = "check-units:"
FENCE = "unix:///kit-no-docker/docker.sock"  # DOCKER_HOST of a light target: no such socket, so docker is red there
FENCE_MARK = "kit-no-docker"
SELECTOR = None  # check-select.py, loaded by path on first use (a test sets its own)
ADAPTER = None  # (argv, capture) -> (exit, stdout); a test sets its own


def directives(texts: list[str]) -> tuple[dict[str, str], list[str]]:
    """({set target: adapter}, the `@every` goals) of the map files' texts."""
    sets, every = {}, []
    for text in texts:
        for raw in text.splitlines():
            words = raw.split("#", 1)[0].split()
            if len(words) == 3 and words[0] == "@units":
                sets[words[1]] = words[2]
            elif words[:1] == ["@every"]:
                every += words[1:]
    return sets, every


def seconds(row: dict) -> float:
    wall = row.get("wall_s")
    return float(wall) if isinstance(wall, (int, float)) and not isinstance(wall, bool) else 0.0


def tier_of(needs: bool, declared: str | None, named_slow: bool = False) -> str:
    """`unit` or `slow`: needs, then declared (`unit` or another marker), then the name (the heavy class); a price decides nothing."""
    if needs:
        return "slow"
    if declared:
        return "unit" if declared == "unit" else "slow"
    return "slow" if named_slow else "unit"


# ---- the driver ---------------------------------------------------------------------------------------------------
def selector():
    global SELECTOR
    if SELECTOR is None:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("kit_check_select_by_units", Path(__file__).resolve().parent / "check-select.py")
        SELECTOR = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(SELECTOR)
    return SELECTOR


def adapter_call(argv: list[str], capture: bool) -> tuple[int, str]:
    proc = subprocess.run(argv, stdout=subprocess.PIPE if capture else None, text=True)
    return proc.returncode, proc.stdout or ""


def call(argv: list[str], capture: bool = False) -> tuple[int, str]:
    return (ADAPTER or adapter_call)(argv, capture)


def adapter_of(cs, root: Path, stack: str) -> tuple[str, str]:
    """(the set target, its adapter) from the `@units` line of the stack's map file."""
    for path in cs.map_files(root, []):
        if path.stem == stack:
            for target, adapter in directives([cs.read(path)])[0].items():
                return target, adapter
    raise cs.Stop(2, f"{TAG} no `@units <target> <adapter>` line in a {stack}.map")


def dispatch(typed: list[str], filt: str) -> int:
    """`make test TESTS=<unit>...`: each typed unit goes to the stack that lists it; the worst exit of the stacks driven. Only a
    stack whose set target's map inputs hold a file the typed paths name is asked (FB-1202), or one no row maps (no inputs to judge)."""
    cs = selector()
    root = Path(cs.git_out("rev-parse", "--show-toplevel")).resolve()
    os.chdir(str(root))
    t, map_rows = cs.tree(root), cs.load_rows(root, [])
    plan, _ = cs.plan(t, map_rows, cs.load_registry(root, [], t.paths))
    named, files = {name for row in map_rows for name in row.targets}, set(t.under(typed))
    owners: dict[str, list[str]] = {}
    for path in cs.map_files(root, []):
        sets = directives([cs.read(path)])[0]
        for adapter in dict.fromkeys(adapter for target, adapter in sets.items()
                                     if (files & plan[target].inputs if target in plan else target not in named)):
            code, out = call([adapter, "units", "--list"], True)
            if code != 0:
                raise cs.Stop(2, f"{TAG} {adapter} units --list exited {code}")
            for unit in cs.parsed(out):
                if unit.get("id") and path.stem not in owners.setdefault(str(unit["id"]), []):
                    owners[str(unit["id"])].append(path.stem)
    for name in typed:
        if len(owners.get(name, [])) != 1:
            raise cs.Stop(2, f"{TAG} TESTS={name}: " + (f"listed by {' and '.join(owners[name])}; name one stack: check-units.py <stack> {name}"
                                                   if owners.get(name) else "no stack lists this unit"))
    worst = 0
    for stack in dict.fromkeys(owners[name][0] for name in typed):
        worst = max(worst, drive(stack, [name for name in typed if owners[name][0] == stack], filt))
    return worst


def drive(stack: str, typed: list[str], filt: str) -> int:
    cs = selector()
    root = Path(cs.git_out("rev-parse", "--show-toplevel")).resolve()
    os.chdir(str(root))
    tier = os.environ.get("KIT_TIER", "").strip() or "light"
    if tier not in ("light", "full", "sweep"):
        raise cs.Stop(2, f"{TAG} KIT_TIER={tier}: expected light, full or sweep")
    ask = "full" if typed or tier != "light" else "light"
    t, (target, adapter) = cs.tree(root), adapter_of(cs, root, stack)
    code, out = call([adapter, "units", "--list"], True)
    if code != 0:
        raise cs.Stop(2, f"{TAG} {adapter} units --list exited {code}")
    listed = {str(unit["id"]): unit for unit in cs.parsed(out) if unit.get("id")}
    if unknown := [name for name in typed if name not in listed]:
        raise cs.Stop(2, f"{TAG} {stack}: no unit {unknown[0]}")
    asked = {name.strip().removeprefix("./").strip("/") or "." for name in os.environ.get("KIT_CHECK_PATHS", "").split("\n") if name.strip()}
    dirs = {name for name in asked if name not in t.files and t.under([name])}  # FB-1204: a dir selects the units under it, both tiers
    changed = asked - dirs
    cover = cs.load_beside("cover-gate.py", "kit_cover_gate_by_units") if ask == "full" and not typed and tier != "sweep" else None
    floors = floors_files(cs, cover, stack) if cover is not None else set()
    floored = bool(floors)  # REUSE: a floored full ask reuses a row that carries its measure, or a judged one keyed by the floors
    peers = peers_of(listed)
    set_inputs, todo, digests, parts, why, reused, left, held = None, [], {}, {}, {}, {}, [], {}
    for uid in typed or listed:
        unit, name = listed[uid], f"{stack}:{uid}"
        if unit.get("inputs") is None and set_inputs is None:  # no list of its own: the inputs of the set's target
            plan, _ = cs.plan(t, cs.load_rows(root, []), cs.load_registry(root, [], t.paths))
            set_inputs = sorted(plan[target].inputs) if target in plan else t.paths
        inputs = t.under(unit["inputs"] if unit.get("inputs") is not None else set_inputs)
        if not typed and (dirs or ask == "light" and changed) and not (
                changed & set(inputs) or any(d == "." or uid == d or uid.startswith(d + "/") for d in dirs)):
            continue  # neither the diff nor a named dir reaches it; a unit never run stays for check-full
        parts[uid] = cs.digest_parts(name, inputs)
        if peers is not None:
            parts[uid]["peers"] = cs.sha("\n".join(peers[uid]))
        digests[uid] = cs.key_of(parts[uid])
        hit = None if typed or tier == "sweep" else cs.green(digests[uid], ask)
        figure = measure_of(hit)
        if hit is not None and floored and figure is None and not (floors <= set(inputs) and hit.get("judged") is True):
            hit, why[uid] = None, "measure"  # neither a figure nor a judged row keyed by the floors: the floor is unproven, it reruns
        if hit is not None:
            reused[uid] = hit
            if floored and figure is not None:
                held[uid] = figure
        elif ask == "light" and tier_of(bool(unit.get("needs")), unit.get("tier")) == "slow":
            left.append(name)
        else:
            todo.append(uid)
            why.setdefault(uid, "typed" if typed else "sweep" if tier == "sweep" else cs.miss(name, parts[uid], ask) or "other")
    if ask == "light" and peers is not None and changed and reused:
        for uid in touching(listed, reused, changed):  # FLOORJUDGE: a changed directory's reachers all run, so its floor is judged
            reused.pop(uid)
            todo.append(uid)
            why[uid] = "peer"
    if floored and peers is not None and todo:
        for uid in linked(todo, peers, parts):  # each directory a run unit covers is complete in this call
            reused.pop(uid, None)
            held.pop(uid, None)
            todo.append(uid)
            why[uid] = "peer"
    for uid, hit in reused.items():
        cs.say(f"{TAG} reused {stack}:{uid} green {hit.get('ts')}")
    for name in left:
        cs.say(f"{TAG} left for check-full: {name}")
    run_id = f"{cs.utc_now():%Y%m%dT%H%M%SZ}-{os.getpid()}"
    red, cached = run(cs, stack, adapter, ask, tier == "sweep", todo, digests, parts, filt, run_id) if todo else ([], None)
    red += refused(cs, cover, stack, held, parts, run_id) if held else []
    tally = {reason: sum(1 for uid in todo if why[uid] == reason) for reason in sorted({why[uid] for uid in todo})}
    cs.say(f"{TAG} {stack} {tier} · ran {len(todo)}{' (' + ', '.join(f'{r} {n}' for r, n in tally.items()) + ')' if tally else ''}"
           f" · reused {len(reused)} · left {len(left)}")
    if not typed and not filt:  # REQ-3: one reuse row per stack per set run, its counts the run line's
        cs.append({"run": run_id, "ts": cs.utc_now().isoformat(timespec="seconds"), "target": f"units:{stack}", "tier": tier,
                   "asked": len(todo) + len(reused) + len(left), "ran": len(todo), "reused": len(reused), "cached": cached, "why": tally})
    return 1 if red else 0


def floors_files(cs, cover, stack: str) -> set[str]:
    """The paths cover-gate.py's table of the stack was read from (none: no floors file); a malformed one stops the run."""
    try:
        table = cover.load_table(stack)
    except cover.Usage as exc:
        raise cs.Stop(2, f"{TAG} {exc}")
    return set(table.files) if table is not None else set()


def peers_of(listed: dict[str, dict]) -> dict[str, list[str]] | None:
    """{id: the sorted ids of the other listed units sharing a `covers` entry with it}, or None when no unit lists `covers`."""
    covers = {uid: {str(entry) for entry in unit["covers"]} for uid, unit in listed.items() if isinstance(unit.get("covers"), list)}
    if not covers:
        return None
    reach: dict[str, set[str]] = {}
    for uid, entries in covers.items():
        for entry in entries:
            reach.setdefault(entry, set()).add(uid)
    return {uid: sorted(set().union(*(reach[entry] for entry in covers.get(uid, ()))) - {uid}) for uid in listed}


def touching(listed: dict[str, dict], reused, changed) -> list[str]:
    """The unit-tier units of `reused` whose `covers` hold the directory of a changed path (`.` for a top-level file), in the order
    of `reused`: not transitive, and a slow unit is left out (the light tier never runs one)."""
    dirs = {posixpath.dirname(path) or "." for path in changed}
    return [uid for uid in reused if isinstance(listed[uid].get("covers"), list) and dirs & {str(e) for e in listed[uid]["covers"]}
            and tier_of(bool(listed[uid].get("needs")), listed[uid].get("tier")) != "slow"]


def linked(todo: list[str], peers: dict[str, list[str]], among) -> list[str]:
    """The units of `among` outside `todo` that shared covers entries link to a unit of it, transitively, in the order of `among`."""
    seen, stack = set(todo), list(todo)
    while stack:
        for nxt in peers.get(stack.pop(), ()):
            if nxt in among and nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return [uid for uid in among if uid in seen and uid not in todo]


def measure_of(row: dict | None) -> list[int] | None:
    """`[covered, total]` a green row carries from its adapter line, else None."""
    figure = (row or {}).get("cover")
    ok = isinstance(figure, list) and len(figure) == 2 and all(isinstance(n, int) and not isinstance(n, bool) for n in figure)
    return figure if ok and 0 <= figure[0] <= figure[1] else None


def refused(cs, cover, stack: str, held: dict[str, list[int]], parts: dict[str, dict[str, str]], run_id: str) -> list[str]:
    """Hand the reused units' `<id> <covered> <total> reused` lines to cover-gate.py `check --stack <stack> --whole`, in process,
    and repeat its output. A unit it names in a refusal is red, with a red row that voids its green so the next run reruns it; when
    it refuses with no unit named (a usage error), every reused unit is."""
    text, out, err, stdin = "".join(f"{uid} {c} {t} reused\n" for uid, (c, t) in held.items()), io.StringIO(), io.StringIO(), sys.stdin
    sys.stdin = io.StringIO(text)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cover.main(["check", "--stack", stack, "--whole"])
    finally:
        sys.stdin = stdin
    for line in out.getvalue().splitlines():
        cs.say(line)
    for line in err.getvalue().splitlines():
        cs.say(line, err=True)
    named = [uid for uid in held if any(line.startswith(f"coverage: {uid}: ") for line in err.getvalue().splitlines())]
    red = named or (list(held) if code else [])
    for uid in red:
        cs.say(f"{TAG} red {stack}:{uid} (floor raised since its last green run: make test TESTS={uid})", err=True)
        cs.append({"run": run_id, "ts": cs.utc_now().isoformat(timespec="seconds"), "target": f"{stack}:{uid}", "digest": cs.key_of(parts[uid]),
                   "exit": 1, "wall_s": 0.0, "free": False, "log": None, "tier": "full", "skips": 0, "cached": False, "parts": parts[uid]})
    return [f"{stack}:{uid}" for uid in red]


def run(cs, stack: str, adapter: str, ask: str, free: bool, todo: list[str], digests: dict[str, str], parts: dict[str, dict[str, str]],
        filt: str, run_id: str) -> tuple[list[str], int | None]:
    """Run `todo` through the adapter, a unit row each (none under a filter), carrying the key's parts and the adapter's `cover` and
    `judged`; the names that went red, and the result lines marked `cached` (None when no line carries a boolean `cached`)."""
    with tempfile.TemporaryDirectory(prefix="kit-units-") as scratch:
        out = Path(scratch) / "results.jsonl"
        code, _ = call([adapter, "units", "--run", "--tier", ask, "--out", str(out), *(["--filter", filt] if filt else []), *todo])
        results = {str(row.get("id")): row for row in cs.parsed(cs.read(out))}
    marks = [results[uid]["cached"] for uid in todo if isinstance(results.get(uid, {}).get("cached"), bool)]
    red = []
    for uid in todo:
        row = results.get(uid)
        if row is None or row.get("exit") != 0:
            red.append(f"{stack}:{uid}")
            cs.say(f"{TAG} red {stack}:{uid} (exit {row.get('exit') if row else code or 1})", err=True)
        if row is not None and not filt:
            cs.append({"run": run_id, "ts": cs.utc_now().isoformat(timespec="seconds"), "target": f"{stack}:{uid}",
                       "digest": digests[uid], "exit": row.get("exit"), "wall_s": seconds(row), "free": free, "log": None,
                       "tier": row["tier"] if row.get("tier") in ("light", "full") else ask,
                       "skips": row.get("skips", 0), "cached": bool(row.get("cached")), "parts": parts[uid],
                       **({"cover": row["cover"]} if measure_of(row) else {}),
                       **({"judged": row["judged"]} if isinstance(row.get("judged"), bool) else {})})
    return red, sum(marks) if marks else None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="check-units.py", description="Run a stack's units not green on this content.")
    tests = argv[:1] == ["--tests"]
    if not tests:
        parser.add_argument("stack")
    parser.add_argument("units", nargs="*", help="run exactly these units, at full, whatever the store holds")
    parser.add_argument("--filter", default="", help="narrow the run inside each unit (RUN=, E2E_ARGS=); no row is written")
    args = parser.parse_args(argv[1:] if tests else argv)
    args.units = [u.strip().removeprefix("./").strip("/") or "." for u in args.units]  # FB-1292: `./internal/x` names the unit `internal/x`
    try:
        if tests:
            if not args.units:
                parser.error("--tests names the units to run: check-units.py --tests <unit>...")
            return dispatch(args.units, args.filter)
        return drive(args.stack, args.units, args.filter)
    except selector().Stop as stop:
        for line in stop.lines:
            selector().say(line, err=True)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
