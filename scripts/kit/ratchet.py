#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""ratchet: the one judge of every committed baseline (code-quality RATCHET; standards/ratchet.md). A repo records how bad each
place is today in `config/*.ceiling`; a change may keep or lower a line, never raise it unseen. Stdlib only, python3 >= 3.9, no
import from devkit (unit-shaped); run as `python3 scripts/kit/ratchet.py <verb>`.

    check  --tag T --file F [--measure M] [--places P...] [--bound M=N]... [--advisory[=TEXT]] [--allow-missing] [--no-base]
    base   --tag T --file F... [--bound M=N]...        the base check alone, per file, whatever rows a producer feeds
    record --file F [--tag T] [--measure M] [--new-only] [--bound M=N]...
    lower  --file F [--tag T] [--measure M]
    rank   [--file F...] [--json] [--bound M=N]...      the keys worst first; no --file: every present file of config/*.ceiling
    status [--root DIR]                                 the adoption verdict (reads only `new` measures)

Rows (stdin of check, record, lower): `<place>\\t<measure>\\t<amount>\\t<text>`; a three-field row `<place>\\t<measure>\\t<text>` is amount
1. A row is folded by its measure's fold (`dir`: keyed by its file's directory; none: by the place as given), so one run mixes folds.
Baseline: lines `<place> <measure> <max>`, or `<place> <max>` for the two-field measures of a file (entry-lines, pkg-lines in
config/go-shape.ceiling, or the one `--measure` names); `#` starts a comment; a line may end `# raise: <why>`; one header line
`# measures: <id>... [# raise: <why>]` names the measures recorded (none: the file row's `joined` ones). A place is a clean
repo-relative path (`.` the root); `--places` takes places too: `<dir>` is that key, `<dir>/...` every key at or below it, `./...` every key.
Verdict: a key over its max, or an unlisted key over its bound (a bounded measure) or over 0 (a count measure), is a finding; a max
above the amount says `lower it to <n>`; a listed key with no row is `lower it to 0` (inside `--places`); `typecheck` is never baselined.
A `new` measure the file records not is advisory (its findings print, exit 0). The base is KIT_RATCHET_BASE, else `git merge-base HEAD
main` (the only trunk, R-338): a line raised over it passes only with `# raise: <why>` written in the same change, and a measure
the base records and the head drops is a finding unless the header carries a new `# raise: <why>`. An unlisted bounded key at or
above KIT_QUALITY_WARN_PCT (default 80) percent of its bound prints a warning.
Exit: 0 green or advisory, 1 a finding, 2 usage."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

# ---- the measure table (contract C-3): the one home of each measure's rule id, unit, bound kind and fold -----------------------


@dataclass(frozen=True)
class Measure:
    rule: "str | None"  # a `### <id>` heading of `std`; None while the standard has none (no suffix is printed then)
    std: "str | None"
    unit: str
    bounded: bool  # bounded: a key may be up to its bound; count: a key is 0 unless listed
    fold: str  # "dir": a row is keyed by its file's directory; "none": by its place as given
    noun: str = "key"
    env: "str | None" = None  # the knob (environment, then .devkit/config.env) and default of a bound the judge reads itself
    default: "int | None" = None


CODE_SHAPE = "code-shape.md"
MEASURES = {
    "entry-lines": Measure("composition-root", CODE_SHAPE, "lines", True, "none", "package", "KIT_GO_ENTRY_LINES", 300),
    "pkg-lines": Measure("size-budget", CODE_SHAPE, "lines", True, "none", "package", "KIT_GO_PKG_LINES", 2000),
    "file-lines": Measure("size-budget", CODE_SHAPE, "lines", True, "none", "file"),
    "func-lines": Measure(None, None, "lines", True, "none", "function"),
    "package-names": Measure("package-names", CODE_SHAPE, "names", False, "none", "package"),
    "dup": Measure(None, None, "duplicates", False, "none"),
    "dupl": Measure("no-duplication", CODE_SHAPE, "findings", False, "dir"),
    "funlen": Measure("small-functions", CODE_SHAPE, "findings", False, "dir"),
    "ruff": Measure(None, None, "findings", False, "dir"),
}
for _name in ("wrapcheck", "errorlint", "govet", "nolintlint"):  # the four baseline linters: a finding names #lint-clean
    MEASURES[_name] = Measure("lint-clean", CODE_SHAPE, "findings", False, "dir")
for _name in ("typecheck", "nolint", "sleep", "count"):
    MEASURES[_name] = Measure(None, None, "findings", False, "dir")
UNKNOWN = Measure(None, None, "findings", False, "dir")  # a linter a project adds: a count measure, folded by directory, always enforced
NEVER_BASELINED = "typecheck"
TRUNK = "main"  # the only trunk (R-338): the base is the merge-base with it
GO_NEXT = "make kit-go-baseline"
QUALITY_NEXT = "make quality-record"
ADOPT = "standards/ratchet.md#adopt"
DEFAULT_WANT = "`<place> <measure> <max>`"


@dataclass(frozen=True)
class FileRow:
    joined: tuple  # measures the file has recorded when it has no header
    new: tuple  # measures that join advisory: enforced only once the header names them
    next: str  # the command that records the file
    when: "str | None"  # a path whose presence makes the file expected (status), or None
    two: tuple = ()  # measures a two-field line `<place> <max>` may mean, in the order tried
    want: str = DEFAULT_WANT  # the grammar a malformed line is told


FILES = {
    "config/go-shape.ceiling": FileRow(("entry-lines", "pkg-lines"), ("file-lines", "package-names"), GO_NEXT, "scripts/kit/go-shape.sh",
                                       ("entry-lines", "pkg-lines"), "`<pkg> <max lines>`"),
    "config/go-lint.ceiling": FileRow(("wrapcheck", "errorlint", "govet", "nolintlint", "typecheck"), ("funlen", "dupl"), GO_NEXT,
                                      "scripts/kit/go-shape.sh", (), "`<pkg> <check> <max>`"),
    "config/go-grep.ceiling": FileRow(("nolint", "sleep", "count"), (), GO_NEXT, "scripts/kit/go-shape.sh", (), "`<pkg> <check> <max>`"),
    "config/quality.ceiling": FileRow((), ("pkg-lines", "file-lines", "func-lines", "package-names", "ruff"), QUALITY_NEXT, None),
    "config/quality-full.ceiling": FileRow((), ("dup",), QUALITY_NEXT, None),
}
NO_FILE = FileRow((), (), GO_NEXT, None)
RANK_BOUNDS = {"file-lines": 800, "func-lines": 80}  # the assumed bounds of standards/ratchet.md a bare `rank` reads where a measure has none


def present_files(host: "Host", root: str = ".") -> list:
    """The ceiling files of FILES that exist under root, in name order: the one discovery of `status` and a bare `rank`."""
    paths = (os.path.normpath(os.path.join(root, file)) for file in sorted(FILES))
    return [path for path in paths if host.read(path) is not None]


def measure_of(name: str) -> Measure:
    return MEASURES.get(name, UNKNOWN)


def norm_place(place: str) -> str:
    place = place.strip()
    while place.startswith("./"):
        place = place[2:]
    place = place.rstrip("/")
    return "." if place in ("", ".") else place


def file_row(path: str) -> FileRow:
    rel = norm_place(path)
    for key, row in FILES.items():
        if rel == key or rel.endswith("/" + key):
            return row
    return NO_FILE


def suffix(mm: Measure) -> str:
    return f" (#{mm.rule}, standards/{mm.std})" if mm.rule else ""


# ---- the baseline grammar (contract C-1): one parser, loaded by path by the board -------------------------------------------

HEADER_RE = re.compile(r"^\s*#\s*measures:(.*)$")
RAISE_RE = re.compile(r"#\s*raise:\s*(\S.*?)\s*$")
ARCHIVE = "docs/features/archive"  # FB-1385: never measured, so a line naming it is ignored


@dataclass
class Entry:
    place: str
    measure: "str | None"
    max: int
    why: "str | None"
    line: int


@dataclass
class Baseline:
    measures: "list | None" = None  # the header's measures; None: no header
    header_why: "str | None" = None
    header_line: "int | None" = None
    entries: dict = field(default_factory=dict)  # (place, measure or None) -> Entry
    bad: list = field(default_factory=list)  # (line number, text) of each malformed line


def parse_baseline(text: str, measure: "str | None" = None) -> Baseline:
    """Read a baseline file. A two-field line `<place> <max>` takes `measure` (None: the judge resolves it per place)."""
    out = Baseline()
    for no, raw in enumerate(text.splitlines(), 1):
        raw = raw.rstrip("\r")
        head = HEADER_RE.match(raw)
        if head:
            body, _, tail = head.group(1).partition("#")
            out.measures = body.split()
            out.header_line = no
            found = RAISE_RE.search("#" + tail) if tail else None
            out.header_why = found.group(1) if found else None
            continue
        body, hash_, tail = raw.partition("#")
        toks = body.split()
        if not toks:
            continue
        found = RAISE_RE.search("#" + tail) if hash_ else None
        why = found.group(1) if found else None
        if len(toks) == 2 and toks[1].isdigit():
            place, name, amount = toks[0], measure, toks[1]
        elif len(toks) == 3 and toks[2].isdigit():
            place, name, amount = toks[0], toks[1], toks[2]
        else:
            out.bad.append((no, raw))
            continue
        place = norm_place(place)
        if place == ARCHIVE or place.startswith(ARCHIVE + "/"):
            continue
        out.entries[(place, name)] = Entry(place, name, int(amount), why, no)
    return out


def recorded(base: Baseline, row: FileRow) -> set:
    """The measures a file has recorded: its header's, else its file row's joined ones (and any a line names)."""
    if base.measures is not None:
        return set(base.measures)
    return set(row.joined) | {m for (_, m) in base.entries if m}


def enforced(name: str, row: FileRow, have: set) -> bool:
    return name not in row.new or name in have


# ---- rows ----------------------------------------------------------------------------------------------------------------------


@dataclass
class Key:
    amount: int = 0
    texts: list = field(default_factory=list)


class Usage(Exception):
    """A usage error: exit 2."""


def fold_place(name: str, place: str) -> str:
    place = norm_place(place)
    if measure_of(name).fold != "dir":
        return place
    return place.rsplit("/", 1)[0] if "/" in place else "."


def read_rows(text: str) -> dict:
    """Stdin rows folded by their measure's fold: (place, measure) -> Key, the row texts in input order."""
    keys: dict = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 3)
        if len(parts) >= 4 and parts[2].isdigit():
            place, name, amount, body = parts[0], parts[1], int(parts[2]), parts[3]
        elif len(parts) >= 3:
            place, name, amount, body = parts[0], parts[1], 1, line.split("\t", 2)[2]
        else:
            raise Usage(f"a row is `<place>\\t<measure>\\t<amount>\\t<text>`: {line[:80]!r}")
        key = keys.setdefault((fold_place(name, place), name), Key())
        key.amount += amount
        if body:  # a producer that has no line to show (go-shape.sh's rows) leaves the text empty
            key.texts.append(body)
    return keys


GENERATED_RE = re.compile(r"^// Code generated .* DO NOT EDIT\.$")  # Go's marker (go/ast.IsGenerated, golangci-lint): nobody may hand-edit the file


def is_generated(text: "str | None") -> bool:
    """FB-1481: a Go source carries the marker on any line before its package clause (a license or doc comment may come first)."""
    inblock = False
    for line in (text or "").splitlines():
        line = line.strip()
        if inblock:
            inblock = "*/" not in line
        elif line.startswith("/*"):
            inblock = "*/" not in line
        elif GENERATED_RE.match(line):
            return True
        elif re.match(r"package\b", line):
            return False
    return False


def drop_generated(host: "Host", text: str) -> str:
    """FB-1481: the producer's rows without the generated Go files: the `file-lines` row of a `.go` place the marker names goes, and its
    lines come off the `entry-lines` / `pkg-lines` row of its directory, so no baseline records a file nobody may shrink. The one place that
    decides it; `rank` asks `is_generated` for the files an older baseline already lists."""
    rows = [line.split("\t", 3) for line in text.splitlines() if line.strip()]
    gone: dict = {}  # directory -> lines of its generated files
    kept = []
    for fields in rows:
        if len(fields) >= 3 and fields[1] == "file-lines" and fields[0].endswith(".go") and fields[2].isdigit() \
                and is_generated(host.read(norm_place(fields[0]))):
            where = norm_place(fields[0]).rpartition("/")[0] or "."
            gone[where] = gone.get(where, 0) + int(fields[2])
        else:
            kept.append(fields)
    if not gone:
        return text
    for fields in kept:
        if len(fields) >= 3 and fields[1] in ("entry-lines", "pkg-lines") and fields[2].isdigit():
            fields[2] = str(max(0, int(fields[2]) - gone.get(norm_place(fields[0]), 0)))
    return "".join("\t".join(fields) + "\n" for fields in kept)


def in_places(key: str, places: "list | None") -> bool:
    """Whether a key is inside a narrowed run's places: `<dir>` covers that key, `<dir>/...` every key at or below it."""
    if not places:
        return True
    for raw in places:
        place = norm_place(raw)
        if place == "...":
            return True
        if place.endswith("/..."):
            top = place[:-4]
            if top == "." or key == top or key.startswith(top + "/"):
                return True
        elif key == place:
            return True
    return False


# ---- the world: files, git and the environment (a test replaces it) -------------------------------------------------------------


class Host:
    def __init__(self, env: "dict | None" = None) -> None:
        self.env = dict(os.environ) if env is None else dict(env)

    def read(self, path: str) -> "str | None":
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None

    def write(self, path: str, text: str) -> None:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def git(self, *args: str) -> "str | None":
        """The stdout of `git <args>`, or None when git is missing or fails (the base is then none)."""
        try:
            proc = subprocess.run(["git", *args], capture_output=True, text=True, env=self.env, stdin=subprocess.DEVNULL)
        except OSError:
            return None
        return proc.stdout if proc.returncode == 0 else None

    def today(self) -> str:
        return datetime.date.today().isoformat()

    def knob(self, name: str) -> str:
        """A setting: the environment first, then .devkit/config.env (as go-shape.sh read its bounds); quotes stripped."""
        value = self.env.get(name, "")
        if value:
            return value
        text = self.read(".devkit/config.env") or ""
        for line in text.splitlines():
            if line.startswith(name + "="):
                return line[len(name) + 1:].strip().strip("\"'")
        return ""


def parse_bounds(items: "list | None") -> dict:
    out = {}
    for item in items or []:
        name, eq, value = item.partition("=")
        if not eq or not value.isdigit():
            raise Usage(f"--bound wants <measure>=<n>, got {item!r}")
        out[name] = int(value)
    return out


class Bounds:
    def __init__(self, host: Host, flags: dict) -> None:
        self.host, self.flags = host, flags

    def of(self, name: str) -> "int | None":
        if name in self.flags:
            return self.flags[name]
        mm = measure_of(name)
        if mm.env:
            value = self.host.knob(mm.env)
            if value.isdigit():
                return int(value)
        return mm.default

    def largest(self, names: "tuple | list") -> "int | None":
        known = [b for b in (self.of(n) for n in names) if b is not None]
        return max(known) if known else None


# ---- the base ------------------------------------------------------------------------------------------------------------------


def resolve_base(host: Host) -> "tuple[str | None, str]":
    """(sha, note): KIT_RATCHET_BASE when a caller sets it, else the merge-base of HEAD and the trunk."""
    explicit = host.env.get("KIT_RATCHET_BASE", "")
    if explicit:
        sha = host.git("rev-parse", "--verify", "-q", explicit + "^{commit}")
        return (sha.strip(), "") if sha and sha.strip() else (None, f" (KIT_RATCHET_BASE={explicit} is not a commit)")
    for ref in (f"refs/heads/{TRUNK}", f"refs/remotes/origin/{TRUNK}"):
        if host.git("rev-parse", "--verify", "-q", ref):
            sha = host.git("merge-base", "HEAD", ref)
            return (sha.strip(), "") if sha and sha.strip() else (None, "")
    return None, ""


def base_text(host: Host, base: str, path: str) -> "str | None":
    rel = os.path.relpath(path) if os.path.isabs(path) else norm_place(path)
    if rel.startswith(".."):
        return None
    return host.git("show", f"{base}:./{rel}")


@dataclass
class Verdict:
    info: list = field(default_factory=list)  # printed on stdout on every run: raises, warnings, `base: none`
    red: list = field(default_factory=list)  # finding lines (and the row texts they print)
    advisory: list = field(default_factory=list)
    bad: int = 0  # the number of finding lines in `red`


def base_check(host: Host, tag: str, file: str, head: "Baseline | None", bounds: Bounds, measure_at: dict,
               ref: "tuple | None" = None) -> Verdict:
    """The compare of a file with its text at the base (RATCHET item 5). `head` None: the file is gone. Never narrowed by places.
    `ref` is a resolved (sha, note), when the caller holds one."""
    out = Verdict()
    sha, note = ref if ref is not None else resolve_base(host)
    if sha is None:
        if head is not None:
            out.info.append(f"{tag}: base: none{note}")
        return out
    text = base_text(host, sha, file)
    if text is None:
        if head is not None:
            out.info.append(f"{tag}: base: none ({file})")
        return out
    row = file_row(file)
    old = parse_baseline(text)
    had = recorded(old, row)
    have = recorded(head, row) if head is not None else set()
    for name in sorted(had - have):
        if head is not None and head.header_why and head.header_why != old.header_why:
            out.info.append(f"{tag}: raise {name} unrecorded: {head.header_why}")
        else:
            out.red.append(f"{tag}: {name} unrecorded since the base{suffix(measure_of(name))}")
            out.bad += 1
    if head is None:
        return out
    for (place, name), entry in sorted(head.entries.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        label = name or measure_at.get(place) or ""
        if name is not None and name not in had:
            continue
        if name is None and row.two and not (set(row.two) & had):
            continue
        before = old.entries.get((place, name))
        if before is not None:
            floor = before.max
        else:  # new since the base: over its bound (a bounded measure) or over 0 (a count measure) is a raise
            if label and not measure_of(label).bounded:
                bound = 0
            else:
                bound = bounds.of(label) if label else bounds.largest(row.two)
            if bound is None:
                continue
            floor = bound
        if entry.max <= floor:
            continue
        label = label or (row.two[-1] if row.two else "")
        if entry.why and entry.why != (before.why if before else None):
            out.info.append(f"{tag}: raise {place} {label} {floor} -> {entry.max}: {entry.why}")
        else:
            out.red.append(f'{tag}: {place} {label} raised {floor} -> {entry.max} over the base with no "# raise: <why>"'
                           f"{suffix(measure_of(label))}")
            out.bad += 1
    return out


# ---- the judge -----------------------------------------------------------------------------------------------------------------


def resolve_listed(base: Baseline, keys: dict, twos: list) -> "tuple[dict, dict]":
    """The listed entries by (place, measure); a two-field line takes the measure of its place's row, else the last of `twos`.
    Also place -> the measure a two-field line resolved to."""
    at: dict = {}
    for place, name in keys:
        at.setdefault(place, []).append(name)
    listed: dict = {}
    resolved: dict = {}
    for (place, name), entry in base.entries.items():
        if name is not None:
            listed[(place, name)] = entry
    for (place, name), entry in base.entries.items():
        if name is None and twos:
            pick = next((m for m in twos if m in at.get(place, ())), twos[-1])
            listed.setdefault((place, pick), entry)
            resolved[place] = pick
    return listed, resolved


def warn_pct(host: Host, tag: str) -> int:
    value = host.knob("KIT_QUALITY_WARN_PCT")
    if not value:
        return 80
    if not value.isdigit() or not 1 <= int(value) <= 100:
        raise Usage(f"{tag}: KIT_QUALITY_WARN_PCT={value} is not a percent (1 to 100)")
    return int(value)


def judge(host: Host, a: argparse.Namespace, keys: dict, base: Baseline, twos: list, row: FileRow, bounds: Bounds) -> Verdict:
    tag, file = a.tag, a.file
    out = Verdict()
    have = recorded(base, row)
    pct = warn_pct(host, tag)
    listed, _ = resolve_listed(base, keys, twos)
    for no, _text in base.bad:
        out.red.append(f"{tag}: {file} line {no}: want {row.want}")
        out.bad += 1
    if base.entries and any(name is None for (_, name) in base.entries) and not twos:
        for (place, name), entry in base.entries.items():
            if name is None:
                out.red.append(f"{tag}: {file} line {entry.line}: want {row.want}")
                out.bad += 1
    notrec: dict = {}  # a `new` measure the file records not -> its finding lines
    for place, name in sorted(set(keys) | set(listed), key=lambda k: (k[0], k[1] or "")):
        if a.places and not in_places(place, a.places):
            continue
        mm = measure_of(name)
        entry = listed.get((place, name))
        key = keys.get((place, name), Key())
        n = key.amount
        lines: list = []
        if mm.bounded:
            if entry is not None:
                if n > entry.max:
                    lines = [f"{tag}: {place} {n} {mm.unit} > {entry.max}{suffix(mm)}"]
                elif entry.max > n:
                    lines = [f"{tag}: {place} ceiling {entry.max} > size {n}: lower it to {n}"
                             + (suffix(mm) or f" (edit {file}: {place} {name} {n})")]
            elif n:
                bound = bounds.of(name)
                if bound is None:
                    raise Usage(f"{tag}: no bound for {name}: pass --bound {name}=<n>")
                if n > bound:
                    lines = [f"{tag}: {place} {n} {mm.unit} > {bound}{suffix(mm)}"]
                elif bound > 0 and n * 100 >= pct * bound and enforced(name, row, have):
                    out.info.append(f"{tag}: warn {place} {n} of {bound} {mm.unit} ({n * 100 // bound}%): cut it before it grows, "
                                    f"standards/package-design.md{suffix(mm)}")
        else:
            limit = entry.max if entry is not None else 0
            if name == NEVER_BASELINED and n:
                lines = key.texts + [f"{tag}: {place} {name} {n}: a build error is never baselined; fix it"]
            elif n > limit:
                lines = key.texts + [f"{tag}: {place} {name} {n} > {limit}: a new finding; fix it (a raise is a hand edit of {file}){suffix(mm)}"]
            elif limit > n:
                lines = [f"{tag}: {place} {name} ceiling {limit} > count {n}: lower it to {n} (edit {file}: {place} {name} {n}){suffix(mm)}"]
        if not lines:
            continue
        if enforced(name, row, have):
            out.red.extend(lines)
            out.bad += 1
        else:
            notrec.setdefault(name, []).extend(lines)
    for name in sorted(notrec):
        out.advisory.extend(notrec[name])
        out.advisory.append(f"{tag}: advisory ({name} not recorded); next: {row.next} ({ADOPT})")
    return out


def judged_keys(a: argparse.Namespace, keys: dict, base: Baseline, twos: list, row: FileRow) -> "tuple[int, int, str]":
    """(keys judged, keys with rows, the noun) for the summary."""
    have = recorded(base, row)
    listed, _ = resolve_listed(base, keys, twos)
    seen = {k for k in set(keys) | set(listed) if (not a.places or in_places(k[0], a.places)) and enforced(k[1], row, have)}
    if row.two:  # a size file counts its packages: the file keys and the names it records too (MEASURES-GO) do not change the summary
        seen = {k for k in seen if measure_of(k[1]).noun == "package" and measure_of(k[1]).bounded}
    with_rows = [k for k in seen if k in keys]
    names = {k[1] for k in seen} or set(row.joined)
    bounded = bool(names) and all(measure_of(n).bounded for n in names)
    noun = measure_of(sorted(names)[0]).noun if bounded else "key"
    return len(seen), len(with_rows), noun if bounded else ""


def cmd_check(a: argparse.Namespace, host: Host, stdin: str, out: list, err: list) -> int:
    row = file_row(a.file)
    twos = list(row.two) + ([a.measure] if a.measure and a.measure not in row.two else [])
    bounds = Bounds(host, parse_bounds(a.bound))
    text = host.read(a.file)
    if text is None and not a.allow_missing:
        err.append(f"{a.tag}: {a.file} is missing")
        return 2
    base = parse_baseline(text or "")
    keys = read_rows(stdin)
    verdict = judge(host, a, keys, base, twos, row, bounds)
    if text is not None and not a.no_base:
        _, resolved = resolve_listed(base, keys, twos)
        extra = base_check(host, a.tag, a.file, base, bounds, resolved)
        verdict.info = extra.info + verdict.info
        verdict.red += extra.red
        verdict.bad += extra.bad
    nkeys, nrows, noun = judged_keys(a, keys, base, twos, row)
    summary_ok = f"{a.tag}: {nkeys} key(s) at their ceiling" if not noun else f"{a.tag}: {nrows} {noun}(s) within bounds"
    summary_red = f"{a.tag}: {verdict.bad} key(s) off the ceiling: red" if not noun else f"{a.tag}: {verdict.bad} finding(s) in {nrows} {noun}(s): red"
    out.extend(verdict.info)
    if verdict.bad and a.advisory is not None:
        out.extend(verdict.red)
        out.extend(verdict.advisory)
        out.append(f"{a.tag}: advisory (no {a.file}); {a.advisory or 'write it to enforce, ' + ADOPT}")
        return 0
    if verdict.bad:
        err.extend(verdict.red)
        out.extend(verdict.advisory)
        err.append(summary_red)
        return 1
    out.extend(verdict.advisory)
    out.append(summary_ok)
    return 0


def cmd_base(a: argparse.Namespace, host: Host, out: list, err: list) -> int:
    bounds = Bounds(host, parse_bounds(a.bound))
    ref = resolve_base(host)
    if ref[0] is None:
        out.append(f"{a.tag}: base: none{ref[1]}")
        return 0
    total = Verdict()
    checked = 0
    for file in a.file:
        text = host.read(file)
        head = parse_baseline(text) if text is not None else None
        if head is None and base_text(host, ref[0], file) is None:
            continue  # no file at the head and none at the base: nothing to compare
        checked += 1
        got = base_check(host, a.tag, file, head, bounds, {}, ref)
        total.info += got.info
        total.red += got.red
        total.bad += got.bad
    out.extend(total.info)
    if total.bad:
        err.extend(total.red)
        err.append(f"{a.tag}: {total.bad} finding(s) against the base: red")
        return 1
    out.append(f"{a.tag}: {checked} baseline file(s) at or below the base")
    return 0


# ---- the write verbs -----------------------------------------------------------------------------------------------------------


def line_for(place: str, name: str, amount: int, twos: list) -> str:
    return f"{place} {amount}" if name in twos else f"{place} {name} {amount}"


def recordable(keys: dict, bounds: Bounds, tag: str) -> dict:
    """The keys a record writes: a bounded key only above its bound, a count key (always above 0)."""
    out = {}
    for (place, name), key in sorted(keys.items()):
        if measure_of(name).bounded:
            bound = bounds.of(name)
            if bound is None:
                raise Usage(f"{tag}: no bound for {name}: pass --bound {name}=<n>")
            if key.amount <= bound:
                continue
        out[(place, name)] = key
    return out


def refuse_typecheck(a: argparse.Namespace, keys: dict, err: list) -> bool:
    bad = [(k, v) for k, v in sorted(keys.items()) if k[1] == NEVER_BASELINED]
    if not bad:
        return False
    for _, key in bad:
        err.extend(key.texts)
    err.append(f"{a.tag}: typecheck finding(s): a build error is never baselined; fix it, then write {a.file}")
    return True


def produced(row: FileRow, keys: dict) -> set:
    """The measures a record pass measured: the file row's `new` ones (the producer ran them all, a clean one at zero) and any a row names."""
    return set(row.new) | {k[1] for k in keys}


def cmd_record(a: argparse.Namespace, host: Host, stdin: str, out: list, err: list) -> int:
    row = file_row(a.file)
    twos = list(row.two) + ([a.measure] if a.measure and a.measure not in row.two else [])
    bounds = Bounds(host, parse_bounds(a.bound))
    keys = read_rows(stdin)
    if refuse_typecheck(a, keys, err):
        return 1
    existing = host.read(a.file)
    if existing is not None and not a.new_only:
        err.append(f"{a.tag}: {a.file} exists: lower or raise a line by hand")
        return 1
    todo = recordable(keys, bounds, a.tag)
    if existing is None:
        names = sorted(set(row.joined) | produced(row, keys))
        rev = (host.git("rev-parse", "--short", "HEAD") or "none").strip() or "none"
        tool = host.env.get("KIT_CEILING_TOOL") or a.tag
        body = [line_for(p, m, v.amount, twos) for (p, m), v in todo.items()]
        head = [f"# {a.tag} ceiling: written {host.today()} at {rev} by {tool}; a line is {row.want}.",
                "# A line only goes down: a fixed finding lowers its line (ratchet.py lower); a raise is a hand edit ending `# raise: <why>`. "
                + ADOPT,
                "# measures: " + " ".join(names)]
        host.write(a.file, "\n".join(head + body) + "\n")
        out.append(f"{a.tag}: wrote {a.file}: {sum(v.amount for v in todo.values())} finding(s) in {len(todo)} key(s)")
        return 0
    base = parse_baseline(existing)
    have = recorded(base, row)
    added = sorted(m for m in produced(row, keys) if m in row.new and m not in have)
    if not added:
        out.append(f"{a.tag}: {a.file}: nothing new to record")
        return 0
    lines = existing.splitlines()
    body = [line_for(p, m, v.amount, twos) for (p, m), v in todo.items() if m in added]
    names = (base.measures if base.measures is not None else sorted(set(row.joined) | {m for (_, m) in base.entries if m})) + added
    if base.header_line is not None:
        old = lines[base.header_line - 1]
        _, hash_, tail = old.partition("#")  # the header's own `# measures:` hash
        _, _, reason = tail.partition("#")
        lines[base.header_line - 1] = "# measures: " + " ".join(names) + ("  #" + reason if reason else "")
    else:
        at = 0
        while at < len(lines) and lines[at].lstrip().startswith("#"):
            at += 1
        lines.insert(at, "# measures: " + " ".join(names))
    host.write(a.file, "\n".join(lines + body) + "\n")
    out.append(f"{a.tag}: {a.file}: recorded {', '.join(added)}: {len(body)} key(s)")
    return 0


def replace_max(raw: str, amount: int) -> str:
    body, hash_, tail = raw.partition("#")
    last = list(re.finditer(r"\S+", body))[-1]
    return body[:last.start()] + str(amount) + body[last.end():] + hash_ + tail


def cmd_lower(a: argparse.Namespace, host: Host, stdin: str, out: list, err: list) -> int:
    row = file_row(a.file)
    twos = list(row.two) + ([a.measure] if a.measure and a.measure not in row.two else [])
    text = host.read(a.file)
    if text is None:
        err.append(f"{a.tag}: {a.file} is missing")
        return 2
    keys = read_rows(stdin)
    base = parse_baseline(text)
    have = recorded(base, row)
    listed, _ = resolve_listed(base, keys, twos)
    amount_of = {}
    for (place, name), entry in listed.items():
        amount_of[entry.line] = (place, name, keys.get((place, name), Key()).amount)
    lines = text.splitlines()
    lowered = 0
    for no, (place, name, amount) in sorted(amount_of.items()):
        entry = listed[(place, name)]
        if name == NEVER_BASELINED or not enforced(name, row, have) or entry.max <= amount:
            continue
        lines[no - 1] = replace_max(lines[no - 1], amount)
        out.append(f"{a.tag}: lowered {place} {name} {entry.max} -> {amount}")
        lowered += 1
    if lowered:
        host.write(a.file, "\n".join(lines) + "\n")
    out.append(f"{a.tag}: {lowered} line(s) lowered in {a.file}")
    return 0


def cmd_rank(a: argparse.Namespace, host: Host, out: list, err: list) -> int:
    bounds = Bounds(host, parse_bounds(a.bound))
    ranked = []
    for file in a.file or present_files(host):
        text = host.read(file)
        if text is None:
            continue
        row = file_row(file)
        for (place, name), entry in parse_baseline(text).entries.items():
            if place.endswith(".go") and is_generated(host.read(place)):  # FB-1481: a line an older baseline holds for a file nobody may shrink
                continue
            label = name or (row.two[-1] if row.two else "")
            bound = (bounds.of(label) or RANK_BOUNDS.get(label)) if measure_of(label).bounded else None
            score = (entry.max - bound) / bound if bound else float(entry.max)
            ranked.append({"file": file, "place": place, "measure": label, "max": entry.max, "bound": bound, "score": round(score, 4)})
    ranked.sort(key=lambda r: (-r["score"], r["file"], r["place"], r["measure"]))
    if a.json:
        out.append(json.dumps(ranked, indent=1))
        return 0
    for r in ranked:
        tail = f" (bound {r['bound']}, {r['score'] * 100:+.0f}%)" if r["bound"] else ""
        out.append(f"{r['file']} {r['place']} {r['measure']} {r['max']}{tail}")
    return 0


def cmd_status(a: argparse.Namespace, host: Host, out: list, err: list) -> int:
    root = a.root
    lines = []
    for file, row in sorted(FILES.items()):
        path = os.path.normpath(os.path.join(root, file))
        text = host.read(path)
        if text is None:
            if row.when and host.exists(os.path.normpath(os.path.join(root, row.when))):
                lines.append(f"{file} missing; next: {row.next}")
            continue
        have = recorded(parse_baseline(text), row)
        lines.extend(f"{name} not recorded in {file}; next: {row.next}" for name in row.new if name not in have)
    out.extend(lines)
    if lines:
        return 1
    out.append("ratchet: adoption complete")
    return 0


# ---- the command line ----------------------------------------------------------------------------------------------------------


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse's own exit is 2: usage
        raise Usage(message)


def build_parser() -> Parser:
    top = Parser(prog="ratchet.py", description=__doc__.split("\n")[0])
    sub = top.add_subparsers(dest="verb", parser_class=Parser)

    def bound(p: argparse.ArgumentParser) -> None:
        p.add_argument("--bound", action="append", metavar="MEASURE=N")

    p = sub.add_parser("check")
    p.add_argument("--tag", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--measure")
    p.add_argument("--places", nargs="+")
    p.add_argument("--advisory", nargs="?", const="", default=None)
    p.add_argument("--allow-missing", action="store_true")
    p.add_argument("--no-base", action="store_true")
    bound(p)
    p = sub.add_parser("base")
    p.add_argument("--tag", required=True)
    p.add_argument("--file", nargs="+", required=True)
    bound(p)
    p = sub.add_parser("record")
    p.add_argument("--tag", default="ratchet")
    p.add_argument("--file", required=True)
    p.add_argument("--measure")
    p.add_argument("--new-only", action="store_true")
    bound(p)
    p = sub.add_parser("lower")
    p.add_argument("--tag", default="ratchet")
    p.add_argument("--file", required=True)
    p.add_argument("--measure")
    p = sub.add_parser("rank")
    p.add_argument("--file", nargs="+")
    p.add_argument("--json", action="store_true")
    bound(p)
    p = sub.add_parser("status")
    p.add_argument("--root", default=".")
    return top


def main(argv: "list | None" = None, host: "Host | None" = None, stdin: "str | None" = None, stdout=None, stderr=None) -> int:
    out: list = []
    err: list = []
    try:
        a = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
        if not a.verb:
            raise Usage("a verb: check, base, record, lower, rank or status")
        host = host or Host()
        rows = ""
        if a.verb in ("check", "record", "lower"):
            rows = drop_generated(host, sys.stdin.read() if stdin is None else stdin)
        code = {"check": lambda: cmd_check(a, host, rows, out, err), "base": lambda: cmd_base(a, host, out, err),
                "record": lambda: cmd_record(a, host, rows, out, err), "lower": lambda: cmd_lower(a, host, rows, out, err),
                "rank": lambda: cmd_rank(a, host, out, err), "status": lambda: cmd_status(a, host, out, err)}[a.verb]()
    except Usage as exc:
        err.append(f"ratchet.py: {exc}")
        code = 2
    for stream, lines in ((stdout or sys.stdout, out), (stderr or sys.stderr, err)):
        if lines:
            stream.write("\n".join(lines) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
