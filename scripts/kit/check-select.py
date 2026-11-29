#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""kit-select: `python3 scripts/kit/check-select.py [--map FILE]... [--strict] [--only TARGET...]`, one content-keyed plan.

Map (first match wins): config/check-map, config/check-map.d/*.map, .devkit/check-map.d/*.map; a module check
(config/modules.ini) adds its deps, [shared] and the registry files to its inputs; `@every <goal>...` names goals whose inputs
are the whole tree, `@goal <target> <glob>...` a full-tier goal whose inputs are the tracked paths its globs match (the light tier
leaves it for check-full; a glob that matches none is exit 3), `@units <target> <adapter>` a target scripts/kit/check-units.py tiers unit by unit,
`@static <target>...` targets of the static class (a name ending -lint, -types, -vet, -fmt or -format is one already). A target runs iff
`green(digest(name, inputs), tier)` has no answer; rows go to <git common dir>/kit/runs.jsonl, every worktree's store, read line
by line (a `reads:` or `tree:` row of tests/run.py to its record beside it, kit/reads/ or kit/tree-rows/: S8). The digest
is of `digest_parts`: name, kit tag (the managed kit files' content, not the devkit version), tools (uv, python, go, node), map text, the Go test tags (FB-1217) and the values of
KIT_GO_TEST_FLAGS and KIT_GO_TEST_RUNNER (FB-1303) with the repo root as `<root>`, and the inputs; a target row carries the
parts and `miss` names the one that moved. A green row answers at any age, a close included: it stays green until its digest changes (S13); a full ask reuses no `@units` target whose stack's measure is not of this tree (FB-1212). The tier
is derived (check-units.py: needs, declared, never a price): light leaves the slow targets (needs or declared) for check-full, with
docker unreachable, and reports a run over 180 s without refusing it; sweep is full with the store ignored; `--only` runs the named targets as check-full does,
skips one that rows name but an earlier row hides (one `skipped` line names the pack and that row) and refuses one no row names.
Clocks KIT_LIGHT_S (900) and KIT_FULL_S (3600) are hang guards: they kill, go red and name the slowest three (a loaded host
must not trip them).
Before the first target starts, the install dir (a tracked lockfile) of every node source or manifest among the inputs of the targets to
run is settled once by scripts/kit/deps.py `ensure`: a typecheck never meets the node_modules a vitest set reinstalls.
Targets run at once up to make's jobserver (a client: one in kit-select's slot, a fifo token per further one), each printed
as one block when it ends; `n` in MAKEFLAGS runs nothing. A red coverage-config (the floors files) starts no target. The
static class runs before every test target (FB-1376): a static red starts none (`stopped before tests <names>: static red
<name>`). In the light tier nothing starts after a red (`stopped after red <name>: not started <names>`); full and sweep run
the static, light and unclassed classes past a red. The heavy class starts only when they all ended green, one at a time,
and stops at its first red; a red run ends on `red <n>: <target> (exit <c>), ...`. SIGTERM or SIGINT kills every running target and exits 143 or 130. `--explain <path>...` prints each path's map line (or its module), targets
and `hit` or `runs`, runs nothing (exit 1 for a path with no row and no module check).
The run row (no `target`) carries `"scope": "units"` (FB-1323): its `exit` is of the targets kit-select ran, not of `make check`, whose
CHECK_EXTRA gates run beside it and write no row; no reader takes the row as make check's verdict (a row with no `scope` is the same).
Exit: 0 green; 1 red; 2 usage or a malformed row; 3 refusal. Stdlib only, python3 >= 3.9, POSIX."""
from __future__ import annotations

import argparse
import array
import datetime
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
import queue
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HAND_STEP_VERSION = "unreleased"
TAG = "check-select:"
CAP = 10
FULL_GOALS = ("check-full", "check-docker")
REGISTRY_FILES = ("config/modules.ini", "scripts/kit/modules.py")
KIT_PATH = re.compile(r"scripts/kit/|\.devkit/|mk/kit-[^/]*\.mk\Z")  # the managed files the `tag` part keys by content (REQ-7)
REFUSE_FULL = "KIT_TIER=full is set by check-full and check-docker only; run one of them as the make goal"
KEEP_DAYS = 14  # the first append of a day drops rows, records and logs older than this
READS, TREE_KIND = "reads:", "tree:"  # tests/run.py's row kinds that are records: a small file's reads, a medium file's
KEPT = {READS: "reads", TREE_KIND: "tree-rows"}  # S8: kinds kept as records under kit/<dir>/, never as store lines
SHAPE = "runs.v2"  # S8: the marker beside the store: its KEPT rows were moved out (`compact`)
GRACE = 7  # seconds between SIGTERM and SIGKILL of a killed target: core/run.py HOLD_GRACE (no devkit import)
CLOCKS = {"light": ("KIT_LIGHT_S", 900.0), "full": ("KIT_FULL_S", 3600.0), "sweep": ("KIT_FULL_S", 3600.0)}
TARGET_ENV = ("KIT_CHECK_PATHS", "KIT_CHECK_MODULES", "KIT_COVER_BASE")
LIGHT_BUDGET_S = 180  # a light run over this is reported, never refused
CLASS_ORDER = ("static", "light", "unclassed", "heavy")  # the run order of a tier; the tier itself is units.tier_of
STATIC_SUFFIXES = ("-lint", "-types", "-vet", "-fmt", "-format")  # FB-1376: a target so named is static, as `@static` names one
TOOLS = "uv --version; uv run --no-project --no-python-downloads -q python --version; python3 --version; go version; node --version"

# --- vendored from lib/devkit/checks/makefile_wired.py: edit there ---
TIER_LINE = re.compile(r"^check-full\s*:\s*(?:(?:export|override|private)\s+)*KIT_TIER\s*(?:::=|:=|=)\s*full\s*$")
COND_OPEN = re.compile(r"^(?:ifeq|ifneq|ifdef|ifndef)\b")
COND_END = re.compile(r"^endif\b")


def logical_lines(text: str) -> list[str]:
    """The Makefile's lines with `\\` continuations joined and `#` comments dropped."""
    joined = re.sub(r"\\\n", " ", text)
    return [line.split("#", 1)[0] for line in joined.splitlines()]


def tiers_line(text: str) -> bool:
    """True when a column-0 `check-full: KIT_TIER := full` line sits outside every conditional block (strict mode)."""
    depth = 0
    for line in logical_lines(text):
        head = line.lstrip(" ")
        if COND_OPEN.match(head):
            depth += 1
        elif COND_END.match(head):
            depth = max(0, depth - 1)
        elif depth == 0 and TIER_LINE.match(line):
            return True
    return False
# --- end vendored ---

# --- vendored from template/GNUmakefile: edit both ---
CLASS_LIGHT = ("check", "lint", "fmt", "vet")
CLASS_HEAVY = ("check-%", "%-check", "test", "test-%", "e2e%", "%-gate", "build", "build-%", "%-build",
               "image", "image-%", "%-image", "sweep")
CLASS_DOCKER = ("check-docker",)
CLASS_DEV = ("dev-up", "dev-down", "dev-status", "run", "serve", "dev-%", "%-run", "serve-%", "run-%", "watch%",
             "%-dev", "%-serve", "%-watch")
# --- end vendored (GNUmakefile) ---

class Stop(Exception):
    """End the run: print `lines` (stderr) and exit `code`."""
    def __init__(self, code: int, *lines: str) -> None:
        super().__init__(lines[0] if lines else "")
        self.code, self.lines = code, lines

def say(line: str, err: bool = False) -> None:
    print(line, file=sys.stderr if err else sys.stdout, flush=True)

def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

def git_call(*args: str, stdin: bytes = b"", env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, input=stdin, env=env)

GIT = git_call
CLOCK = time.monotonic

def run_git(*args: str, stdin: bytes = b"", env: dict[str, str] | None = None):
    try:
        return GIT(*args, stdin=stdin, env=env)
    except OSError as exc:
        raise Stop(3, f"{TAG} git {' '.join(args)}: {exc}")

def git_out(*args: str, stdin: bytes = b"") -> str:
    """git's stdout, stripped; a failure is a refusal naming git (exit 3), never an empty answer."""
    proc = run_git(*args, stdin=stdin)
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Stop(3, f"{TAG} git {' '.join(args)}: {lines[0] if lines else f'exit {proc.returncode}'}")
    return proc.stdout.decode("utf-8", "replace").strip()

def git_try(*args: str) -> str | None:
    """git's stdout, stripped, or None on any failure (a probe, not a requirement)."""
    proc = run_git(*args)
    return proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else None

def nul_list(*args: str) -> list[str]:
    proc = run_git(*args)
    if proc.returncode != 0:
        git_out(*args)  # raises the refusal with git's own words
    return [os.fsdecode(item) for item in proc.stdout.split(b"\0") if item]

class Row:
    def __init__(self, where: str, glob: str, targets: list[str]) -> None:
        self.where, self.glob, self.targets = where, glob, targets  # targets empty = `-`
        self.segs = glob_segs(glob)

def seg_regex(seg: str):
    return re.compile("".join("[^/]*" if ch == "*" else "[^/]" if ch == "?" else re.escape(ch) for ch in seg))

def glob_segs(glob: str) -> list:
    return [None if seg == "**" else seg_regex(seg) for seg in glob.split("/") if seg]

def glob_match(segs: list, path: str) -> bool:
    """Anchored match of a compiled glob (None = `**`) against a repo-relative path split on `/`."""
    parts = [p for p in path.split("/") if p]
    here = {0}
    for seg in segs:
        nxt = set()
        for pos in here:
            if seg is None:
                nxt.update(range(pos, len(parts) + 1))
            elif pos < len(parts) and seg.fullmatch(parts[pos]):
                nxt.add(pos + 1)
        if not (here := nxt):
            return False
    return len(parts) in here

def map_name(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)

def read_goals(path: Path, root: Path) -> list[tuple[str, str, list[str]]]:
    """The `@goal <target> <glob>...` lines of a map file as (`file:line`, target, globs); a line with no glob or a flag for a
    target is malformed (exit 2), as a row is."""
    name, out = map_name(path, root), []
    for number, raw in enumerate(read(path).splitlines(), 1):
        words = raw.split("#", 1)[0].split()
        if words[:1] != ["@goal"]:
            continue
        if len(words) < 3 or words[1].startswith("-") or "=" in words[1]:
            raise Stop(2, f"{TAG} {name}:{number}: malformed line {' '.join(words)!r}: want `@goal <target> <glob>...`")
        out.append((f"{name}:{number}", words[1], words[2:]))
    return out

def read_statics(path: Path, root: Path) -> list[str]:
    """The targets of a map file's `@static <target>...` lines; a line with no target or a flag for one is malformed (exit 2)."""
    name, out = map_name(path, root), []
    for number, raw in enumerate(read(path).splitlines(), 1):
        words = raw.split("#", 1)[0].split()
        if words[:1] != ["@static"]:
            continue
        if len(words) < 2 or any(word.startswith("-") or "=" in word for word in words[1:]):
            raise Stop(2, f"{TAG} {name}:{number}: malformed line {' '.join(words)!r}: want `@static <target>...`")
        out += words[1:]
    return out

def is_static(name: str, named=()) -> bool:
    """FB-1376: the static class, run before every test target: a name ending one of STATIC_SUFFIXES, or one `@static` names."""
    return name in named or name.endswith(STATIC_SUFFIXES)

def read_map(path: Path, root: Path) -> list[Row]:
    name = map_name(path, root)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Stop(2, f"{TAG} {name}: not utf-8: {exc.reason}")
    rows = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("@"):
            continue
        fields = line.split()
        flags = [t for t in fields[1:] if t != "-" and (t.startswith("-") or "=" in t)]
        bad = ("want `<glob> <target>...` or `<glob> -`" if len(fields) < 2 else
               "`-` stands alone" if "-" in fields[1:] and fields[1:] != ["-"] else
               f"{flags[0]!r} is not a make target" if flags else "")
        if bad:
            raise Stop(2, f"{TAG} {name}:{number}: malformed row {line!r}: {bad}")
        rows.append(Row(f"{name}:{number}", fields[0], [] if fields[1:] == ["-"] else fields[1:]))
    return rows

def map_files(root: Path, explicit: list[Path]) -> list[Path]:
    for path in explicit:
        if not path.is_file():
            raise Stop(2, f"{TAG} --map {path}: no such file")
    if explicit:
        return list(explicit)
    files = [p for p in [root / "config" / "check-map"] if p.is_file()]
    return files + sorted((root / "config" / "check-map.d").glob("*.map")) + sorted((root / ".devkit" / "check-map.d").glob("*.map"))

def load_rows(root: Path, explicit: list[Path]) -> list[Row]:
    return [row for path in map_files(root, explicit) for row in read_map(path, root)]

def first_row(rows: list[Row], path: str) -> Row | None:
    return next((row for row in rows if glob_match(row.segs, path)), None)

def project_has_tiers(root: Path) -> bool:
    files = [root / "Makefile"] + [p for p in sorted((root / "mk").glob("*.mk")) if not p.name.startswith("kit-")]
    return any(tiers_line(read(path)) for path in files)

def config_value(root: Path, key: str) -> str:
    """The last `[export ]KEY=value` line of .devkit/config.env, quotes and ` #` comment dropped."""
    value = ""
    for raw in read(root / ".devkit" / "config.env").splitlines():
        line = raw.strip()
        name, eq, val = (line[len("export "):].lstrip() if line.startswith("export ") else line).partition("=")
        if eq and not line.startswith("#") and name.strip() == key:
            value = val.split(" #", 1)[0].strip().strip("'\"")
    return value

def csv_names(root: Path, key: str) -> list[str]:
    """A comma-separated name list the shim reads: the environment first, else .devkit/config.env."""
    raw = os.environ.get(key, "") or config_value(root, key)
    return [name for name in raw.replace(",", " ").split() if name]

def class_lists(root: Path) -> tuple[list[str], list[str], list[str], list[str]]:
    """(KIT_HEAVY_TARGETS, KIT_DOCKER_TARGETS, KIT_LIGHT_TARGETS, KIT_DEV_TARGETS) entries: names or `%` patterns."""
    return tuple(csv_names(root, f"KIT_{key}_TARGETS") for key in ("HEAVY", "DOCKER", "LIGHT", "DEV"))

def class_match(name: str, entries) -> bool:
    """Make's `filter` rule: an entry is a name, or a pattern where `%` is the one wildcard."""
    return any(name == entry or ("%" in entry and fnmatch.fnmatchcase(name, entry.replace("%", "*"))) for entry in entries)

def target_class(name: str, heavy_names, docker_names, light_names=None, dev_names=None) -> str:
    """light, heavy or unclassed, as the queue shim classes a goal (template/GNUmakefile; FB-619, FB-1087)."""
    if name in CLASS_LIGHT and not class_match(name, heavy_names):
        return "light"
    heavy_listed = class_match(name, heavy_names) or class_match(name, docker_names) or name in CLASS_DOCKER
    if not heavy_listed and class_match(name, [*CLASS_DEV, *(dev_names or [])]):
        return "unclassed"
    if light_names and class_match(name, light_names) and not heavy_listed:
        return "light"
    return "heavy" if heavy_listed or class_match(name, CLASS_HEAVY) else "unclassed"

def target_tier(name: str, classes) -> str:
    """unit or slow: needs (a docker target), then declared (KIT_HEAVY_TARGETS, KIT_LIGHT_TARGETS; `unit` and the light names always),
    then the name (the heavy class); a price decides nothing."""
    heavy, docker, light, _dev = classes
    declared = "slow" if class_match(name, heavy) else "unit" if name in ("unit", *CLASS_LIGHT) or class_match(name, light) else None
    return units().tier_of(class_match(name, docker) or name in CLASS_DOCKER, declared,
                           target_class(name, *classes) == "heavy")

def left_way_out(name: str, is_goal: bool, classes) -> str:
    """The tail of a `left for check-full: <x>` line (FB-1398): a lane close merges without <x>, and the way to run it here,
    only when it is true: KIT_LIGHT_TARGETS moves a target that the name alone made slow, never a goal or a docker target."""
    heavy, docker, light, dev = classes
    if is_goal:
        return "a lane close merges without it; a @goal runs in check-full only"
    if target_tier(name, (heavy, docker, [*light, name], dev)) == "unit":
        return (f"a lane close merges without it; KIT_LIGHT_TARGETS={name} runs it here, "
                "or split its type check into a light target")
    return "a lane close merges without it; it is slow by KIT_HEAVY_TARGETS, a docker need or a unit's tier marker"

def load_beside(file: str, name: str):
    """A script beside this one, loaded afresh by path (no bytecode written); None when it is absent."""
    path = Path(__file__).resolve().parent / file
    if not path.is_file():
        return None
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

_UNITS = None

def units():
    """check-units.py (the tier rule) loaded by path once; it sits beside this script."""
    global _UNITS
    _UNITS = _UNITS or load_beside("check-units.py", "kit_units")
    if _UNITS is None:
        raise Stop(2, f"{TAG} scripts/kit/check-units.py is missing; next: devkit update --apply")
    return _UNITS

def load_registry(root: Path, explicit: list[Path], listed: list[str]):
    """The module registry over `listed`, or None (`--map` given, no config/modules.ini, no module); exit 2 when bad."""
    if explicit or not (root / "config" / "modules.ini").is_file():
        return None
    reader = load_beside("modules.py", "kit_modules")
    if reader is None:
        raise Stop(2, f"{TAG} config/modules.ini needs scripts/kit/modules.py; next: devkit update --apply")
    try:
        sections, compose = reader.parse(read(root / "config" / "modules.ini"))
        reg = reader.build(sections, sorted(listed) if sections or compose.rows else [], compose)
    except reader.RegistryError as exc:
        raise Stop(2, f"{TAG} {exc}")
    return reg if reg.modules else None

class Tree:
    """The work tree read once: `files` {path: index blob, or `git hash-object` when dirty or untracked}, sorted `paths`,
    `untracked`, `clean` (tracked files match the index), `common` (git common dir), the kit `tag` (the sorted `path\\0blob` pairs
    of the files under scripts/kit/, .devkit/ and mk/kit-*.mk, a dirty or untracked one by its content: an update of the kit that
    changes none of them leaves it equal), the `maps`, their text, `sets`, `every`, `goals` and `static`."""
    def __init__(self, root: Path, maps: list[Path]) -> None:
        self.root, self.files = root, {}
        for item in nul_list("ls-files", "-s", "-z"):
            meta, _, path = item.partition("\t")
            self.files[path] = meta.split()[1]
        changed = set(nul_list("ls-files", "-z", "-m", "-o", "--exclude-standard"))  # dirty, deleted, conflicted, new
        self.untracked = changed - set(self.files)
        self.clean = not changed - self.untracked
        gone = {path for path in changed if not os.path.lexists(root / path)}
        self.files = {path: blob for path, blob in self.files.items() if path not in gone}
        todo = sorted(p for p in changed - gone if "\n" not in p and not (root / p).is_dir())
        if todo:
            self.files.update(zip(todo, git_out("hash-object", "--stdin-paths", stdin="\n".join(todo).encode()).split()))
        self.paths = sorted(self.files)
        self.common = Path(c) if (c := git_try("rev-parse", "--path-format=absolute", "--git-common-dir")) else None
        self.tag = "".join(f"{path}\0{self.files[path]}\n" for path in self.paths if KIT_PATH.match(path))
        self.maps, self.map_text = maps, "".join(read(path) for path in maps)
        self.sets, self.every = units().directives([read(path) for path in maps])  # `@units` targets, `@every` goals
        self.goals = [line for path in maps for line in read_goals(path, root)]  # `@goal` lines: (where, target, globs)
        self.static = {name for path in maps for name in read_statics(path, root)}  # `@static` targets (FB-1376)

    def under(self, paths) -> list[str]:
        """The files `paths` name: each a file, or a directory (every file under it; `.` or empty is the whole tree)."""
        names = {str(raw).strip().strip("/") for raw in paths}
        if names & {"", "."}:
            return self.paths
        dirs = tuple(name + "/" for name in names)
        return [path for path in self.paths if path in names or path.startswith(dirs)]

_TREE: Tree | None = None
_ROWS = None  # the store as this process first read it: `rows()`
_INDEX = None  # what the selector asks of it: positions, no row held (`Index`)

def reset() -> None:
    """Forget the tree and the store read so far (a caller that changed either)."""
    global _TREE, _ROWS, _INDEX, _SHAPED
    if isinstance(_ROWS, StoreRows):
        _ROWS.close()
    _TREE = _ROWS = _INDEX = None
    _SHAPED = False

def tree(root: Path | None = None, maps: list[Path] | None = None) -> Tree:
    global _TREE
    if _TREE is None:
        top = Path(root or git_out("rev-parse", "--show-toplevel")).resolve()
        _TREE = Tree(top, map_files(top, []) if maps is None else maps)
    return _TREE

PART_ORDER = ("name", "tag", "tools", "map", "env", "inputs")
RECIPE_ENV = ("KIT_GO_TEST_TAGS_LIGHT", "KIT_GO_TEST_TAGS_FULL", "KIT_GO_TEST_FLAGS", "KIT_GO_TEST_RUNNER")  # FB-1217, FB-1303: the recipe's inputs

def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def digest_parts(name: str, paths) -> dict[str, str]:
    """The key's parts, each the sha256 of its own text, in PART_ORDER: the `name`, the kit `tag` (Tree.tag: the content of the
    managed kit files, never the devkit version; `miss` naming `tag` means a kit file changed), the `tools` (TOOLS' output,
    memoized on Tree.tools), the `map` text, the `env` (the RECIPE_ENV values with the repo root as `<root>`, so a path to a
    checkout keys nothing: two worktrees of one recipe agree) and the `inputs` (sorted path and blob pairs)."""
    t, Tree.tools = tree(), getattr(Tree, "tools", "") or subprocess.run(["sh", "-c", TOOLS], capture_output=True).stdout
    env = [os.environ.get(key, "").replace(str(t.root), "<root>") for key in RECIPE_ENV]
    text = {"name": name, "tag": t.tag, "tools": Tree.tools.decode("utf-8", "replace"), "map": t.map_text,
            "env": "\0".join(env), "inputs": "".join(f"{path}\0{t.files[path]}\n" for path in t.under(paths))}
    return {part: sha(text[part]) for part in PART_ORDER}

def key_of(parts: dict[str, str]) -> str:
    return sha("".join(parts.values()))

def digest(name: str, paths) -> str:
    """The sha256 of digest_parts' values, in order."""
    return key_of(digest_parts(name, paths))

def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)

def when(row) -> datetime.datetime | None:
    """A row's `ts` as an aware time, None when it has none; a trailing `Z` (tests/run.py writes one) is UTC on every
    python3 this script runs on (fromisoformat takes it from 3.11 only)."""
    try:
        text = str(row.get("ts"))
        at = datetime.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except (ValueError, AttributeError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=datetime.timezone.utc)

def store() -> Path | None:
    return tree().common / "kit" / "runs.jsonl" if tree().common else None

def parsed(text: str) -> list[dict]:
    """The JSON object lines of `text`; any other line is skipped."""
    out = []
    for raw in text.splitlines():
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return [row for row in out if isinstance(row, dict)]

def streamed(path: Path):
    """The JSON object lines of the file at `path`, one at a time with its raw line (never the whole file read at once);
    any other line is skipped, a missing file is none."""
    for raw in raw_lines(path):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row, raw

def kept_kind(target: object) -> str | None:
    """The KEPT kind of a row's target (`reads:`, `tree:`), else None."""
    return next((kind for kind in KEPT if isinstance(target, str) and target.startswith(kind)), None)

def kept_path(target: str) -> Path | None:
    """Where the record of a KEPT target lives: `<git common dir>/kit/<dir>/<file, `/` as `__`>.json`."""
    kind = kept_kind(target)
    return store().parent / KEPT[kind] / (target[len(kind):].replace("/", "__") + ".json") if kind and store() else None

def load_json(path: Path | None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, TypeError, ValueError):
        return None

def kept_of(target: str) -> dict | None:
    """The record of a KEPT target (S8): of `reads:<file>` its newest row, of `tree:<file>` {digest: its newest row}."""
    migrate()
    data = load_json(kept_path(target))
    return data if isinstance(data, dict) else None

def kept_rows(kind: str) -> list[dict]:
    """Every record of `kind` as rows, by file name: a `reads:` record is its row, a `tree:` record each of its rows."""
    migrate()
    path, out = store(), []
    for file in sorted((path.parent / KEPT[kind]).glob("*.json")) if path else []:
        data = load_json(file)
        rows_ = [data] if kind == READS else list(data.values()) if isinstance(data, dict) else []
        out += [row for row in rows_ if isinstance(row, dict)]
    return out

CHUNK = 1 << 20  # bytes of the store read at a time

class StoreRows:
    """The store's rows, oldest first, as a sequence that holds none of them: it keeps the offset and length of each (12 bytes a
    row; a store of 1.8 M rows parsed into dicts was 1.9 GB) and parses a row when it is asked for. It iterates (one streamed
    pass, which also learns the offsets), has a length, is indexed (negatives too) and equals a list of the same rows. The file is
    held open from the first ask: a compaction renames a new store over the path and this one keeps the file it read. A KEPT
    row an older writer appended is not one of the rows (its record is, `kept_of`)."""
    def __init__(self, path: Path) -> None:
        self.at = self.size = None
        self.lock = threading.Lock()
        self.handle = None
        try:
            self.handle = open(path, "rb")
        except OSError:
            self.at, self.size = array.array("Q"), array.array("I")  # a missing store has no rows

    def read(self, pos: int, size: int) -> bytes:
        with self.lock:
            self.handle.seek(pos)
            return self.handle.read(size)

    def scan(self):
        """(offset, length, row) of each row line, one chunk of the file in memory at a time."""
        pos, start, tail = 0, 0, b""
        while self.handle is not None:
            block = self.read(pos, CHUNK)
            if not block:
                break
            pos += len(block)
            data = tail + block
            cut = data.rfind(b"\n") + 1
            tail = data[cut:]
            for raw in data[:cut].split(b"\n")[:-1]:
                yield from self.parsed(start, len(raw) + 1, raw)
                start += len(raw) + 1
        if tail:
            yield from self.parsed(start, len(tail), tail)

    @staticmethod
    def parsed(start: int, length: int, raw: bytes):
        try:
            row = json.loads(raw)
        except ValueError:
            return
        if isinstance(row, dict) and not kept_kind(row.get("target")):
            yield start, length, row

    def __iter__(self):
        learn = self.at is None
        at, size = array.array("Q"), array.array("I")
        for start, length, row in self.scan():
            if learn:
                at.append(start)
                size.append(length)
            yield row
        if learn:
            self.at, self.size = at, size

    def known(self) -> array.array:
        if self.at is None:
            for _row in self:
                pass
        return self.at

    def __len__(self) -> int:
        return len(self.known())

    def __getitem__(self, item):
        if isinstance(item, slice):
            return [self[i] for i in range(*item.indices(len(self)))]
        at = self.known()
        item = item + len(at) if item < 0 else item
        if not 0 <= item < len(at):
            raise IndexError("store row index out of range")
        return json.loads(self.read(at[item], self.size[item]))

    def __reversed__(self):
        return (self[i] for i in range(len(self) - 1, -1, -1))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, (list, StoreRows)) and len(self) == len(other) and all(a == b for a, b in zip(self, other))

    def __repr__(self) -> str:
        return f"StoreRows({len(self)} rows)"

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None

def rows():
    """The store's rows, oldest first, as this process first read them (its own appends are not read back): a `StoreRows`, which
    streams the store and holds no row. Decisions on one digest or target ask `index()`, not a pass over these."""
    global _ROWS
    if _ROWS is None:
        migrate()
        _ROWS = StoreRows(store()) if store() else []
    return _ROWS

def hex_key(digest: str):
    """A digest as the dict key `Index` holds it: its 32 bytes when it is the lowercase hex of a sha256 (65 bytes a key, not 113), else itself."""
    if len(digest) == 64:
        try:
            raw = bytes.fromhex(digest)
        except ValueError:
            return digest
        if raw.hex() == digest:
            return raw
    return digest

class Index:
    """What the selector asks of the store, from one pass over `rows()` that keeps no row: the position of the newest row of each
    digest (`light`), of its newest row that is red or of the full tier (`full`), of the newest row of each target (`last`), and for
    the coverage base the run of the newest green row of each target (`green_run`, the run rows under None) and the tree of each
    run's newest run row (`run_tree`). The row that answers is read back from its position."""
    def __init__(self, source) -> None:
        self.source = source
        self.light: dict = {}
        self.full: dict = {}
        self.last: dict[str, int] = {}
        self.green_run: dict = {}
        self.run_tree: dict = {}
        for at, row in enumerate(source):
            self.add(row, at)

    def add(self, row: dict, at: int) -> None:
        target, digest, run = row.get("target"), row.get("digest"), row.get("run")
        run = run if isinstance(run, str) else None
        if isinstance(digest, str):
            key = hex_key(digest)
            self.light[key] = at
            if row.get("exit") != 0 or row.get("tier") == "full":
                self.full[key] = at
        if "target" not in row:  # a run row
            tree_ = row.get("tree")
            self.run_tree[run] = tree_ if isinstance(tree_, str) else None
        if isinstance(target, str):
            self.last[target] = at
        if row.get("exit") == 0 and ("target" not in row or isinstance(target, str)):
            self.green_run[target if "target" in row else None] = run

    def row(self, at: int | None) -> dict | None:
        return self.source[at] if at is not None else None

def index() -> Index:
    """The store as the selector asks of it, indexed once by this process; its own appends are not read back."""
    global _INDEX
    if _INDEX is None:
        _INDEX = Index(rows())
    return _INDEX

def green(digest: str, tier: str = "light") -> dict | None:
    """The newest target row of `digest` that proves `tier`, when green, whatever its age (S13: a green digest stays green until
    its inputs change), else None: a light row answers a light ask only, a full row both, a row with no tier is light; a later
    red voids a green."""
    held = index()
    key = hex_key(digest)
    row = held.row(held.light.get(key))
    if row is None or row.get("exit") != 0:
        return None
    if tier == "light" or row.get("tier") == "full":
        return row
    row = held.row(held.full.get(key))  # the newest red or full row: a red voids, a full green answers
    return row if row is not None and row.get("exit") == 0 else None

def miss(name: str, parts: dict[str, str], tier: str = "light") -> str:
    """Why `name` has no answer, from the newest row whose `target` is `name`: `new` (no row), `red`, `tier` (a light row, a full ask), `unrecorded` (a row with no `parts`), else the names of the parts that moved, sorted
    and joined by `+` (`inputs`, `env+tools`). The row's own verdict comes before its parts. "" when the row and `parts`
    agree: asked of a unit `green` gave none, that is a row `green` cannot see (another digest of the same parts)."""
    row = index().row(index().last.get(name))
    if row is None:
        return "new"
    if row.get("exit") != 0:
        return "red"
    if tier != "light" and row.get("tier") != "full":
        return "tier"
    if not isinstance(row.get("parts"), dict):
        return "unrecorded"
    return "+".join(sorted(part for part in parts if row["parts"].get(part) != parts[part]))

def append(row: dict) -> None:
    """Append one row under the flock: a KEPT row goes to its record (`keep`), any other is a store line; the first append of
    a day, or the first to a store of the old shape, compacts first (`prune`). A failure is one `warn:` line."""
    path = store()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.parent / "runs.jsonl.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # released when the lock file closes
            prune(path)
            if kept_kind(row.get("target")):
                keep([row])
                return
            with open(path, "a", encoding="utf-8") as out:
                out.write(json.dumps(row, separators=(",", ":")) + "\n")
    except OSError as exc:
        say(f"warn: run row not written: {exc}", err=True)

_SHAPED = False  # this process saw the store's SHAPE marker, or made it

def migrate() -> None:
    """S8, on the first read of a process: a store with no SHAPE marker (an older kit wrote it) is compacted under the flock
    before it is read. A failure is one `warn:` line; the store is then read as it is."""
    global _SHAPED
    path = store()
    if _SHAPED or path is None:
        return
    _SHAPED = True
    if (path.parent / SHAPE).is_file() or not path.is_file():
        return
    try:
        with open(path.parent / "runs.jsonl.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            prune(path)
    except OSError as exc:
        say(f"warn: run store not compacted: {exc}", err=True)

def prune(path: Path) -> None:
    """Under the flock: `compact` a store of the old shape (no SHAPE marker) or one last written before today (UTC)."""
    now, marker = utc_now(), path.parent / SHAPE
    if marker.is_file() and (not path.is_file() or
                             datetime.datetime.fromtimestamp(path.stat().st_mtime, now.tzinfo).date() >= now.date()):
        return
    compact(path, now)
    marker.touch()

def raw_lines(path: Path):
    try:
        handle = open(path, "rb")
    except OSError:
        return
    with handle:
        yield from handle

def compact(path: Path, now: datetime.datetime) -> None:
    """S8, under the flock, one streamed pass: move each KEPT row to its record (`keep`) and rewrite the store without
    them and without a row over KEEP_DAYS old (or with no `ts`): a green row answers at any age (S13), so none is dropped
    sooner; then drop the logs and records over KEEP_DAYS old. Readers take no lock: they see the old store or the new one."""
    cutoff = now - datetime.timedelta(days=KEEP_DAYS)
    newest: dict = {}  # a reads: row per file, a tree: row per (file, digest): the rest of their rows are dropped
    if path.is_file():
        scratch = path.with_name(f"runs.jsonl.{os.getpid()}.tmp")
        with open(scratch, "wb") as out:
            for row, raw in streamed(path):
                at, target = when(row), row.get("target")
                if at is None or at <= cutoff:
                    continue
                if kind := kept_kind(target):
                    key = target if kind == READS else (target, str(row.get("digest")))
                    if not newer(newest.get(key), row):
                        newest[key] = row
                    continue
                out.write(raw if raw.endswith(b"\n") else raw + b"\n")
        keep(list(newest.values()))  # the records first: a crash before the rename leaves the rows to move again
        os.replace(scratch, path)
    for folder, pattern in (("logs", "*.log"), *((name, "*.json") for name in KEPT.values())):
        for item in (path.parent / folder).glob(pattern):
            if item.stat().st_mtime < cutoff.timestamp():
                item.unlink()

def newer(have: dict | None, row: dict) -> bool:
    """`have` is a row of a later `ts` than `row`: it stays (a row of the same `ts` gives way to the later written)."""
    dawn = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return isinstance(have, dict) and (when(have) or dawn) > (when(row) or dawn)

def keep(found: list[dict]) -> None:
    """Under the flock: write KEPT rows into their records, each whole or not at all (tmp + rename). A `reads:` row is its
    file's record unless the record is newer; a `tree:` row is the newest of its digest in its file's record, whose rows
    over KEEP_DAYS old it drops."""
    cutoff, out = utc_now() - datetime.timedelta(days=KEEP_DAYS), {}
    for row in found:
        path = kept_path(row["target"])
        if kept_kind(row["target"]) == READS:
            if not newer(out[path] if path in out else load_json(path), row):
                out[path] = row
            continue
        record = out.get(path)
        if record is None:
            loaded = load_json(path)
            record = loaded if isinstance(loaded, dict) else {}
        digest = str(row.get("digest"))
        if not newer(record.get(digest), row):
            record[digest] = row
        out[path] = {d: r for d, r in record.items() if isinstance(r, dict) and (when(r) or cutoff) > cutoff}
    for path, data in out.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        scratch.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(scratch, path)

def base_tree(target: str | None = None) -> str | None:
    """The tree of the run that holds the newest green row (of `target`; None: of any run), when git still has it. A run row
    says its units were green (`scope: units`, FB-1323), never that `make check` was: CHECK_EXTRA gates run beside kit-select
    and leave no row; this base is the coverage diff base, which a CHECK_EXTRA red does not touch."""
    held, key = index(), target or None  # the run rows are held under None
    if key not in held.green_run:
        return None
    base = held.run_tree.get(held.green_run[key])
    return base if isinstance(base, str) and run_git("cat-file", "-e", base + "^{tree}").returncode == 0 else None

class Target:
    """A map target: its `inputs`, its `own` paths (its row's or module's, no dependency's) and the `modules` it checks."""
    def __init__(self) -> None:
        self.inputs, self.own, self.modules = set(), set(), set()

def plan(t: Tree, rows_: list[Row], reg) -> tuple[dict[str, Target], list[str]]:
    """({target: Target} in map order, then the module checks; the paths no row and no module check maps)."""
    out, won, unmapped = {}, {}, []
    owner = {path: reg.of(path) for path in t.paths} if reg is not None else {}
    checked = sorted(name for name, mod in (reg.modules.items() if reg is not None else []) if mod.check)
    for path in t.paths:
        row = first_row(rows_, path)
        if row is not None:
            won.setdefault(id(row), []).append(path)
        elif owner.get(path) not in checked:
            unmapped.append(path)
    for row in rows_:
        for name in row.targets if id(row) in won else []:
            item = out.setdefault(name, Target())
            item.own.update(won[id(row)])
            item.inputs.update(won[id(row)])
    for module in checked:
        deps, todo = set(), [module]
        while todo:  # what the module depends on, transitively ([shared] included)
            fresh = set(reg.deps(todo.pop())) - deps
            deps |= fresh
            todo += fresh
        own = [path for path in t.paths if owner[path] == module]
        for name in reg.modules[module].check:
            item = out.setdefault(name, Target())
            item.own.update(own)
            item.inputs.update(own, (path for path in t.paths if owner[path] in deps or path in REGISTRY_FILES))
            item.modules.add(module)
    for name in t.every:  # a whole-tree goal: any change reruns it; no path narrows it (own stays empty)
        out.setdefault(name, Target()).inputs.update(t.paths)
    for where, name, globs in t.goals:  # a full-tier goal: the paths its globs match (they stay their rows' own: no first-match here)
        item = out.setdefault(name, Target())
        for glob in globs:
            segs = glob_segs(glob)
            found = [path for path in t.paths if glob_match(segs, path)]
            if not found:
                raise Stop(3, f"{TAG} {where}: @goal {name} {glob}: no tracked path matches",
                           "next: fix the glob, or move the goal back to CHECK_FULL (it then runs every time)")
            item.inputs.update(found)
    return out, unmapped

NODE_PATH = re.compile(r"\.(?:[cm]?[jt]sx?|vue)\Z|(?:\A|/)(?:package\.json|tsconfig[^/]*\.json|package-lock\.json|pnpm-lock\.yaml)\Z")

def node_deps():
    """scripts/kit/deps.py (the node install settler of the stack modules) loaded by path; None where the project has none."""
    return load_beside("deps.py", "kit_deps")

def settle_node(todo, targets: dict[str, Target], t: Tree) -> None:
    """The one place a node goal's install is decided: before any target starts, `deps.ensure` settles the install dir (the nearest
    dir at or above the path with a tracked package-lock.json or pnpm-lock.yaml) of each node source or manifest among the inputs of
    the targets to run, so a typecheck, a lint and a vitest set all find node_modules at the lockfile's key and none installs under
    another (a first run after an update reinstalls once, here). A key that already matches is `reused`; a dir with no lockfile, a
    run with no node input and a project with no deps.py settle nothing. A failed install is red (exit 1) and starts no target."""
    deps = node_deps()
    if deps is None:
        return
    locks = set(deps.LOCKS)
    dirs = {os.path.dirname(path) or "." for path in t.paths if os.path.basename(path) in locks and "node_modules/" not in "/" + path}
    need: set[str] = set()
    for name in todo:
        for path in targets[name].inputs:
            if not NODE_PATH.search(path):
                continue
            here = os.path.dirname(path) or "."
            while here not in dirs and here != ".":
                here = os.path.dirname(here) or "."
            if here in dirs:
                need.add(here)
    if not need:
        return
    try:
        repo = deps.Repo()
        for folder in sorted(need):
            deps.ensure(folder, repo=repo)
    except deps.Fail as fail:
        raise Stop(1, f"{TAG} node install failed, no target started", str(fail))

def hidden_by(t: Tree, rows_: list[Row], name: str) -> tuple[str, str] | None:
    """FB-1208: (pack, why) of a target rows name that the plan holds not: an earlier row takes its paths, or no path matches
    them; None when no row names it."""
    own = [row for row in rows_ if name in row.targets]
    if not own:
        return None
    pack = Path(own[0].where.rsplit(":", 1)[0]).stem
    for path in t.paths:
        if any(glob_match(row.segs, path) for row in own):
            row = first_row(rows_, path)
            return pack, f"{row.where} {row.glob} {' '.join(row.targets) or '-'} maps its paths first"
    return pack, "no path of the tree matches its rows"

def target_env(item: Target, name: str, tier: str) -> dict[str, str]:
    """A running target's KIT_CHECK_PATHS, KIT_COVER_BASE (none on a sweep) and KIT_CHECK_MODULES; never the ambient ones."""
    env = {key: value for key, value in os.environ.items() if key not in TARGET_ENV}
    base = None if tier == "sweep" else base_tree(name)
    if base is not None:
        env["KIT_COVER_BASE"] = base
        changed = set(nul_list("diff", "--name-only", "-z", "--no-renames", base, "--")) | tree().untracked
        paths = changed & item.inputs
        if paths and paths <= item.own:
            env["KIT_CHECK_PATHS"] = "\n".join(sorted(paths))
    if item.modules:
        env["KIT_CHECK_MODULES"] = " ".join(sorted(item.modules))
    return env

def kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM to the group `proc` leads, GRACE seconds, SIGKILL; a group already gone is fine (macOS: EPERM, a zombie)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(GRACE)
        except subprocess.TimeoutExpired:
            pass
        os.killpg(proc.pid, signal.SIGKILL)  # the leader gone or not: the rest of its group goes too
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()

def run_make(argv: list[str], env: dict[str, str], timeout: float | None, log: Path | None, stop=None) -> int | None:
    """One target in its own process group, output to `log`: its exit, or None when the clock or `stop` killed it."""
    end = None if timeout is None else time.monotonic() + timeout
    with open(log or os.devnull, "wb") as sink:
        try:
            proc = subprocess.Popen(argv, env=env, stdout=sink, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            raise Stop(2, f"{TAG} cannot run {argv[0]}: {exc}")
        try:
            while True:
                try:
                    return proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    if (stop is not None and stop.is_set()) or (end is not None and time.monotonic() >= end):
                        kill_group(proc)
                        return None
        except BaseException:
            kill_group(proc)
            raise

RUN = run_make

class Jobs:
    """make's jobserver, joined as a client (make manual 13.1.1): the `-jN` and fifo of MAKEFLAGS. One target runs in
    kit-select's own slot; each further one takes a byte of the fifo and the same byte is written back when it ends."""
    def __init__(self, flags: str) -> None:
        found = re.findall(r"(?:^|\s)-j(\d*)(?=\s|$)", flags)
        self.width = (int(found[-1]) if found[-1] else 0) if found else 1  # 0: `-j` with no number
        fifo = re.findall(r"--jobserver-auth=fifo:(\S+)", flags)
        self.fd = None
        if fifo and self.width != 1:
            try:
                self.fd = os.open(fifo[-1], os.O_RDWR | os.O_NONBLOCK)
            except OSError:
                self.fd = None
        if self.fd is None and self.width != 1:
            say(f"{TAG} no jobserver for this recipe: targets run one at a time")

    def take(self, wait: float) -> bytes | None:
        """One token, or None when none came within `wait` seconds."""
        if self.fd is None or not select.select([self.fd], [], [], max(0.0, wait))[0]:
            return None
        try:
            return os.read(self.fd, 1) or None
        except BlockingIOError:  # another client of the jobserver read it first
            return None

    def give(self, token: bytes | None) -> None:
        if token is not None and self.fd is not None:
            os.write(self.fd, token)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)

def clock(tier: str) -> tuple[str, float]:
    """(the clock's name, its seconds): the environment, then .devkit/config.env, else the default."""
    key, default = CLOCKS[tier]
    raw = os.environ.get(key, "").strip() or config_value(Path.cwd(), key) or f"{default:g}"
    if not re.fullmatch(r"\d+(\.\d+)?", raw) or float(raw) <= 0:
        raise Stop(2, f"{TAG} {key}={raw}: expected a positive number of seconds")
    return key, float(raw)

def make_cmd() -> list[str]:
    return shlex.split(os.environ.get("KIT_MAKE", "") or "make")

def run_all(targets: dict[str, Target], todo: dict[str, str], tier: str, run: str, began: float, classes, cover: int = 0,
            parts: dict[str, dict] | None = None) -> tuple:
    """Run `todo` {target: digest} under the tier's clock and make's jobserver, a target row each: (ran, red, killed, spent).
    A red `cover` (coverage-config) opens the red list and starts no target. Static starts first and every static ended green
    before light and unclassed start, in that order as slots free; heavy starts when they all ended green, one at a time, and
    stops at its first red; `@units` sets never overlap. Light: nothing starts after a red and docker is unreachable; full and
    sweep run static, light and unclassed past a red. `parts` {target: digest_parts} go into each target's row."""
    key, limit = clock(tier)
    deadline, sets, named = began + limit, tree().sets, tree().static

    def class_of(name: str) -> str:
        return "static" if is_static(name, named) else target_class(name, *classes)
    groups: dict[str, list[str]] = {name: [] for name in CLASS_ORDER}
    for name in todo:
        groups[class_of(name)].append(name)
    if re.search(r"(?:^|\s)--shuffle=reverse(?:\s|$)", os.environ.get("MAKEFLAGS", "")):
        for names in groups.values():
            names.reverse()
    scratch = None if store() else tempfile.TemporaryDirectory(prefix="kit-select-")
    logs = store().parent / "logs" if store() else Path(scratch.name)
    logs.mkdir(parents=True, exist_ok=True)
    ran, spent, wentred, killed, late = [], {}, {name: [] for name in CLASS_ORDER}, [], []
    red, exits = (["coverage-config"], {"coverage-config": cover}) if cover else ([], {})
    statics, pending, heavy = list(groups["static"]), groups["light"] + groups["unclassed"], list(groups["heavy"])
    running: dict[str, threading.Thread] = {}
    ended: queue.Queue = queue.Queue()
    stop, caught, jobs = threading.Event(), [], Jobs(os.environ.get("MAKEFLAGS", ""))

    def work(name: str, env: dict, log: Path, token: bytes | None, start: float) -> None:
        out = (None, None)
        try:
            out = (RUN([*make_cmd(), name], env, deadline - start, log, stop=stop) if deadline > start else None, None)
        except BaseException as exc:  # handed to the main thread, which stops the rest and raises it
            out = (None, exc)
        finally:
            try:
                ended.put((name, *out, round(CLOCK() - start, 3)))  # before the token: a token taken finds this result
            finally:
                jobs.give(token)

    def begin(name: str, token: bytes | None) -> None:
        log = logs / f"{run}-{re.sub(r'[^A-Za-z0-9._-]', '_', name)}.log"
        env = target_env(targets[name], name, tier)
        if tier == "light":
            env["DOCKER_HOST"] = units().FENCE  # check never starts docker: a target that calls it is red
            env["KIT_TIER"] = "light"  # FB-1346: a set's own `KIT_TIER ?= full` (asked by name) yields to a light ask
        running[name] = threading.Thread(target=work, args=(name, env, log, token, CLOCK()), daemon=True)
        running[name].start()

    def finish(name: str, code: int | None, exc: BaseException | None, wall_s: float) -> None:
        running.pop(name).join()
        if exc is not None:
            stop.set()
            raise exc
        if caught:  # a signal: the killed targets prove nothing and write no row
            return
        log = logs / f"{run}-{re.sub(r'[^A-Za-z0-9._-]', '_', name)}.log"
        spent[name], exits[name] = wall_s, code
        ran.append(name)
        append({"run": run, "ts": utc_now().isoformat(timespec="seconds"), "target": name, "digest": todo[name],
                "exit": code, "wall_s": wall_s, "free": tier == "sweep", "log": None if scratch else str(log),
                "tier": "light" if tier == "light" else "full", **({"parts": parts[name]} if parts and name in parts else {})})
        text = read(log)
        if text:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
        say(f"{TAG} ran {name} {'killed' if code is None else code} {wall_s:g}")
        if code and tier == "light" and units().FENCE_MARK in text and name not in sets:  # a set tiers its units itself: no list word moves one
            say(f"next: devkit update --apply --data docker_targets=<the current list>,{name}"
                " (never edit the answers file by hand: copier then renders nothing)", err=True)
        if code is None:
            stop.set()  # the clock ran out: every running target is killed, nothing more starts
            killed.append(name)
            red.append(name)
        elif code != 0:
            klass = class_of(name)
            red.append(name)
            wentred[klass].append(name)
            say(f"{TAG} red {name} (exit {code})", err=True)
            if klass == "heavy" and heavy:
                say(f"{TAG} stopped before heavy {' '.join(heavy)}: heavy red {name}", err=True)

    def free(names: list[str]) -> str | None:
        return next((n for n in names if n not in sets or not any(other in sets for other in running)), None)

    def ready() -> str | None:
        if stop.is_set() or cover or (tier == "light" and red):  # FB-1376: the floors red starts nothing, a light red nothing more
            return None
        if statics:
            name = free(statics)
        elif wentred["static"] or any(n in running for n in groups["static"]):  # every test target waits on a green static class
            name = None
        else:
            name = free(pending)
            if name is None and not (pending or running or any(wentred.values())):
                name = heavy[0] if heavy else None
        if name is not None and CLOCK() >= deadline:  # the clock ran out before it started: not killed, and red
            stop.set()
            late.extend(statics + pending + heavy)
            red.extend(late)
            return None
        return name

    def on_signal(signum: int, _frame) -> None:
        caught.append(signum)
        stop.set()
    main_thread = threading.current_thread() is threading.main_thread()
    before = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGTERM, signal.SIGINT)} if main_thread else {}
    try:
        while True:
            while not ended.empty():
                finish(*ended.get())
            name = ready()
            if name is None and not running:
                break
            token = None
            if name is not None and running:
                token = jobs.take(max(0.0, min(0.05, deadline - CLOCK())))
                if token is not None and not ended.empty():  # a target ended meanwhile: read its result first
                    jobs.give(token)
                    continue
                name = name if token is not None else None
            if name is None:
                try:
                    finish(*ended.get(timeout=0.05))
                except queue.Empty:
                    pass
                continue
            next(names for names in (statics, pending, heavy) if name in names).remove(name)
            begin(name, token)
    finally:
        if running:
            stop.set()
            for thread in list(running.values()):
                thread.join()
        for sig, handler in before.items():
            signal.signal(sig, handler)
        jobs.close()
        if scratch:
            scratch.cleanup()
    if caught:
        name = signal.Signals(caught[0]).name
        raise Stop(128 + caught[0], f"{TAG} stopped by {name}: nothing more starts and no row is written")
    if killed or late:
        slow = ", ".join(f"{n} {s:g} s" for n, s in sorted(spent.items(), key=lambda item: -item[1])[:3])
        parts = [f"killed {' '.join(killed)}" if killed else "", f"not started {' '.join(late)}" if late else "", f"slowest {slow}" if slow else ""]
        say(f"{TAG} clock {key}={limit:g} s ran out: " + "; ".join(p for p in parts if p), err=True)
    else:
        held = pending + heavy if wentred["static"] else []  # FB-1376: a static red starts no test target
        if held:
            say(f"{TAG} stopped before tests {' '.join(held)}: static red {' '.join(wentred['static'])}", err=True)
        rest = [n for n in statics + pending + heavy if n not in held]
        if red and rest and (tier == "light" or cover):  # the light tier (or a floors red) starts nothing after a red
            say(f"{TAG} stopped after red {red[0]}: not started {' '.join(rest)}", err=True)
        elif heavy and not held and (wentred["light"] or wentred["unclassed"]):  # a light or unclassed red holds heavy (FB-889)
            say(f"{TAG} stopped before heavy {' '.join(heavy)}: " + ", ".join(f"{k} red {' '.join(wentred[k])}" for k in CLASS_ORDER if wentred[k]), err=True)
    if red:  # every red run ends on one line of every red target in the order they ended (FB-1142, FB-1187)
        mark = {n: "not started" if n in late else "killed" if exits[n] is None else f"exit {exits[n]}" for n in red}
        say(f"{TAG} red {len(red)}: " + ", ".join(f"{n} ({mark[n]})" for n in red), err=True)
    return ran, red, bool(killed or late), spent

def make_age(pid: str) -> int:
    """make's wall time so far in whole seconds (ps etime, `[[dd-]hh:]mm:ss`)."""
    proc = subprocess.run(["ps", "-o", "etime=", "-p", pid], capture_output=True, text=True)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"make pid {pid} is not in the process table")
    days, _, rest = proc.stdout.strip().rpartition("-")
    seconds = sum(int(part) * 60 ** at for at, part in enumerate(reversed(rest.split(":"))))
    return seconds + (int(days) * 86400 if days else 0)

def wall(began: float) -> float:
    """The run's wall seconds: the age of make (KIT_MAKE_PID), else of this run."""
    pid = os.environ.get("KIT_MAKE_PID", "").strip()
    try:
        return float(make_age(pid)) if pid.isdigit() else round(CLOCK() - began, 3)
    except (RuntimeError, ValueError, OSError):
        return round(CLOCK() - began, 3)

def listed(prefix: str, paths: list[str], err: bool) -> None:
    for path in paths[:CAP]:
        say(f"{TAG} {prefix} {path}", err=err)
    if len(paths) > CAP:
        say(f"{TAG} +{len(paths) - CAP} more", err=err)

def unmeasured() -> set[str]:
    """FB-1212: the `@units` targets of the stacks (a map's stem) whose coverage measure here is not of this tree (cover-gate.py)."""
    cover = load_beside("cover-gate.py", "kit_cover_gate")
    here = (git_try("write-tree") or "") if tree().clean else ""  # a dirty tree: no measure is of it
    stacks = set(cover.unmeasured(here)) if cover is not None else set()
    return {name for path in tree().maps if path.stem in stacks for name in units().directives([read(path)])[0]}

def cover_config() -> int:
    """The floors files (cover-gate.py `config`, skipped when absent) against the newest green run's tree: 0 or 1."""
    try:
        cover = load_beside("cover-gate.py", "kit_cover_gate")
        code = cover.run_config(base_tree()) if cover is not None else 0
    except Exception as exc:  # a broken script is red, never a silent pass
        say(f"{TAG} cover-gate.py: {exc}", err=True)
        code = 1
    if code:
        say(f"{TAG} red coverage-config (exit {code})", err=True)
    return code

def explain(paths: list[str], maps: list[str]) -> int:
    """`--explain`: for each path its map line, the row's targets (tier, class, `hit` or `runs`); runs nothing, writes no row.
    A path's targets are the plan's own: its row's, then its module's checks. 0 when every path has a row or a module check
    (a `-` row prints `no targets`), 1 when one has neither."""
    root = Path(git_out("rev-parse", "--show-toplevel")).resolve()
    explicit = [Path(m).resolve() for m in maps]
    t = tree(root, map_files(root, explicit))
    map_rows, reg = load_rows(root, explicit), load_registry(root, explicit, t.paths)
    mapped, _unmapped = plan(t, map_rows, reg)
    classes, code = class_lists(root), 0
    for path in paths:
        key = path.removeprefix("./")
        row = first_row(map_rows, key)
        names = list(row.targets) if row else []
        names += [name for name, item in mapped.items() if item.modules and key in item.own and name not in names]
        if not row and not names:
            say(f"{TAG} explain {path}: no row")
            code = 1
            continue
        say(f"{TAG} explain {path}: {f'{row.where} {row.glob}' if row else f'module {reg.of(key)}'} {' '.join(names) or 'no targets'}")
        for name in names:
            tier = "set" if name in t.sets else target_tier(name, classes)
            hit = green(digest(name, mapped[name].inputs if name in mapped else []), "full" if tier == "slow" else "light")
            say(f"{TAG}   {name} {tier} {target_class(name, *classes)} {'hit' if hit else 'runs'}")
    return code

def ignore_artifacts(root: Path) -> None:
    """FB-1322: `.artifacts/` ignores itself in the tree this run is in (a worktree has no cache-trim stamp to write it):
    `*` in `.artifacts/.gitignore`, never over an existing file; a write error is one stderr line."""
    path = root / ".artifacts" / ".gitignore"
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("*\n", encoding="utf-8")
    except OSError as exc:
        say(f"warn: {path} not written: {exc}", err=True)

def execute(args: argparse.Namespace) -> int:
    if args.explain:
        return explain(args.explain, args.map)
    began = CLOCK()
    tier = os.environ.get("KIT_TIER", "").strip() or "light"
    if tier not in CLOCKS:
        raise Stop(2, f"{TAG} KIT_TIER={tier}: expected light, full or sweep")
    if args.only and tier == "light":
        tier = "full"  # `--only` asks what check-full asks, of the named targets
    if tier != "light" and not args.only and not any(word in FULL_GOALS for word in os.environ.get("KIT_GOALS", "").split()):
        raise Stop(3, f"{TAG} {REFUSE_FULL}")
    root = Path(git_out("rev-parse", "--show-toplevel")).resolve()
    os.chdir(str(root))
    ignore_artifacts(root)
    explicit = [Path(m).resolve() for m in args.map]
    strict =args.strict or project_has_tiers(root)
    tier = tier if strict else "light"  # not strict: a full ask runs the light tier, never a full run
    clock(tier)  # a bad clock value stops the run before anything runs
    t = tree(root, map_files(root, explicit))
    map_rows = load_rows(root, explicit)
    targets, unmapped = plan(t, map_rows, load_registry(root, explicit, t.paths))
    tracked = [path for path in unmapped if path not in t.untracked]
    if strict:
        if tracked:
            listed("unmapped", tracked, True)
            raise Stop(3, "next: add a row to config/check-map")
    if tier != "light" and not t.paths:
        raise Stop(3, f"{TAG} full tier selected no map target",
                   "next: add a row to config/check-map that a tracked path matches (an unborn or empty tree has none)")
    classes = class_lists(root)
    hidden = {name: why for name in args.only if name not in targets and (why := hidden_by(t, map_rows, name))}
    if missing := [name for name in args.only if name not in targets and name not in hidden]:
        raise Stop(2, f"{TAG} --only {missing[0]}: not a target of the map")
    for name, (pack, why) in hidden.items():
        say(f"{TAG} skipped {name} (pack {pack}): {why}")
    todo, reused, left, stale, parts = {}, [], [], unmeasured() if tier == "full" else set(), {}
    for name in [name for name in args.only if name not in hidden] if args.only else targets:
        parts[name] = digest_parts(name, targets[name].inputs)
        dig = key_of(parts[name])
        hit = None if tier == "sweep" or name in stale else green(dig, "light" if tier == "light" else "full")
        if hit is None:
            todo[name] = dig
        else:
            reused.append(name)
            say(f"{TAG} reused {name} green {hit.get('ts')}")
    goals = {name for _where, name, _globs in t.goals}
    if tier == "light":  # slow targets (needs or declared) and `@goal` goals wait for check-full; sets (@units) tier inside
        left = [name for name in todo if name not in t.sets and (name in goals or target_tier(name, classes) == "slow")]
        todo = {name: dig for name, dig in todo.items() if name not in left}
        for name in left:
            say(f"{TAG} left for check-full: {name} ({left_way_out(name, name in goals, classes)})")
    flags = os.environ.get("MAKEFLAGS", "")
    if "n" in (flags.split()[0] if flags.split() and not flags.startswith((" ", "-")) else ""):  # `make -n` runs a `+` line
        say(f"{TAG} -n: would run {' '.join(todo) or 'nothing'}")
        return 0
    settle_node(todo, targets, t)  # before the first target: a typecheck must not run against a node_modules the vitest set reinstalls
    cover = cover_config()
    run = f"{utc_now():%Y%m%dT%H%M%SZ}-{os.getpid()}"
    ran, red, killed, spent = run_all(targets, todo, tier, run, began, classes, cover, parts)
    code, total = 1 if red else 0, wall(began)
    if tier == "light" and total > LIGHT_BUDGET_S:
        slowest = sorted(spent.items(), key=lambda item: -item[1])[:3]
        say(f"{TAG} note: light took {total:.0f} s, over its {LIGHT_BUDGET_S} s budget; slowest "
            + ", ".join(f"{name} {secs:g} s" for name, secs in slowest)
            + "; declare what belongs after the merge slow (KIT_HEAVY_TARGETS, a unit's tier marker)")
    append({"run": run, "ts": utc_now().isoformat(timespec="seconds"), "tier": tier, "scope": "units",  # FB-1323: `exit` is of the units only
            "tree": git_try("write-tree") if t.clean else None, "exit": code, "wall_s": total, "killed": killed,
            "ran": ran, "reused": reused})
    if not strict:
        listed("not checked", unmapped, False)
        say(f"warn: no gate tiers yet; CHANGELOG {HAND_STEP_VERSION} hand step")
    done = " ".join(ran) or ("nothing (reused)" if reused else "nothing")
    say(f"{TAG} {tier} · ran {done} · reused {len(reused)} · left {len(left)}")
    return code

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="check-select.py", description="Run the map targets not green on this content.")
    parser.add_argument("--map", action="append", default=[], metavar="FILE", help="a map file (repeatable; replaces the list)")
    parser.add_argument("--trunk", default="", help=argparse.SUPPRESS)  # an old caller's flag: no diff base is read
    parser.add_argument("--strict", action="store_true", help="strict without reading the Makefile")
    parser.add_argument("--only", nargs="+", default=[], metavar="TARGET", help="run just these map targets, as check-full does")
    parser.add_argument("--explain", nargs="+", default=[], metavar="PATH", help="print the map line and targets of each path; run nothing")
    args = parser.parse_args(argv)
    try:
        return execute(args)
    except Stop as stop:
        for line in stop.lines:
            say(line, err=True)
        return stop.code

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
