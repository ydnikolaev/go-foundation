#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""test-grep: the refusal of a test that builds its own world (WORLDS, REQ-17, R-317; standards/testing.md#case-cost). Stdlib only,
python3 >= 3.9; run as `python3 scripts/kit/test-grep.py` (`make kit-test-grep`, in every `make check`).

Three measures per test file, each a count of sites, by stack (a Go `_test.go`; a Python `test_*.py`, `*_test.py` or `conftest.py`, read by
`ast`; a TS or JS `*.test.*` or `*.spec.*`):

    world-build   Go: a spawn literal `"go", "build"`, `"go", "install"` or `"go", "test", "-c"` outside `TestMain`
    world-repo    Go: `"git", "init"` or `"git", "clone"` outside `TestMain`; Python: a literal argv or shell string of `git init`,
                  `git clone`, `copier copy` or `copier update`, or a `kit_git.repo(` call (a clone of a repo per case; FB-1449), in a
                  test function or a fixture not `scope="session"` or `"package"`; TS and JS: such a literal in a test file
    world-tmp     Go: `.TempDir()`, `os.MkdirTemp(` or `ioutil.TempDir(` outside `TestMain`; Python: a test function or such a fixture
                  taking `tmp_path` or `tmpdir`, or calling `tempfile.mkdtemp`, `mkstemp`, `TemporaryDirectory`, `NamedTemporaryFile`,
                  `tmp_path_factory.mktemp` or `shutil.copytree` (a per-case copy of a tree; FB-1449); TS and JS: `mkdtemp(` or `mkdtempSync(`

In Go, a function of the same file that `TestMain` calls by its bare name (`os.Exit(run(m))`) counts as `TestMain` too, one level (FB-1528).

It judges the change, not the tree: only a test file the change touches is read (the files changed since the base, `git diff
--name-status -M <base>` plus the untracked ones), and a measure counted at the head above its count at the base (0 for a new file) is red. The
base is ratchet.py's `resolve_base`: KIT_RATCHET_BASE, else `git merge-base HEAD <trunk>` (`main`, the only trunk: R-338). A renamed or moved test file is
judged against its old path's counts at the base; a copy, or a rename git does not pair, is a new file. An untouched file is never read, so a
site that is there today never reds a check and each change can only keep or lower the count: no baseline file.

An exception record lets a refused file through, as devkit's own replace-check R5 does (R-317): at the base AND at the trunk's tip (the
`<trunk>` ref when it exists and is not HEAD's own branch; FB-1460), read by `git grep` and `git show` (so a diff cannot add its own: a record
on the trunk tip cannot come from the diff under judgement, and a record on HEAD only never counts), a file has exactly one live ruling under
docs/rulings (`R-<n>.md`) whose front matter holds `exception:` the file's literal repo path, `status: ruled`, `by: cto` or `owner`, and a
non-empty `## Proof` section; `devkit rec ruling new --exception <file> --ceiling <N>` writes it, and it is the CTO's. The one-live-record rule
holds within each point; a file with records at both points is judged by the trunk tip's (it is newer). Two live records for one file at a
point, or one that lacks a part, stay red and say so. A repo with no docs/rulings is judged as before.

Exit 0 green, no base (`test-grep: base: none`) or nothing changed, 1 a finding.

`--owed [--json]` lists the tree instead of judging the change (C-11; the doctor's row `worlds.owed` runs it): every test file of HEAD's commit
(`git ls-tree`, not the index) with a `world-build` or `world-repo` site, less the files a module owns. A file's exception record lets it through as
above. The text is HEAD's: a file `git diff --name-only HEAD` does not name is read from the work tree (it equals HEAD's blob), a file it names or
one the work tree lacks by `git show HEAD:<file>`, so a work-tree or index edit neither reds nor greens the row. The one input read from the work
tree is the module-owned list: `scripts/kit/owned-files.sh` (a module's reader, run once when it exists) reads its manifest there, as every kit gate
that calls it does, so an uncommitted manifest change moves the count and the owed set. Exit 0 none owed, 1 some owed, 2 a read failed (a file, a git
call or the owned-files reader, named on stderr; a crash is never exit 1, which the doctor reads as owed). Under `--json` stdout is one JSON object
(`id`, `ok`, `detail`, `owed`, `let_through`, `module_owned`, and `next` when red) and the let-through and not-accepted notes go to stderr."""
from __future__ import annotations

import ast
import bisect
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter

MEASURES = ("world-build", "world-repo", "world-tmp")
PAGES = {"go": "standards/testing-go.md#worlds", "python": "standards/testing-python.md#worlds", "ts": "standards/testing-ts.md#worlds"}
KIT_FS = "; next: take kit_fs"
RULINGS = "docs/rulings"
RECORD_RE = re.compile(r"docs/rulings/R-\d+\.md")  # a live store's ruling file; the archive and the generated index hold no record
SKIP_DIRS = ("node_modules", "vendor", ".venv", "testdata", ".cache", ".artifacts")

TS_TEST_RE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
SHELL_RE = re.compile(r"(?:^|[;&|])[ \t]*(?:git[ \t]+(?:init|clone)|copier[ \t]+(?:copy|update))\b", re.M)
ARGV_PAIRS = {("git", "init"), ("git", "clone"), ("copier", "copy"), ("copier", "update")}
PY_TMP_CALLS = {"mkdtemp", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile"}
PY_TMP_ARGS = ("tmp_path", "tmpdir")
PY_COPY_CALLS = {"copytree"}  # a per-case copy of a tree from a session source onto the disk (shutil.copytree, or copytree imported by name)
PY_GIT_FIXTURE = "kit_git"  # `kit_git.repo(files)` hands each test its own clone of a repo: the repo is built once, the clone is made per case
PY_KEEP_SCOPES = ("session", "package")

GO_BUILD_RE = re.compile(r'"go"\s*,\s*"(?:build|install)"|"go"\s*,\s*"test"\s*,\s*"-c"')
GO_REPO_RE = re.compile(r'"git"\s*,\s*"(?:init|clone)"')
GO_TMP_RE = re.compile(r"\b(\w+)\.TempDir\(\)|\bos\.MkdirTemp\(|\bioutil\.TempDir\(")
TS_ARGV_RE = re.compile(r"""(["'`])(git|copier)\1\s*,\s*(["'`])(init|clone|copy|update)\3""")
TS_TMP_RE = re.compile(r"\bmkdtemp(?:Sync)?\s*\(")
GO_FUNC_RE = re.compile(r"^func\b", re.M)
GO_NAME_RE = re.compile(r"func\s*(?:\([^)]*\)\s*)?(\w+)")
GO_CALL_RE = re.compile(r"(?<![\w.])(\w+)\s*\(")  # a call by a bare name: `run(m)`, not `m.Run(` or `os.Exit(`
LEX_RE = re.compile(r"""//|/\*|["'`]""")


# ---- the lexer: comments and strings of Go and TS/JS ---------------------------------------------------------------------------


def blank(text: str) -> str:
    return "".join(c if c == "\n" else " " for c in text)


def lex(text: str, raw_backtick: bool) -> "tuple[str, str, list]":
    """(kept, bare, strings): `kept` is `text` with its comments blanked, `bare` also has the inside of every string blanked (the quotes
    stay), `strings` the (start, end) of each string token with its quotes. A string a line ends is closed there (a regex or a JSX
    apostrophe spoils one line, not the file). `raw_backtick`: a Go raw string takes no escape."""
    kept, bare, strings = [], [], []
    i, n = 0, len(text)
    while i < n:
        m = LEX_RE.search(text, i)
        if m is None:
            kept.append(text[i:])
            bare.append(text[i:])
            break
        kept.append(text[i:m.start()])
        bare.append(text[i:m.start()])
        i, tok = m.start(), m.group()
        if tok == "//":
            j = text.find("\n", i)
            j = n if j < 0 else j
            kept.append(blank(text[i:j]))
            bare.append(blank(text[i:j]))
        elif tok == "/*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            kept.append(blank(text[i:j]))
            bare.append(blank(text[i:j]))
        else:
            j = i + 1
            while j < n:
                d = text[j]
                if d == "\\" and not (tok == "`" and raw_backtick):
                    j += 2
                    continue
                if d == tok or (d == "\n" and tok != "`"):
                    break
                j += 1
            j = min(j, n)
            closed = j < n and text[j] == tok
            end = j + 1 if closed else j
            kept.append(text[i:end])
            bare.append(tok + blank(text[i + 1:j]) + (tok if closed else ""))
            strings.append((i, end))
            j = end
        i = j
    return "".join(kept), "".join(bare), strings


class Lines:
    """Line numbers of offsets in one text."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def line(self, pos: int) -> int:
        return bisect.bisect_right(self.starts, pos)

    def site(self, pos: int) -> "tuple[int, str]":
        no = self.line(pos)
        end = self.starts[no] if no < len(self.starts) else len(self.text)
        return no, self.text[self.starts[no - 1]:end].strip()


def empty() -> dict:
    return {m: [] for m in MEASURES}


# ---- Go ------------------------------------------------------------------------------------------------------------------------


def go_funcs(bare: str) -> list:
    """(name, start, end) of each top-level `func` of a Go text whose strings and comments are blanked."""
    out = []
    for m in GO_FUNC_RE.finditer(bare):
        named = GO_NAME_RE.match(bare, m.start())
        i, n, par = m.end(), len(bare), 0
        while i < n and not (bare[i] == "{" and par <= 0):
            par += (bare[i] == "(") - (bare[i] == ")")
            i += 1
        start, depth = i, 0
        while i < n:
            depth += (bare[i] == "{") - (bare[i] == "}")
            i += 1
            if depth == 0:
                break
        out.append((named.group(1) if named else "", start, i))
    return out


def test_main_spans(bare: str) -> list:
    """The (start, end) of `TestMain` and of each function of the file its body calls by a bare name (`os.Exit(run(m))`: `run` builds once, as
    TestMain does; FB-1528). One level: a function the callee calls is not followed."""
    funcs = go_funcs(bare)
    called = {c for name, s, e in funcs if name == "TestMain" for c in GO_CALL_RE.findall(bare[s:e])}
    return [(s, e) for name, s, e in funcs if name == "TestMain" or name in called]


def scan_go(text: str) -> dict:
    kept, bare, _ = lex(text, True)
    lines = Lines(text)
    main = test_main_spans(bare)

    def outside(pos: int) -> bool:
        return not any(s <= pos < e for s, e in main)

    out = empty()
    for measure, regex in (("world-build", GO_BUILD_RE), ("world-repo", GO_REPO_RE)):
        for m in regex.finditer(kept):
            if bare[m.start()] == '"' and outside(m.start()):  # the opening quote is a string's own, not a raw string's inside
                out[measure].append(lines.site(m.start()))
    for m in GO_TMP_RE.finditer(bare):
        if m.group(1) != "os" and outside(m.start()):  # os.TempDir() names the directory, it makes none
            out["world-tmp"].append(lines.site(m.start()))
    return out


# ---- TypeScript and JavaScript -------------------------------------------------------------------------------------------------


def scan_ts(text: str) -> dict:
    kept, bare, strings = lex(text, False)
    lines = Lines(text)
    out = empty()
    hits = set()
    for m in TS_ARGV_RE.finditer(kept):
        if bare[m.start()] == kept[m.start()] and f"{m.group(2)} {m.group(4)}" in ("git init", "git clone", "copier copy", "copier update"):
            hits.add(m.start())
    for start, end in strings:
        if SHELL_RE.search(kept[start + 1:end - 1]):
            hits.add(start)
    out["world-repo"] = [lines.site(pos) for pos in sorted(hits)]
    out["world-tmp"] = [lines.site(m.start()) for m in TS_TMP_RE.finditer(bare)]
    return out


# ---- Python --------------------------------------------------------------------------------------------------------------------


def fixture_scope(fn: ast.AST) -> "str | None":
    """The scope a `@fixture` decorator of `fn` gives, bare or as a module's attribute (`function` when none is named), None when
    `fn` is no fixture."""
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if not ((isinstance(target, ast.Name) and target.id == "fixture") or (isinstance(target, ast.Attribute) and target.attr == "fixture")):
            continue
        for kw in dec.keywords if isinstance(dec, ast.Call) else ():
            if kw.arg == "scope" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
        return "function"
    return None


def per_test(fn: ast.AST) -> bool:
    """A test function, or a fixture that is not session or package scoped: it runs once for each test."""
    scope = fixture_scope(fn)
    if scope is not None:
        return scope not in PY_KEEP_SCOPES
    return fn.name.startswith("test")


def py_sites(fn: ast.AST, docs: set, out: dict) -> None:
    args = fn.args
    fixtures = set()  # the names the test or fixture binds to the kit_git fixture: its parameter
    for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
        if arg.arg in PY_TMP_ARGS:
            out["world-tmp"].add((arg.lineno, arg.col_offset))
        if arg.arg == PY_GIT_FIXTURE:
            fixtures.add(arg.arg)
    said = set()  # a string an assertion compares or passes to `assert*` names a command, it does not run one
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare) or (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")).startswith("assert")):
            said.update(id(c) for c in ast.walk(node) if isinstance(c, ast.Constant))
    for node in ast.walk(fn):
        if isinstance(node, (ast.List, ast.Tuple)):
            names = [e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else None for e in node.elts]
            if any(pair in ARGV_PAIRS for pair in zip(names, names[1:])):
                out["world-repo"].add((node.lineno, node.col_offset))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs | said:
            if SHELL_RE.search(node.value):
                out["world-repo"].add((node.lineno, node.col_offset))
        elif isinstance(node, ast.Call):
            f = node.func
            tmp = (isinstance(f, ast.Name) and f.id in (PY_TMP_CALLS | PY_COPY_CALLS)) or (
                isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and (
                    (f.value.id == "tempfile" and f.attr in PY_TMP_CALLS) or (f.value.id == "tmp_path_factory" and f.attr == "mktemp")
                    or (f.value.id == "shutil" and f.attr in PY_COPY_CALLS)))
            if tmp:
                out["world-tmp"].add((node.lineno, node.col_offset))
            if isinstance(f, ast.Attribute) and f.attr == "repo" and isinstance(f.value, ast.Name) and f.value.id in fixtures:
                out["world-repo"].add((node.lineno, node.col_offset))


def scan_python(text: str) -> dict:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return empty()  # the project's own lint says so; this gate counts what it can read
    docs = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body:
            first = body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    found = {m: set() for m in MEASURES}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and per_test(node):
            py_sites(node, docs, found)
    rows = text.splitlines()
    return {m: [(no, rows[no - 1].strip() if 0 < no <= len(rows) else "") for no, _ in sorted(sites)] for m, sites in found.items()}


# ---- the files and the judge ---------------------------------------------------------------------------------------------------


def stack_of(path: str) -> "str | None":
    """`go`, `python` or `ts` for a test file by its name, else None."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return None
    if name.endswith("_test.go"):
        return "go"
    if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"):
        return "python"
    return "ts" if TS_TEST_RE.search(name) else None


def scan(path: str, text: str) -> dict:
    """{measure: [(line, text of the line)]} of one test file's text; every measure is a key."""
    stack = stack_of(path)
    return {"go": scan_go, "python": scan_python, "ts": scan_ts}[stack](text) if stack else empty()


def parse_name_status(raw: str) -> list:
    """(status letter, old path or None, path) from `git diff --name-status -M -z`. A rename (`R<score>`) carries its old path; a copy or any
    other status stands for the one path, and a copy is a new file."""
    parts = raw.split("\0")
    out, i = [], 0
    while i < len(parts) and parts[i]:
        status = parts[i]
        if status[0] in "RC" and i + 2 < len(parts):
            out.append((status[0], parts[i + 1] if status[0] == "R" else None, parts[i + 2]))
            i += 3
        else:
            out.append((status[0], None, parts[i + 1] if i + 1 < len(parts) else ""))
            i += 2
    return out


def judged(entries: list) -> list:
    """(old path or the path itself, path, is new) of each test file the change touches: not a deletion, and only a pair git paired is a rename."""
    out = []
    for status, old, path in entries:
        if status != "D" and path and stack_of(path):
            out.append((old or path, path, status in ("A", "C")))
    return out


def new_sites(head: list, base: list) -> list:
    """The head's sites that the base's do not account for: matched by the text of the line, so a moved line is not new."""
    left = Counter(text for _, text in base)
    out = []
    for no, text in head:
        if left[text] > 0:
            left[text] -= 1
        else:
            out.append(no)
    return out


def judge(files: list, read_head, read_base) -> list:
    """The findings: (path, measure, base count, head count, [new site lines]) of each measure that rose. `files` are `judged()`'s rows;
    `read_head(path)` and `read_base(old path)` give a text or None; a file no longer there reads nothing."""
    out = []
    for old, path, fresh in files:
        text = read_head(path)
        if text is None:
            continue
        head = scan(path, text)
        before = None if fresh else read_base(old)
        base = scan(path, before) if before is not None else empty()
        for measure in MEASURES:
            if len(head[measure]) > len(base[measure]):
                out.append((path, measure, len(base[measure]), len(head[measure]), new_sites(head[measure], base[measure])))
    return out


def counts_rule(trunk: str, sha: str) -> str:
    """Where an exception record counts: the refusal and not-accepted lines say it."""
    return f"the record counts once it is on {trunk} (its tip) or at the base {sha[:12]}; a record on this branch only does not count"


def finding_lines(found: tuple, rule: str = "") -> list:
    path, measure, was, now, sites = found
    stack = stack_of(path) or "go"
    tail = KIT_FS if stack == "python" and measure == "world-tmp" else ""
    way = f"; or an exception record: devkit rec ruling new --exception {path} --ceiling <N> (the CTO's)" + (f"; {rule}" if rule else "")
    head = (f"test-grep: {path}: {measure} {was} -> {now}: builds its own world per test; take the shared world "
            f"({PAGES[stack]}, R-317){tail}{way}")
    return [head] + [f"{path}:{no}" for no in sites]


# ---- the exception record ------------------------------------------------------------------------------------------------------


def front(text: str) -> "tuple[dict, str]":
    """A ruling's top-level `key: value` front matter lines (verbatim, no YAML: the path is compared byte for byte) and its body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), len(lines))
    fields = {}
    for ln in lines[1:end]:
        key, sep, value = ln.partition(":")
        if sep and key and not key[0].isspace():
            fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1:])


def has_proof(body: str) -> bool:
    """The body holds a `## Proof` section with text before the next heading of level one or two."""
    lines = body.splitlines()
    at = next((i for i, ln in enumerate(lines) if ln.strip() == "## Proof"), None)
    if at is None:
        return False
    for ln in lines[at + 1:]:
        if ln.startswith(("# ", "## ")):
            return False
        if ln.strip():
            return True
    return False


def number(rid: str) -> "tuple[int, str]":
    digits = rid.rpartition("-")[2]
    return (int(digits) if digits.isdigit() else 0, rid)


def exception_verdict(file: str, records: list) -> "tuple[str | None, str]":
    """(record id, '') when `file`'s one live record is whole; (None, why) when a record is found and refused; (None, '') when none names it.
    `records` are (path, text) of the rulings at the base that hold `exception: <file>` as a substring: the front matter decides."""
    found = []
    for path, text in records:
        fields, body = front(text) if RECORD_RE.fullmatch(path) else ({}, "")
        if fields.get("exception") == file:
            found.append((fields.get("id") or os.path.basename(path)[:-3], fields, body))
    if not found:
        return None, ""
    live = sorted((f for f in found if f[1].get("status") == "ruled"), key=lambda f: number(f[0]))
    if len(live) > 1:
        return None, (f"{len(live)} live exception records ({', '.join(f[0] for f in live)}): a file has one live record; "
                      f"the CTO's verb supersedes the old one")
    if not live:
        return None, "; ".join(f"{rid} is {fields.get('status') or 'of no status'}, not ruled" for rid, fields, _ in sorted(found, key=lambda f: number(f[0])))
    rid, fields, body = live[0]
    gaps = []
    if fields.get("by") not in ("cto", "owner"):
        gaps.append(f"by: {fields.get('by') or '-'}, not cto or owner")
    if not has_proof(body):
        gaps.append("no `## Proof` section with text")
    if gaps:
        return None, f"{rid}: {'; '.join(gaps)}"
    return rid, ""


def base_records(host, sha: str, file: str) -> list:
    """(path, text) of each ruling at `sha` that holds `exception: <file>`: one `git grep -l -F`, one `git show` each; none without docs/rulings."""
    out = host.git("grep", "-l", "-F", "-e", f"exception: {file}", sha, "--", RULINGS)
    paths = [ln[len(sha) + 1:] for ln in (out or "").splitlines() if ln.startswith(sha + ":")]
    return [(p, host.git("show", f"{sha}:{p}") or "") for p in paths]


def point_verdict(host, file: str, sha: str, tip: "str | None", trunk: str) -> "tuple[str | None, str, str]":
    """(record id, why, where) of `file`: the trunk tip's verdict when a record there names the file (it is newer), else the base's. `where`
    names the point a refusal was read at."""
    if tip and tip != sha:
        rid, why = exception_verdict(file, base_records(host, tip, file))
        if rid or why:
            return rid, why, f"{tip[:12]} ({trunk} tip)"
    rid, why = exception_verdict(file, base_records(host, sha, file))
    return rid, why, sha[:12]


def trunk_tip(host, trunk: str) -> "str | None":
    """The sha of the trunk's tip (`refs/heads/<trunk>`, else `refs/remotes/origin/<trunk>`, as ratchet's base rule picks), None when there is
    no such ref or it is HEAD's own branch or HEAD itself: a tip that is HEAD's carries the diff's own commits, so it is no point to trust."""
    head = (host.git("rev-parse", "--verify", "-q", "HEAD^{commit}") or "").strip()
    own = (host.git("symbolic-ref", "-q", "HEAD") or "").strip()
    for ref in (f"refs/heads/{trunk}", f"refs/remotes/origin/{trunk}"):
        tip = (host.git("rev-parse", "--verify", "-q", ref + "^{commit}") or "").strip()
        if tip:
            return None if ref == own or tip == head else tip
    return None


def load_ratchet():
    """ratchet.py beside this file, loaded by path: the base rule and the git host are its own."""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.dont_write_bytecode = True  # a by-path load writes no __pycache__ in scripts/kit/ (check-verbs.py's rule)
    spec = importlib.util.spec_from_file_location("kit_ratchet", os.path.join(here, "ratchet.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass reads its module while it is built
    spec.loader.exec_module(module)
    return module


# ---- --owed: the test files of HEAD that still build a world per test ----------------------------------------------------------


USAGE = "test-grep: usage: test-grep.py [--owed [--json]]"
OWED = "test-grep: owed:"
OWED_MEASURES = ("world-build", "world-repo")  # world-tmp is not owed: the change check holds it from growing
OWNED_READER = "scripts/kit/owned-files.sh"  # a module renders it (the one reader of the files that module owns); no module, no file
STACKS = ("go", "python", "ts")  # the order a closing line and `next` name the pages in


class Unread(Exception):
    """A read the owed mode could not make: exit 2 with its message, never the green line and never a crash's exit 1."""


def run(argv: list) -> "str | None":
    """The stdout of `argv` with stdin closed; None when it did not start, exited nonzero or printed what is no text."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except (OSError, ValueError):  # UnicodeDecodeError is a ValueError
        return None
    return proc.stdout if proc.returncode == 0 else None


DEFAULT_RUN = run


def guarded(what: str, call, *args):
    """`call(*args)`; an exception of the read (an unreadable file, a text that is no UTF-8, too deep to parse) is an Unread naming `what`."""
    try:
        return call(*args)
    except (OSError, ValueError, RecursionError) as exc:
        raise Unread(f"cannot read {what}: {exc}") from exc


def git_text(host, what: str, verb: str, *args: str) -> str:
    """The stdout of `git <verb> <args>`; None (git failed) is an Unread, never an empty answer."""
    out = guarded(what, host.git, verb, *args)
    if out is None:
        raise Unread(f"cannot read {what}: git {verb} failed")
    return out


def module_owned(host, runner) -> set:
    """The files the repo's one owned-files reader names; none without the reader (no module renders it); a reader that fails is an Unread."""
    if not guarded(OWNED_READER, host.exists, OWNED_READER):
        return set()
    out = runner(["bash", OWNED_READER])
    if out is None:
        raise Unread(f"{OWNED_READER} failed")
    return {ln for ln in out.splitlines() if ln}


def head_files(host, runner) -> "tuple[list, int]":
    """(the test files of HEAD's commit less the module-owned ones, how many module-owned test files were left out)."""
    raw = git_text(host, "the files at HEAD", "ls-tree", "-r", "-z", "--name-only", "HEAD")
    tests = [p for p in raw.split("\0") if p and stack_of(p)]
    owned = module_owned(host, runner)
    return [p for p in tests if p not in owned], sum(1 for p in tests if p in owned)


def head_text(host, path: str, changed: set) -> str:
    """The text of `path` at HEAD: the work tree's when the diff leaves it out and it opens, else `git show`."""
    text = None if path in changed else guarded(path, host.read, path)
    return text if text is not None else git_text(host, path, "show", f"HEAD:{path}")


def site_lines(found: dict) -> list:
    """The lines of a file's owed sites (world-build and world-repo), in order."""
    return sorted(no for m in OWED_MEASURES for no, _ in found[m])


def owed_rows(host, files: list, changed: set, head: str, trunk: str) -> "tuple[list, list]":
    """(owed, let through): each owed row is (path, sorted site lines, why, where) of a file with a world-build or world-repo site and no live
    whole record; each let-through row (path, record id)."""
    tip = trunk_tip(host, trunk)
    owed, through = [], []
    for path in files:
        found = guarded(path, scan, path, head_text(host, path, changed))
        if not site_lines(found):
            continue
        rid, why, where = guarded(f"the exception record of {path}", point_verdict, host, path, head, tip, trunk)
        if rid:
            through.append((path, rid))
        else:
            owed.append((path, found, why, where))
    return owed, through


def owed_pages(owed: list) -> str:
    stacks = {stack_of(row[0]) for row in owed}
    return ", ".join(PAGES[s] for s in STACKS if s in stacks)


def through_line(path: str, rid: str) -> str:
    return f"{OWED} {path}: let through by {rid}"


def refused_line(path: str, why: str, where: str) -> str:
    return f"{OWED} {path}: exception record at {where} not accepted: {why}"


def owed_object(owed: list, through: list, kept: int, owned: int, sha: str) -> dict:
    """The `--json` object: the doctor reads `detail` as one string and a red object's own `next` (checks.py, FB-1497)."""
    rows = [{"file": path, "world-build": len(found["world-build"]), "world-repo": len(found["world-repo"]),
             "sites": [f"{path}:{no}" for no in site_lines(found)], "why": why}
            for path, found, why, _ in owed]
    obj = {"id": "worlds.owed", "ok": not owed,
           "detail": (f"{len(owed)} of {kept} test files at {sha} build a binary or a repo per test: {', '.join(r['file'] for r in rows)}"
                      if owed else f"none ({kept} test files at {sha})"),
           "owed": rows, "let_through": [{"file": path, "record": rid} for path, rid in through], "module_owned": owned}
    if owed:
        obj["next"] = (f"move each owed test file onto its stack's shared world ({owed_pages(owed)}), or the CTO writes its exception "
                       f"record: devkit rec ruling new --exception {rows[0]['file']} --ceiling <N>")
    return obj


def owed_text(owed: list, through: list, kept: int, owned: int, sha: str, out) -> None:
    for path, rid in through:
        print(through_line(path, rid), file=out)
    for path, found, why, where in owed:
        print(f"{OWED} {path}: world-build {len(found['world-build'])}, world-repo {len(found['world-repo'])}", file=out)
        for no in site_lines(found):
            print(f"{path}:{no}", file=out)
        if why:
            print(refused_line(path, why, where), file=out)
    if owned:
        print(f"{OWED} {owned} module-owned test file(s) left out (scripts/kit/owned-files.sh)", file=out)
    if owed:
        print(f"{OWED} {len(owed)} of {kept} test files at {sha}; take the shared world ({owed_pages(owed)}, R-317) or the CTO's exception record",
              file=out)
    else:
        print(f"{OWED} none ({kept} test files at {sha})", file=out)


def owed_mode(host, out, err, trunk: str, as_json: bool, runner) -> int:
    try:
        head = (guarded("HEAD", host.git, "rev-parse", "--verify", "-q", "HEAD^{commit}") or "").strip()
        if not head:
            raise Unread("not a git repo (no HEAD commit)")
        files, owned = head_files(host, runner)
        changed = {p for p in git_text(host, "the work tree changes", "diff", "--name-only", "-z", "HEAD").split("\0") if p}
        owed, through = owed_rows(host, files, changed, head, trunk)
    except Unread as exc:
        print(f"{OWED} {exc}", file=err)
        return 2
    if as_json:  # stdout is one JSON object for the doctor's json.loads: the notes go to stderr
        for path, rid in through:
            print(through_line(path, rid), file=err)
        for path, _, why, where in owed:
            if why:
                print(refused_line(path, why, where), file=err)
        print(json.dumps(owed_object(owed, through, len(files), owned, head[:12])), file=out)
    else:
        owed_text(owed, through, len(files), owned, head[:12], out)
    return 1 if owed else 0


def main(host=None, out=None, err=None, argv=(), run=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    if tuple(argv) not in ((), ("--owed",), ("--owed", "--json")):
        print(USAGE, file=err)
        return 2
    ratchet = load_ratchet()
    host = host or ratchet.Host()
    if argv:
        return owed_mode(host, out, err, ratchet.TRUNK, "--json" in argv, run or DEFAULT_RUN)
    return judge_change(host, ratchet, out, err)


def judge_change(host, ratchet, out, err) -> int:
    sha, note = ratchet.resolve_base(host)
    if sha is None:
        print(f"test-grep: base: none{note}", file=out)
        return 0
    raw = host.git("diff", "--name-status", "-M", "-z", sha)
    if raw is None:
        print(f"test-grep: cannot read the change since {sha[:12]}: git diff failed", file=err)
        return 1
    entries = parse_name_status(raw)
    untracked = host.git("ls-files", "--others", "--exclude-standard", "-z") or ""
    entries += [("A", None, p) for p in untracked.split("\0") if p]
    if not entries:
        print(f"test-grep: nothing changed since {sha[:12]}", file=out)
        return 0
    files = judged(entries)
    found = judge(files, host.read, lambda path: host.git("show", f"{sha}:{path}"))
    if not found:
        print(f"test-grep: ok ({len(files)} test file(s) judged against {sha[:12]})", file=out)
        return 0
    trunk = ratchet.TRUNK
    tip = trunk_tip(host, trunk)
    rule = counts_rule(trunk, sha)
    ruled: dict = {}
    noted = set()
    red = 0
    for item in found:
        path = item[0]
        if path not in ruled:
            ruled[path] = point_verdict(host, path, sha, tip, trunk)
            if ruled[path][0]:
                print(f"test-grep: {path}: let through by {ruled[path][0]}", file=out)
        rid, why, where = ruled[path]
        if rid:
            continue
        red += 1
        print("\n".join(finding_lines(item, rule)), file=err)
        if why and path not in noted:
            noted.add(path)
            print(f"test-grep: {path}: exception record at {where} not accepted: {why}; {rule}", file=err)
    if not red:
        print(f"test-grep: ok ({len(files)} test file(s) judged against {sha[:12]})", file=out)
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv[1:]))
