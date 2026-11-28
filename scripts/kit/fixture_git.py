# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""fixture_git: one content-keyed fixture store, built once per key and lent as a clone (#build-once, standards/testing.md).

Stdlib only; it imports nothing of the project that loads it (#unit-shaped, standards/code-shape.md). A caller gives `resolve` a base key (`base_key`:
what it seeds, the builder's code, `key=`, `inputs=`) and a builder `builder(root)` that fills an empty dir. The entry is
`<store>/<base>/<variant>/` holding `src/` (what the builder made, the clone source), `ro/` (its read-only clone, handed out in
place) and `manifest.json`. While a builder runs the layer records every input it takes from the repo root (a file, a listing, a
read it cannot see); the manifest is those inputs with their digests, and its digest names the variant: a lookup takes the
variant whose inputs all match, none is a miss (ccache's direct mode). `publish` moves one built wrapper into the store by one
`os.rename` under the base's flock, `prune` removes entries idle past `PRUNE_AGE_S`, `clone` hands out a copy: one
`clonefile(2)` of the entry on darwin, `cp -a --reflink=auto` elsewhere, never a silent copy.

The variables (a caller sets them, the layer types no value): DEVKIT_FIXTURE_ROOT is the store (unset: a per-process temp dir
removed at exit), DEVKIT_FIXTURE_BUILD and DEVKIT_FIXTURE_PRUNE are where a build and a prune happen (unset: `<store>/.build`,
`<store>/.prune`), DEVKIT_FIXTURE_BUILT takes the `built|hit <base12>/<variant12>[ checkout]` lines."""
from __future__ import annotations

import atexit
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT_ENV, BUILD_ENV, PRUNE_ENV, BUILT_ENV = "DEVKIT_FIXTURE_ROOT", "DEVKIT_FIXTURE_BUILD", "DEVKIT_FIXTURE_PRUNE", "DEVKIT_FIXTURE_BUILT"
EPOCH = "1700000000 +0000"  # the one pinned commit date: an entry is a function of its key, never of the day it was built
EPOCH_ENV = {"GIT_AUTHOR_DATE": EPOCH, "GIT_COMMITTER_DATE": EPOCH}
PRUNE_AGE_S = 86_400  # an entry idle (neither built nor hit) this long goes at the next publish
ID = 24  # hex characters of a base and of a variant in a path
LISTING = frozenset({"-z", "-c", "--cached", "-o", "--others", "--exclude-standard", "--error-unmatch", "--full-name",
                     "--deduplicate"})  # the `git ls-files` options that list names only (tests/_sizes/tree_reads.py's rule)
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


class CloneRefused(OSError):
    """A clone or a move the volume refuses (EXDEV, ENOTSUP): never answered with a copy."""


class HandOutRefused(OSError):
    """A hand-out into a dest that holds a path the entry holds: nothing was written, or the path is named."""


# --- the store's places -----------------------------------------------------------------------------------------------------

_private: list[str] = []


def remove_tree(path: str | os.PathLike[str]) -> None:
    """`shutil.rmtree` of a tree with read-only directories (a 0555 `ro/` raises, F-29): the write bit goes back first."""
    path = str(path)
    if os.path.lexists(path) and not os.path.islink(path):
        for here, dirs, _ in os.walk(path):
            for name in [here, *(os.path.join(here, d) for d in dirs)]:
                try:
                    if not os.path.islink(name):
                        os.chmod(name, os.lstat(name).st_mode | 0o700)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)


def store_root() -> Path:
    """DEVKIT_FIXTURE_ROOT, else a temp dir of this process removed at exit (a bare run, a consumer: never the user's cache)."""
    given = os.environ.get(ROOT_ENV, "")
    if given:
        Path(given).mkdir(parents=True, exist_ok=True)
        return Path(given)
    if not _private:
        _private.append(os.path.realpath(tempfile.mkdtemp(prefix="devkit-fixture-")))
        atexit.register(remove_tree, _private[0])
    return Path(_private[0])


def build_root() -> Path:
    return Path(os.environ.get(BUILD_ENV) or store_root() / ".build")


def prune_root() -> Path:
    return Path(os.environ.get(PRUNE_ENV) or store_root() / ".prune")


def built_line(how: str, key: str, checkout: bool = False) -> None:
    """`built|hit <key>[ checkout]` on DEVKIT_FIXTURE_BUILT (the runner's meter reads them), nothing when it is unset."""
    path = os.environ.get(BUILT_ENV, "")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{how} {key}{' checkout' if checkout else ''}\n")


# --- hashing, memoized once per process (a lookup re-reads in the caller: its recording holds the inputs) --------------------

_memo: dict[tuple[str, str], str | None] = {}
_touched: set[str] = set()
_local = threading.local()


def reset() -> None:
    """Forget what this process hashed and touched: a test that edits the checkout it keys calls it."""
    _memo.clear()
    _touched.clear()


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: str | os.PathLike[str]) -> str | None:
    """sha256 of a file by a plain `open(path, "rb")`, None when it is not there; once per process per path."""
    key = ("file", os.fspath(path))
    if key not in _memo:
        try:
            with open(path, "rb") as fh:
                _memo[key] = sha_bytes(fh.read())
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            _memo[key] = None
    return _memo[key]


def sha_tree(path: str | os.PathLike[str]) -> str | None:
    """sha256 of a file, or of a directory's files (names, modes, bytes, link text), None when absent."""
    path = os.fspath(path)
    if os.path.isfile(path) and not os.path.islink(path):
        return sha_file(path)
    if not os.path.lexists(path):
        return None
    rows = []
    for here, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(here, name)
            rel = os.path.relpath(full, path)
            rows.append([rel, os.readlink(full) if os.path.islink(full) else sha_file(full)])
    return sha_bytes(json.dumps(rows).encode())


def sha_listing(path: str | os.PathLike[str]) -> str:
    """sha256 of a directory's sorted names (names, never content: the file kind keys content); once per process."""
    key = ("dir", os.fspath(path))
    if key not in _memo:
        try:
            _memo[key] = sha_bytes("\n".join(sorted(os.listdir(path))).encode())
        except (FileNotFoundError, NotADirectoryError):
            _memo[key] = sha_bytes(b"missing")
    return _memo[key] or ""


def _spawn(argv: list[str], cwd: str | os.PathLike[str] | None = None) -> bytes:
    """Run a command of the layer's own: the recorder of an outer build does not count it as a read of the builder's."""
    was = getattr(_local, "busy", False)
    _local.busy = True
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, check=True).stdout
    finally:
        _local.busy = was


def git_version() -> str:
    """`git --version`, asked once per git binary: the answer is kept in the store under the binary's size and mtime, so a
    lookup spawns nothing once a build has asked (a small test's hook refuses a spawn)."""
    if ("git", "") in _memo:
        return _memo[("git", "")] or ""
    found = shutil.which("git") or "git"
    try:
        st = os.stat(found)
        tag = sha_bytes(f"{found}:{st.st_size}:{st.st_mtime_ns}".encode())[:ID]
    except OSError:
        tag = ""
    note = store_root() / ".git-version" / tag
    text = ""
    if tag:
        try:
            text = note.read_text(encoding="utf-8")
        except OSError:
            text = ""
    if not text:
        text = _spawn(["git", "--version"]).decode().strip()
        if tag:
            note.parent.mkdir(parents=True, exist_ok=True)
            tmp = note.with_name(f"{tag}.{os.getpid()}")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, note)
    _memo[("git", "")] = text
    return text


def checkout_digest(root: str | os.PathLike[str]) -> str:
    """The checkout's content: `git -C <root> ls-files -s` run with its cwd outside the repo (its absolute root word is what
    tests/_sizes/tree_reads.py reads as every tracked path an input) and the sha256 of each modified tracked file; once per
    process."""
    key = ("checkout", os.fspath(root))
    if key not in _memo:
        cwd = store_root()
        try:
            staged = _spawn(["git", "-C", os.fspath(root), "ls-files", "-s"], cwd)
            modified = _spawn(["git", "-C", os.fspath(root), "ls-files", "-m", "-z"], cwd)
        except (subprocess.CalledProcessError, OSError):
            staged, modified = b"no git work tree", b""
        rows = [[os.fsdecode(r), sha_file(os.path.join(root, os.fsdecode(r)))] for r in sorted(set(modified.split(b"\0")) - {b""})]
        _memo[key] = sha_bytes(staged + json.dumps(rows).encode())
    return _memo[key] or ""


def git_listing_sha(cwd: str | os.PathLike[str], argv: list[str]) -> str:
    """sha256 of `argv`'s stdout run in `cwd` (a `git ls-files` listing: names, never content); once per process."""
    key = ("git", os.fspath(cwd) + "\0" + "\0".join(argv))
    if key not in _memo:
        try:
            _memo[key] = sha_bytes(_spawn(argv, cwd))
        except (subprocess.CalledProcessError, OSError):
            _memo[key] = sha_bytes(b"failed")
    return _memo[key] or ""


# --- the key ------------------------------------------------------------------------------------------------------------------

def _code_into(h: "hashlib._Hash", code: types.CodeType) -> None:
    h.update(code.co_code)
    h.update(repr(code.co_names).encode())
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            _code_into(h, const)
        elif isinstance(const, frozenset):
            h.update(repr(sorted(map(repr, const))).encode())
        else:
            h.update(repr(const).encode())


def code_digest(fn: object) -> str:
    """sha256 of a builder's code: `co_code`, `co_names` and `co_consts`, nested code too (two closure-free lambdas of one
    function share a qualified name, so the name alone would be one key)."""
    target = getattr(fn, "func", None) or getattr(fn, "__func__", None) or fn
    code = getattr(target, "__code__", None)
    if code is None:
        code = getattr(getattr(type(fn), "__call__", None), "__code__", None)
    h = hashlib.sha256()
    if code is not None:
        _code_into(h, code)
    return h.hexdigest()


def qualified_name(fn: object) -> str:
    target = getattr(fn, "func", None) or getattr(fn, "__func__", None) or fn
    return f"{getattr(target, '__module__', '')}.{getattr(target, '__qualname__', type(fn).__qualname__)}"


def carried(fn: object) -> str | None:
    """What a builder carries that its code does not hold: `closure cells`, `defaults`, `self` (a bound method) or `partial
    args` (a `functools.partial`); None for a builder of code alone. A repr is not content, so such a value is a `key=`."""
    if hasattr(fn, "func") and hasattr(fn, "args") and hasattr(fn, "keywords"):
        return "partial args"
    if getattr(fn, "__self__", None) is not None and getattr(fn, "__func__", None) is not None:
        return "self"
    if getattr(fn, "__closure__", None):
        return "closure cells"
    if getattr(fn, "__defaults__", None) or getattr(fn, "__kwdefaults__", None):
        return "defaults"
    return None


def names_temp_dir(*parts: object) -> str | None:
    """The process's temp dir when a part of a key names it (it changes every run), else None; a short temp dir (`/tmp`) is
    too common a prefix to judge by."""
    here = tempfile.gettempdir()
    for tmp in dict.fromkeys((here, os.path.realpath(here))):
        if tmp.count("/") < 3:
            continue
        for part in parts:
            blob = part if isinstance(part, bytes) else str(part).encode("utf-8", "surrogateescape")
            if tmp.encode() in blob:
                return tmp
    return None


def base_key(builder: object, *, key: object = None, seeded: object = None, inputs: tuple = (), root: str | os.PathLike[str],
             layer: tuple = ()) -> str:
    """The base key: sha256 over a JSON blob of the seeded files (path, sha256, mode), the builder's qualified name and code
    digest, `key=`, the content of `inputs` (paths under `root`) and the sha256 of this file and each of `layer`."""
    blob = {"seeded": seeded, "builder": qualified_name(builder), "code": code_digest(builder),
            "key": json.dumps(key, sort_keys=True, default=repr),
            "inputs": [[str(p), sha_tree(os.path.join(root, p))] for p in inputs],
            "layer": [[os.path.basename(str(p)), sha_file(p)] for p in (__file__, *layer)]}
    return sha_bytes(json.dumps(blob, sort_keys=True, separators=(",", ":")).encode())[:ID]


# --- what a builder reads ----------------------------------------------------------------------------------------------------

def _git_words(argv: list[str], cwd: str) -> tuple[str, list[str], str]:
    """(cwd after `-C`, the words after the subcommand, the subcommand) of a git argv."""
    i, words = 1, argv
    while i < len(words):
        word = words[i]
        if word == "-C" and i + 1 < len(words):
            cwd = os.path.join(cwd, words[i + 1])
            i += 2
        elif word == "-c" and i + 1 < len(words):
            i += 2
        elif word.startswith("-"):
            i += 1
        else:
            return cwd, words[i + 1:], word
    return cwd, [], ""


def _is_listing(sub: str, rest: list[str]) -> bool:
    if sub != "ls-files":
        return False
    for word in rest:
        if word == "--":
            return True
        if word.startswith("-") and word not in LISTING:
            return False
    return True


class Recording:
    """The repo-root inputs a build takes: a file (each Python frame's `co_filename`, each read-mode `open`, the file of each
    module a global of an executed repo frame names or holds a value of), a listing (`os.listdir`, `os.scandir`, a `git ls-files`
    listing under the root) and a read the layer cannot see (a program other than git, a git under the root that is no listing,
    a `functools` cache wrapper). A git whose cwd is outside the root reads only the repo it builds: it makes `git` the
    manifest's one exemption, a place and not a program."""

    def __init__(self, root: str | os.PathLike[str], skip: tuple[str, ...] = ()) -> None:
        self.root = os.path.realpath(root)
        self.skip = tuple(os.path.realpath(s) for s in skip if s) + tuple(
            os.path.realpath(p) for p in {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
            if not (self.root + os.sep).startswith(os.path.realpath(p).rstrip(os.sep) + os.sep))
        self.files: set[str] = set()
        self.dirs: set[str] = set()
        self.git_listings: dict[tuple[str, tuple[str, ...]], None] = {}
        self.git = False
        self.unseen = False
        self._seen: set[types.CodeType] = set()
        self._places: dict[str, str | None] = {}
        self._prior = None

    def __enter__(self) -> "Recording":
        _install_hook()
        _local.__dict__.setdefault("stack", []).append(self)
        self._prior = sys.getprofile()
        sys.setprofile(self._profile)
        return self

    def __exit__(self, *exc: object) -> None:
        sys.setprofile(self._prior)
        _local.stack.remove(self)

    def place(self, raw: object) -> str | None:
        """The repo path of `raw` under the root, None for a path outside it, a skipped one or a `__pycache__` file."""
        try:
            path = os.path.abspath(os.fsdecode(raw))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if path not in self._places:
            real = os.path.realpath(path)
            rel = None
            if (real == self.root or real.startswith(self.root + os.sep)) and \
                    not any(real == s or real.startswith(s + os.sep) for s in self.skip):
                rel = os.path.relpath(real, self.root).replace(os.sep, "/")
                if "__pycache__" in rel.split("/"):
                    rel = None
            self._places[path] = rel
        return self._places[path]

    def _file(self, raw: object) -> None:
        rel = self.place(raw)
        if rel is not None and rel != "." and os.path.isfile(os.path.join(self.root, rel)):
            self.files.add(rel)

    def _profile(self, frame: types.FrameType, event: str, arg: object) -> None:
        if event == "call":
            code = frame.f_code
            if code not in self._seen:
                self._seen.add(code)
                was = getattr(_local, "busy", False)
                _local.busy = True
                try:
                    self._file(code.co_filename)
                    if self.place(code.co_filename) is not None:
                        self._names(frame)
                finally:
                    _local.busy = was
        if self._prior is not None:
            self._prior(frame, event, arg)

    def _names(self, frame: types.FrameType) -> None:
        """The globals an executed repo frame reads: a module is its file, a cache wrapper an unseen read, and a value another
        repo module holds under that name (`from data_mod import FILES`) keys that module's file."""
        for name in frame.f_code.co_names:
            if name not in frame.f_globals:
                continue
            value = frame.f_globals[name]
            if isinstance(value, types.ModuleType):
                self._file(getattr(value, "__file__", None))
            elif hasattr(value, "cache_info") and hasattr(value, "__wrapped__"):
                self.unseen = True
            elif not isinstance(value, (type, types.FunctionType, types.BuiltinFunctionType, types.MethodType)):
                for mod in list(sys.modules.values()):
                    where = getattr(mod, "__file__", None)
                    if where and self.place(where) is not None and getattr(mod, "__dict__", {}).get(name) is value:
                        self._file(where)

    def audit(self, event: str, args: tuple) -> None:
        if event == "open":
            path, flags = args[0], args[2] if len(args) > 2 else 0
            if isinstance(path, (str, bytes, os.PathLike)) and not (isinstance(flags, int) and flags & WRITE_FLAGS):
                self._file(path)
        elif event in ("os.listdir", "os.scandir"):
            if sys._getframe(2).f_code.co_filename.startswith("<frozen importlib"):
                return
            path = args[0] if args and args[0] is not None else "."
            if isinstance(path, (str, bytes, os.PathLike)):
                rel = self.place(path)
                if rel is not None and os.path.isdir(os.path.join(self.root, rel)):
                    self.dirs.add(rel)
        elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec", "os.system", "os.spawn"):
            self._spawn_event(event, args)

    def _spawn_event(self, event: str, args: tuple) -> None:
        cwd = os.getcwd()
        if event == "subprocess.Popen":
            exe, argv, where = args[0], args[1], args[2]
            cwd = os.fsdecode(where) if where else cwd
        elif event == "os.posix_spawn" or event == "os.exec":
            exe, argv = args[0], args[1]
        else:
            self.unseen = True
            return
        if isinstance(argv, (str, bytes)):
            argv = shlex.split(os.fsdecode(argv))
        words = [os.fsdecode(w) for w in (argv or [exe])]
        if os.path.basename(words[0] if words else os.fsdecode(exe)) != "git":
            self.unseen = True
            return
        where, rest, sub = _git_words(words, os.path.abspath(cwd))
        rel = self.place(where)
        if rel is None:
            self.git = True  # a git on the repo it builds: its version is the variant's input
        elif _is_listing(sub, rest):
            self.git_listings[(rel, tuple(words))] = None
        else:
            self.unseen = True

    def manifest(self, inputs: bool) -> dict:
        """The inputs as of now, hashed: files, listings, git listings re-run (names, never content), the checkout digest of a
        build that read what the layer cannot see (and was given no `inputs=`), the git version of a build that ran git."""
        was = getattr(_local, "busy", False)
        _local.busy = True
        try:
            files = {rel: sha_file(os.path.join(self.root, rel)) for rel in sorted(self.files)}
            listings = {rel: sha_listing(os.path.join(self.root, rel)) for rel in sorted(self.dirs)}
            listed = []
            for (rel, argv) in self.git_listings:
                listed.append({"cwd": rel, "argv": list(argv), "sha": git_listing_sha(os.path.join(self.root, rel), list(argv))})
        finally:
            _local.busy = was
        return {"files": {k: v for k, v in files.items() if v is not None}, "listings": listings, "git_listings": listed,
                "checkout": checkout_digest(self.root) if self.unseen and not inputs else None,
                "git": git_version() if self.git else None}


def _audit(event: str, args: tuple) -> None:
    stack = getattr(_local, "stack", None)
    if not stack or getattr(_local, "busy", False):
        return
    _local.busy = True
    try:
        for rec in list(stack):
            rec.audit(event, args)
    finally:
        _local.busy = False


_hooked: list[bool] = []


def _install_hook() -> None:
    if not _hooked:
        _hooked.append(True)
        sys.addaudithook(_audit)


def matches(manifest: dict, root: str | os.PathLike[str], any_python: bool = False) -> bool:
    """Whether every input of a variant's manifest still holds under `root`: each file re-hashed by a plain open and each
    listing re-listed in this process (once per path), so the caller's own recording holds what decided the lookup. A variant
    whose files name the interpreter that built it (`names_python`) holds only for that interpreter, unless `any_python`."""
    if manifest.get("root") not in (None, os.fspath(root)):
        return False
    if not any_python and manifest.get("names_python") and manifest.get("python") != sys.executable:
        return False
    for rel, sha in manifest.get("files", {}).items():
        if sha_file(os.path.join(root, rel)) != sha:
            return False
    for rel, sha in manifest.get("listings", {}).items():
        if sha_listing(os.path.join(root, rel)) != sha:
            return False
    for row in manifest.get("git_listings", []):
        if git_listing_sha(os.path.join(root, row["cwd"]), row["argv"]) != row["sha"]:
            return False
    if manifest.get("checkout") is not None and checkout_digest(root) != manifest["checkout"]:
        return False
    return manifest.get("git") is None or git_version() == manifest["git"]


def _mtime(path: Path) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


def lookup(base: str, root: str | os.PathLike[str], any_python: bool = False) -> Path | None:
    """The variant dir of `base` whose inputs all match under `root`, touched once per process; None is a miss."""
    folder = store_root() / base
    try:
        names = sorted((n for n in os.listdir(folder) if not n.startswith(".")), key=lambda n: -_mtime(folder / n))
    except (FileNotFoundError, NotADirectoryError):
        return None
    for name in names:
        try:
            manifest = json.loads((folder / name / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if matches(manifest, root, any_python):
            entry = folder / name
            if str(entry) not in _touched:
                _touched.add(str(entry))
                try:
                    os.utime(entry)
                except OSError:
                    pass
            return entry
    return None


# --- the publish, the prune, the hand-out ------------------------------------------------------------------------------------

def make_read_only(path: str | os.PathLike[str]) -> None:
    """Take the write bits off every file and directory under `path` (a link keeps its own)."""
    for here, dirs, files in os.walk(path, topdown=False):
        for name in [*(os.path.join(here, f) for f in files), *(os.path.join(here, d) for d in dirs), here]:
            if not os.path.islink(name):
                os.chmod(name, os.lstat(name).st_mode & ~0o222)


def forms(path: str | os.PathLike[str]) -> list[str]:
    """A path as given and as resolved (macOS /var is /private/var): a tree may name either."""
    return list(dict.fromkeys((os.path.abspath(path), os.path.realpath(path))))


def scan_names(src: str | os.PathLike[str], root: str | os.PathLike[str], build: str | os.PathLike[str]) -> dict:
    """What the files of a built tree (a link by its target) name: the repo `root`'s path (`names_root`), the build dir `build`
    (`names_build`, the text files; `binary`, the first file with a NUL byte that names it). `.git/objects` is skipped."""
    roots, builds = [p.encode() for p in forms(root)], [p.encode() for p in forms(build)]
    out: dict = {"names_root": False, "names_build": [], "names_python": [], "binary": None}
    py = sys.executable.encode() if sys.executable else b""
    for here, dirs, files in os.walk(src):
        if os.path.relpath(here, src) == ".git":
            dirs[:] = [d for d in dirs if d != "objects"]
        for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(here, d)))]:
            full = os.path.join(here, name)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            if os.path.islink(full):
                data = os.fsencode(os.readlink(full))
            else:
                with open(full, "rb") as fh:
                    data = fh.read()
            if any(r in data for r in roots):
                out["names_root"] = True
            if py and py in data and b"\0" not in data:
                out["names_python"].append(rel)
            if any(b in data for b in builds):
                if b"\0" in data and not os.path.islink(full):
                    out["binary"] = out["binary"] or rel
                else:
                    out["names_build"].append(rel)
    return out


def rewrite(base: str | os.PathLike[str], rels: list[str], old: list[str], new: str) -> None:
    """In each `rels` file under `base` (a link: its target) put `new` for every form in `old`."""
    for rel in rels:
        full = os.path.join(base, rel)
        if os.path.islink(full):
            target = os.readlink(full)
            for o in old:
                target = target.replace(o, new)
            os.unlink(full)
            os.symlink(target, full)
            continue
        with open(full, "rb") as fh:
            data = fh.read()
        for o in old:
            data = data.replace(o.encode(), new.encode())
        mode = os.stat(full).st_mode
        os.chmod(full, mode | 0o200)
        with open(full, "wb") as fh:
            fh.write(data)
        os.chmod(full, mode)


def idle(entry: str | os.PathLike[str], now: float) -> bool:
    """True when `entry` is idle over PRUNE_AGE_S; one already gone is not (another publisher pruned it first)."""
    try:
        return now - os.stat(entry).st_mtime > PRUNE_AGE_S
    except FileNotFoundError:
        return False


def _discard(entry: Path) -> None:
    """Move an idle entry into the prune dir and remove it there (write bits back first)."""
    gone = prune_root()
    gone.mkdir(parents=True, exist_ok=True)
    target = gone / f"{entry.parent.name}-{entry.name}-{os.getpid()}-{time.time_ns()}"
    try:
        os.rename(entry, target)
    except FileNotFoundError:
        return
    except OSError:
        target = entry
    remove_tree(target)


def prune(root: str | os.PathLike[str], keep: str, now: float | None = None) -> None:
    """Under the publisher's lock: remove each other entry idle over PRUNE_AGE_S, a variant of `<root>/<base>/` or an entry
    `<root>/<key>/` with a `manifest.json`. An entry goes only under its own `<name>.lock` taken without waiting (a reader or a
    builder holds it: skipped) and looked at again under it; a `<key>.tmp-*` an older builder left is removed."""
    root = Path(root)
    when = time.time() if now is None else now
    for child in sorted(root.iterdir()):
        name = child.name
        if name.startswith(".") or name.endswith(".lock") or not child.is_dir() or name == keep or name.startswith(keep + ".tmp-"):
            continue
        if ".tmp-" in name:
            if idle(child, when):
                remove_tree(child)
            continue
        try:
            fd = os.open(root / f"{name}.lock", os.O_CREAT | os.O_RDWR, 0o644)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue  # in use: the next publish looks again
            if (child / "manifest.json").is_file():
                if idle(child, when):
                    _discard(child)
                continue
            for variant in sorted(child.iterdir()):
                if variant.is_dir() and idle(variant, when):
                    _discard(variant)
            if not any(child.iterdir()):
                child.rmdir()
        finally:
            os.close(fd)


def publish(built: str | os.PathLike[str], entry: str | os.PathLike[str], lock: str | os.PathLike[str],
            manifest: dict | None = None) -> bool:
    """Make the build dir `built` (it holds `src/`) the entry `entry`: `ro/` is a clone of `src/` walked read-only and
    `manifest.json` written beside them, then, under the flock on `lock`, one `os.rename` of the wrapper publishes all three (the
    wrapper moves, never `ro/`: a 0555 directory cannot change parent). A text file the manifest lists in `names_build` names the
    build dir: it is rewritten to name the entry's `src/` in `src/` and the entry's `ro/` in `ro/`. An entry already there is a
    hit: nothing is replaced, and `built` is removed. True when this call published; a publish prunes (`prune`)."""
    built, entry, lock = Path(built), Path(entry), Path(lock)
    manifest = dict(manifest or {})
    names = list(manifest.get("names_build", []))
    src = built / "src"
    if names:
        rewrite(src, names, forms(src), str(entry / "src"))
    clone(src, built / "ro")
    if names:
        rewrite(built / "ro", names, [str(entry / "src")], str(entry / "ro"))
    make_read_only(built / "ro")
    (built / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=1), encoding="utf-8")
    entry.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if entry.exists():
            remove_tree(built)
            return False
        try:
            os.rename(built, entry)
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                remove_tree(built)
                return False
            if exc.errno in (errno.EXDEV, errno.ENOTSUP):
                raise CloneRefused(f"cannot move {built} to {entry}: {exc.strerror}") from exc
            raise
        os.utime(entry)
        prune(lock.parent, lock.name[:-len(".lock")])
        return True
    finally:
        os.close(fd)


def _clonefile(src: str, dst: str) -> int:
    """`clonefile(2)` of `src` to the absent `dst`: 0, else the errno. A name of its own, so a test stubs the call."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    libc.clonefile.restype = ctypes.c_int
    return 0 if libc.clonefile(os.fsencode(src), os.fsencode(dst), 0) == 0 else ctypes.get_errno()


def _clone_one(src: Path, dst: Path) -> None:
    if sys.platform == "darwin":
        code = _clonefile(str(src), str(dst))
        if code == 0:
            return
        if code == errno.EEXIST:
            raise HandOutRefused(f"{dst}: a path appeared there while {src} was handed out")
        if code in (errno.EXDEV, errno.ENOTSUP):
            raise CloneRefused(f"cannot clone {src} to {dst}: {os.strerror(code)} (no silent copy)")
        raise OSError(code, os.strerror(code), f"{src} -> {dst}")
    subprocess.run(["cp", "-a", "--reflink=auto", str(src), str(dst)], check=True, capture_output=True)


def _plan(entry: Path, dest: Path, whole: Path) -> list[tuple[Path, Path]]:
    """The clones that hand `entry` into the existing dir `dest`: one per name the dest lacks, a descent into a directory both
    hold (never `.git`); anything else is a path the entry holds and is refused by name. Nothing is written."""
    out: list[tuple[Path, Path]] = []
    for name in sorted(os.listdir(entry)):
        s, d = entry / name, dest / name
        if not os.path.lexists(d):
            out.append((s, d))
        elif name != ".git" and s.is_dir() and not s.is_symlink() and d.is_dir() and not d.is_symlink():
            out += _plan(s, d, whole)
        else:
            raise HandOutRefused(f"{d}: a path the entry holds ({whole})")
    return out


def clone(entry: str | os.PathLike[str], dest: str | os.PathLike[str]) -> Path:
    """Hand `entry` out at `dest`. An absent `dest` is one clone of the entry (2 events at any size). An existing directory takes
    the entry's paths it lacks and keeps its own files untracked (a merge walk, two passes: the first writes nothing); a path the
    entry holds in it, a `.git` among them, is `HandOutRefused` before any write. A refused clone (EXDEV, ENOTSUP) is
    `CloneRefused`. The files a sibling `manifest.json` lists in `names_build` get `dest` written into them."""
    entry, dest = Path(entry), Path(dest)
    if not os.path.lexists(dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        _clone_one(entry, dest)
        planned = [dest]
    elif dest.is_dir() and not dest.is_symlink():
        planned = []
        for src, dst in _plan(entry, dest, entry):
            _clone_one(src, dst)
            planned.append(dst)
    else:
        raise HandOutRefused(f"{dest}: not a directory the entry can be handed into ({entry})")
    try:
        record = json.loads((entry.parent / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    named = record.get("names_build", [])
    if named:
        rewrite(dest, named, forms(entry), str(dest))
    here, then = sys.executable, record.get("python")
    if record.get("names_python") and then and here and then != here:
        rewrite(dest, record["names_python"], [then], here)  # a stub's `#!` names the interpreter of the run that built it
    return dest


# --- one call: lookup, else build and publish --------------------------------------------------------------------------------

class Resolved:
    """What `resolve` returns: the variant dir, `built` or `hit`, the variant's `<base12>/<variant12>` and whether it is a
    checkout-digest variant."""

    def __init__(self, entry: Path, how: str, key: str, checkout: bool, manifest: dict) -> None:
        self.entry, self.how, self.key, self.checkout, self.manifest = entry, how, key, checkout, manifest


def _read(entry: Path) -> dict:
    return json.loads((entry / "manifest.json").read_text(encoding="utf-8"))


def resolve(base: str, root: str | os.PathLike[str], builder: object, *, inputs: bool = False, env: dict[str, str] | None = None,
            where: str = "") -> Resolved:
    """The entry of `base`: the variant whose recorded inputs all match `root` (a hit), else `builder(src)` runs once, in
    `<DEVKIT_FIXTURE_BUILD>/<base>-<pid>/src/` with `env` applied, its inputs recorded, and one `publish` makes the variant. The
    line `built|hit <base12>/<variant12>` goes to DEVKIT_FIXTURE_BUILT. `inputs` says the caller named `inputs=`, which stand in
    for the checkout digest of a read the layer cannot see."""
    root = Path(os.path.realpath(root))
    found = lookup(base, root)
    if found is not None:
        manifest = _read(found)
        key = f"{base[:12]}/{found.name[:12]}"
        built_line("hit", key, manifest.get("checkout") is not None)
        return Resolved(found, "hit", key, manifest.get("checkout") is not None, manifest)
    store = store_root()
    wrapper = build_root() / f"{base}-{os.getpid()}"
    remove_tree(wrapper)
    older = lookup(base, root, any_python=True)
    if older is not None:  # built under another interpreter: the same tree, its stubs naming this one, is a variant of its own
        manifest = _read(older)
        clone(older / "src", wrapper / "src")
        manifest.update(python=sys.executable, built_at=str(wrapper / "src"))
        entry = store / base / sha_bytes((older.name + sys.executable).encode())[:ID]
        publish(wrapper, entry, store / f"{base}.lock", manifest)
        key = f"{base[:12]}/{entry.name[:12]}"
        built_line("hit", key, manifest.get("checkout") is not None)
        return Resolved(entry, "hit", key, manifest.get("checkout") is not None, manifest)
    src = wrapper / "src"
    src.mkdir(parents=True)
    saved = {k: os.environ.get(k) for k in (env or {})}
    try:
        os.environ.update(env or {})
        with Recording(root, (str(build_root()), str(store))) as rec:
            builder(src)  # type: ignore[operator]
    except BaseException:
        remove_tree(wrapper)
        raise
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    manifest = rec.manifest(inputs)
    scan = scan_names(src, root, src)
    if scan["binary"]:
        remove_tree(wrapper)
        raise ValueError(f"{where + ': ' if where else ''}build_once: the built tree names its build dir in {scan['binary']}, a "
                         "binary file: write it from the test or build it per test (#build-once, standards/testing.md)")
    digest = sha_bytes(json.dumps(manifest, sort_keys=True).encode())[:ID]
    variant = f"{digest}-{sha_bytes(str(root).encode())[:12]}" if scan["names_root"] else digest
    manifest.update(kind="git", base=base, root=str(root) if scan["names_root"] else None, names_build=sorted(scan["names_build"]),
                    names_python=sorted(scan["names_python"]), python=sys.executable, built_at=str(src))
    entry = store / base / variant
    published = publish(wrapper, entry, store / f"{base}.lock", manifest)
    key = f"{base[:12]}/{digest[:12]}"
    built_line("built" if published else "hit", key, manifest["checkout"] is not None)
    return Resolved(entry, "built" if published else "hit", key, manifest["checkout"] is not None, manifest)
