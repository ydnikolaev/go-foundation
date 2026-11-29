#!/usr/bin/env python3
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
"""deps: Node dependencies keyed by lockfile content, reused, linked from a key-named shared tree, or installed once per key.

    deps.py ensure <dir>... | --tracked   settle each install dir: reused, linked or installed (one `deps:<dir>` row each)
    deps.py key <dir>                     the 16-hex key of the dir (lockfile, package.json, node -v, platform, pnpm layout settings, file: dirs)
    deps.py local <dir>                   0 when a shared node_modules keeps every read inside the checkout, else 1
    deps.py writers <dir>                 0 when nothing a gate runs writes inside node_modules, else 1
    deps.py sweep                         remove the key trees unused for KEEP_S, then the least recently used over CAP_BYTES

An install dir is a dir with a `package-lock.json` (else a `pnpm-lock.yaml`). Its key is sha256 over the lockfile bytes, the
`package.json` bytes, `node -v` and `sys.platform` + machine, plus, only when its pnpm-workspace.yaml sets one, the layout settings (virtualStoreType,
enableGlobalVirtualStore, packageExtensions, publicHoistPattern: FB-1413). A real `node_modules` whose `.kit-deps-key` equals the key is `reused`.
In a linked worktree, when `local` and `writers` hold, the dir's `node_modules` becomes a symlink to `<git common dir>/kit/deps/<key>/
node_modules`, a tree built once, in place, under the key's flock, stamped last, and never written after: `linked` (the first lane at a
key `installed` it, `where: key`). Else the lockfile's install runs in the dir's own tree (`where: tree`, in a linked worktree with
`why`): npm ci --prefer-offline --no-audit --no-fund (pnpm install --frozen-lockfile --prefer-offline). No install ever runs with a
symlinked `node_modules` in place. Both static tests read text only (no node needed): `local` (workspaces, file:/link:/workspace: specs,
the lockfile's local entries, lifecycle scripts, .npmrc; a file: tarball the lockfile pins by integrity is none, and a key build copies
it; so is a file: directory inside the install dir: its tracked and unignored files join the key by content, and the key build copies
them to where the spec names them and runs `npm ci --install-links`, so a change in that dir is a new key) and `writers` (a vite, vitest or astro package with no `cacheDir` outside node_modules, an astro package whose own top-level
`cacheDir` (not vite's) is not set outside it, a vitest package at major 5 or later whose `fsModuleCachePath` is not set outside it
(or `fsModuleCache` not false), a nuxt package whose nuxt.config leaves vite's `cacheDir` or the `buildDir` there, a `tsBuildInfoFile`
under node_modules, a pnpm install dir off pnpm's global virtual store). A pnpm install dir (`pnpm-lock.yaml` and no `package-lock.json`)
never links: one whose pnpm-workspace.yaml sets `virtualStoreType: global` (or `enableGlobalVirtualStore: true`), on a pnpm that reads it,
is shared by pnpm itself, so every tree runs the install in its own dir (`where: pnpm-global`, DK-284); any other keeps its real dir and
installs in place, reason `pnpm`, and `writers` names the knob. A postinstall made only of `nuxt prepare` (`nuxi prepare`)
writes the project's buildDir, not node_modules: the dir links, the key build drops it, and the lane runs it after the link with
JITI_FS_CACHE=false. A per-run scratch dir (vite's `.vite-temp`) is not a write to a key tree. A key tree outlives the lanes that link it:
each build, link and reuse through a link touches `<key>/.used`; `sweep` removes a tree unused for KEEP_S (7 days), then, while the
trees pass CAP_BYTES (sizes measured once into `<key>/.size`), the least recently used first; a key tree is kept by its last use alone. Rows go to <git common dir>/kit/runs.jsonl under its flock;
stderr says `kit deps: <dir> <outcome> <key>`. Stdlib only, python3 >= 3.9, POSIX."""
from __future__ import annotations

import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time

TAG = "kit deps:"
STAMP = ".kit-deps-key"
LOCKS = {"package-lock.json": ("npm", ("ci", "--prefer-offline", "--no-audit", "--no-fund")),
         "pnpm-lock.yaml": ("pnpm", ("install", "--frozen-lockfile", "--prefer-offline"))}
DEPS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
LOCAL_SPECS = ("file:", "link:", "workspace:", "portal:", "./", "../", "/", "~/")
SCRIPTS = ("preinstall", "install", "postinstall", "prepare")
BUILDERS = ("vite", "vitest", "astro")
CONFIGS = ("vite.config.*", "vitest.config.*", "vitest.workspace.*", "astro.config.*")
WRITER_DIRS = (".vite", ".vitest-cache", ".astro", ".cache", ".tmp", ".vite-check-*")
# per-run tool scratch at node_modules top level, not a write to the kept tree: vite bundles its config into `.vite-temp` on
# every run, whatever `cacheDir` says, and unlinks the file after (FB-1372)
SCRATCH_DIRS = (".vite-temp",)
# a root postinstall made only of this writes the project's buildDir (`.nuxt`), never node_modules (FB-1374)
NUXT_PREPARE = re.compile(r"(nuxt|nuxi) +prepare\Z")
# nuxt.config knobs that keep a nuxt package's writes out of node_modules: @nuxt/vite-builder puts vite's cache in
# node_modules/.cache/vite unless `vite.cacheDir`, and @nuxt/kit moves a non-dev build to node_modules/.cache/nuxt/.nuxt unless `buildDir`
NUXT_KNOBS = ("cacheDir", "buildDir")
# vitest 5 persists transformed modules in `searchForWorkspaceRoot(root)/node_modules/.vitest-cache/<sha1>` (about 2 000 files) unless
# `test.fsModuleCachePath` points elsewhere or `test.fsModuleCache` is false (2026-11-28 probe, cli-api.js:5944,5968; vitest 4 writes none)
VITEST_CACHE_FROM = 5
# pnpm's own sharing of many checkouts (pnpm.io/global-virtual-store): one of these top-level pnpm-workspace.yaml settings, from the
# pnpm that reads it, makes node_modules only links into `<store>/links`, so each tree installs in its own dir in seconds and is never
# linked (DK-284, 2026-11-28 pnpm global store probe). `virtualStoreType` wins when both are set (pnpm.io/settings/node-modules).
PNPM_GLOBAL = (("virtualStoreType", "global", (11, 23, 0)), ("enableGlobalVirtualStore", "true", (10, 12, 1)))
PNPM_KNOB = "no-pnpm-global-store (pnpm-workspace.yaml: virtualStoreType: global, standards/speed.md#node-deps)"
# pnpm-workspace.yaml settings that change what `pnpm install` lays out in node_modules: a change to one is a new key, so a stale install
# is not `reused` (FB-1413). Other settings and comments in the file leave the key alone.
PNPM_LAYOUT = frozenset(("virtualStoreType", "enableGlobalVirtualStore", "packageExtensions", "publicHoistPattern"))
TARBALLS = (".tgz", ".tar.gz")
INSTALL_TIMEOUT = 900
LOCAL_MARKER_DAYS = 14
KEEP_S = 7 * 86400  # a key tree lives while some checkout used it within this long, linked or not
CAP_BYTES = 10 * 2**30  # the key trees of one repo together; over it the least recently used go first
USED = ".used"  # <key>/.used: its mtime is the tree's last use (built, linked, or reused through a link)
SIZE = ".size"  # <key>/.size: the tree's bytes on disk, measured once
KEY_RE = re.compile(r"[0-9a-f]{16}\Z")


class Fail(Exception):
    pass


def git(*args: str, cwd: str | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if proc.returncode != 0:
        raise Fail(f"{TAG} git {' '.join(args)} failed here")
    return proc.stdout.strip()


class Repo:
    """The checkout of the working directory: its top, its git common dir (every worktree's), and whether it is a linked worktree."""

    def __init__(self, cwd: str | None = None) -> None:
        self.top = os.path.realpath(git("rev-parse", "--show-toplevel", cwd=cwd))
        self.common = os.path.realpath(os.path.join(self.top, git("rev-parse", "--git-common-dir", cwd=self.top)))
        self.linked = os.path.realpath(git("rev-parse", "--absolute-git-dir", cwd=self.top)) != self.common
        self.root = os.path.join(self.common, "kit", "deps")  # the key trees, their locks and markers

    def tree(self, key: str) -> str:
        return os.path.join(self.root, key)

    def nm(self, key: str) -> str:
        return os.path.join(self.root, key, "node_modules")


def lockfile(folder: str) -> str | None:
    """The lockfile name that makes `folder` an install dir (package-lock.json first), else None."""
    return next((name for name in LOCKS if os.path.isfile(os.path.join(folder, name))), None)


def read(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return b""


def node_version() -> str:
    try:
        return subprocess.run(["node", "-v"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.strip()
    except OSError:
        return ""


def layout_settings(folder: str) -> str:
    """The text of the pnpm-workspace.yaml settings that change the node_modules layout (`PNPM_LAYOUT`), each with its indented block,
    in file order, comments and blank lines dropped; "" when the file or all of them are absent. Text only, no yaml parser: a setting is
    a top-level `name:` line, its block the lines after it that are indented, a `- item` at column 0, blank or a comment."""
    out: list[str] = []
    keep = False
    for line in read(os.path.join(folder, "pnpm-workspace.yaml")).decode("utf-8", "replace").splitlines():
        if line[:1] not in (" ", "\t", "-", "#", ""):
            head = re.match(r"""(?:(['"])(\w+)\1|(\w+))\s*:""", line)
            keep = bool(head) and (head.group(2) or head.group(3)) in PNPM_LAYOUT
        if keep and line.strip() and not line.lstrip().startswith("#"):
            out.append(re.sub(r"\s+#.*$", "", line).rstrip())
    return "\n".join(out)


def key(folder: str) -> str:
    """The content key of an install dir: sha256 over the lockfile, package.json, `node -v` and the platform, then (only when there is
    one) the pnpm-workspace.yaml layout settings (`layout_settings`), then each `file:` dir it depends on (`file_dirs`): its path, and
    each file's name and content in sorted order. Hex 16."""
    digest = hashlib.sha256()
    name = lockfile(folder)
    for blob in (read(os.path.join(folder, name)) if name else b"", read(os.path.join(folder, "package.json")),
                 node_version().encode(), f"{sys.platform} {platform.machine()}".encode()):
        digest.update(hashlib.sha256(blob).digest())
    layout = layout_settings(folder)
    if layout:  # FB-1413: no such setting, no extra input: a key built before this change stays valid
        digest.update(hashlib.sha256(b"pnpm-workspace.yaml\0" + layout.encode()).digest())
    for path, files in sorted(file_dirs(folder).items()):
        digest.update(hashlib.sha256(path.encode()).digest())
        for rel in files:
            digest.update(hashlib.sha256(rel.encode() + b"\0" + read(os.path.join(folder, path, rel))).digest())
    return digest.hexdigest()[:16]


def package(path: str):
    try:
        data = json.loads(read(path).decode("utf-8") or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def nuxt_prepare(data) -> str | None:
    """The bin (`nuxt` or `nuxi`) when a package's only install script is a postinstall made of `nuxt prepare` or `nuxi prepare`, else
    None: it writes the project's buildDir, never node_modules, so the dir may share a key tree and each lane runs it (FB-1374)."""
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict) or [name for name in SCRIPTS if name in scripts] != ["postinstall"]:
        return None
    got = NUXT_PREPARE.match(str(scripts["postinstall"]).strip())
    return got.group(1) if got else None


def pnpm_workspace(path: str) -> bool:
    """True when a pnpm-workspace.yaml has a non-empty top-level `packages:` list. pnpm 10 and later also keep plain settings there
    (allowBuilds, packageExtensions, virtual store options), so the file alone is no workspace. Text only, no yaml parser: `packages:`
    at column 0 followed by a `- item` line, or an inline `[..]` with an item."""
    lines = read(path).decode("utf-8", "replace").splitlines()
    for at, line in enumerate(lines):
        match = re.match(r"packages\s*:(.*)$", line)
        if not match:
            continue
        inline = match.group(1).split(" #")[0].strip()
        if inline:
            return inline.startswith("[") and bool(inline.strip("[]").strip())
        for rest in lines[at + 1:]:
            if not rest.strip() or rest.lstrip().startswith("#"):
                continue
            return bool(re.match(r"\s*-\s+[^\s#]", rest))
    return False


def pnpm_version() -> str:
    """`pnpm --version` of the pnpm on PATH, else ""."""
    try:
        return subprocess.run(["pnpm", "--version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def pnpm_store(folder: str) -> tuple[str, str] | None:
    """(file, reason) of what keeps the pnpm install dir `folder` off pnpm's global virtual store, else None (pnpm shares its tree):
    no top-level `virtualStoreType: global` (or `enableGlobalVirtualStore: true`) in its pnpm-workspace.yaml is `PNPM_KNOB`; a pnpm older
    than the spelling needs (`packageManager` of package.json, else the pnpm on PATH) is `pnpm-too-old-for-global-store`. Text only."""
    values: dict[str, str] = {}
    for line in read(os.path.join(folder, "pnpm-workspace.yaml")).decode("utf-8", "replace").splitlines():
        got = re.match(r"""(virtualStoreType|enableGlobalVirtualStore)\s*:\s*(['"]?)([^'"\s#]*)\2\s*(?:#.*)?$""", line)
        if got:
            values.setdefault(got.group(1), got.group(3))
    chosen = next(((name, want, since) for name, want, since in PNPM_GLOBAL if name in values), None)
    if chosen is None or values[chosen[0]] != chosen[1]:
        return os.path.join(folder, "pnpm-workspace.yaml"), PNPM_KNOB
    path = os.path.join(folder, "package.json")
    manager = (package(path) or {}).get("packageManager")
    spec = manager[len("pnpm@"):] if isinstance(manager, str) and manager.startswith("pnpm@") else pnpm_version()
    have = re.match(r"v?(\d+)\.(\d+)\.(\d+)", spec.strip())
    if have is None or tuple(int(n) for n in have.groups()) < chosen[2]:
        return path, (f"pnpm-too-old-for-global-store ({spec.split('+')[0] or 'no pnpm'}: virtualStoreType needs pnpm 11.23.0, "
                      "enableGlobalVirtualStore 10.12.1)")
    return None


def pnpm_global(folder: str) -> bool:
    """True when `folder` is a pnpm install dir on pnpm's global virtual store: pnpm shares it, devkit links nothing (DK-284)."""
    return lockfile(folder) == "pnpm-lock.yaml" and pnpm_store(folder) is None


def literal(text: str, knob: str) -> str | None:
    """The value of the first `knob: '<string>'` in config text (a quoted literal only), else None."""
    got = re.search(rf"""\b{knob}\s*:\s*(['"`])([^'"`]*)\1""", text)
    return got.group(2) if got else None


def without_block(text: str, key: str) -> str:
    """`text` with each `key: { ... }` object (braces balanced, quoted strings skipped) cut out: astro's own `cacheDir` sits at the top
    level of its config, vite's inside `vite: { ... }`, and the two are different knobs."""
    out, at = [], 0
    for head in re.finditer(rf"\b{key}\s*:\s*\{{", text):
        if head.start() < at:
            continue
        depth, i, quote = 1, head.end(), ""
        while i < len(text) and depth:
            char = text[i]
            if quote:
                quote = "" if char == quote else quote
                i += 2 if char == "\\" else 1
                continue
            quote = char if char in "'\"`" else ""
            depth += (char == "{") - (char == "}")
            i += 1
        out.append(text[at:head.start()])
        at = i
    return "".join(out) + text[at:]


def major(spec: str) -> int | None:
    """The highest major a dependency spec allows, read as text (`^5.1.0` is 5, `>=4 <6` is 6, `4.x || 5.x` is 5), None for a spec with no
    number (`latest`, `*`): an unknown major counts as the newest."""
    nums = [int(n) for n in re.findall(r"(?<![\w.])\d+", spec)]
    return max(nums) if nums else None


def lists(data, name: str, from_major: int) -> bool:
    """True when a package.json dict lists `name` in a dependency field at a major of `from_major` or later (no number counts)."""
    for field in DEPS:
        specs = data.get(field) if isinstance(data, dict) else None
        spec = specs.get(name) if isinstance(specs, dict) else None
        if isinstance(spec, str) and (major(spec) is None or major(spec) >= from_major):
            return True
    return False


def ancestors(folder: str, top: str) -> list[str]:
    """`folder` and each dir above it up to `top` (real paths)."""
    out, here = [], os.path.realpath(folder)
    while True:
        out.append(here)
        if here == top or os.path.dirname(here) == here or not here.startswith(top):
            return out
        here = os.path.dirname(here)


def file_path(spec: str) -> str | None:
    """The normalized path a `file:` spec names when it stays inside the install dir (not the dir itself), else None."""
    if not spec.startswith("file:") or spec.startswith("file://"):
        return None
    path = os.path.normpath(spec[len("file:"):])
    if path == "." or os.path.isabs(path) or path == ".." or path.startswith(".." + os.sep):
        return None
    return path


def tarball(spec: str) -> str | None:
    """The normalized path of a `file:` spec naming a .tgz or .tar.gz inside the install dir, else None."""
    path = file_path(spec)
    return path if path and path.endswith(TARBALLS) else None


def listed(target: str) -> list[str]:
    """The files of the dir `target` that git tracks or would add (untracked, not ignored), relative to it and sorted, none under a
    `node_modules`. Empty when an entry is a symlink (a copy would follow it out of the dir) or the dir has no file."""
    names = [n for n in git("ls-files", "-z", "-co", "--exclude-standard", cwd=target).split("\0")
             if n and "node_modules" not in n.split("/")]
    if any(os.path.islink(os.path.join(target, n)) for n in names):
        return []
    return sorted(n for n in names if os.path.isfile(os.path.join(target, n)))


def file_dirs(folder: str) -> dict[str, list[str]]:
    """{path: files} for each `file:` dependency in the package.json of `folder` that names a directory inside it (a package.json in
    it, its real path inside `folder`): `listed` files, relative to that dir. Such a dir is content the key hashes and the key build
    copies, so a shared node_modules reads nothing outside this checkout through it. A `file:` dir elsewhere is not one."""
    data = package(os.path.join(folder, "package.json"))
    out: dict[str, list[str]] = {}
    base = os.path.realpath(folder)
    for field in DEPS if data is not None else ():
        specs = data.get(field)
        for spec in specs.values() if isinstance(specs, dict) else ():
            path = file_path(spec) if isinstance(spec, str) else None
            if path is None or path in out or path.endswith(TARBALLS) or path.split(os.sep)[0] == "node_modules":
                continue
            target = os.path.join(folder, path)
            if os.path.isfile(os.path.join(target, "package.json")) and (os.path.realpath(target) + os.sep).startswith(base + os.sep):
                files = listed(target)
                if files:
                    out[path] = files
    return out


def lock_reads(folder: str, dirs: frozenset[str] | set[str] = frozenset()) -> tuple[bool, set[str]]:
    """Read the lockfile of `folder` as text: (whether it names a local entry, the tarball paths it pins by `integrity`). A `file:`
    tarball whose resolution carries an integrity is content the lockfile, and so the key, already pins: not a local entry (FB-1373).
    A link or `file:` entry that names one of `dirs` (the `file_dirs` paths) is no local entry either: the key hashes that dir."""
    name = lockfile(folder)
    if not name:
        return False, set()
    text = read(os.path.join(folder, name)).decode("utf-8", "replace")
    pinned: set[str] = set()
    if name == "package-lock.json":
        try:
            stack = [json.loads(text)]
        except ValueError:
            return bool(re.search(r'"link"\s*:\s*true|"(?:resolved|version)"\s*:\s*"(?:file|link):', text)), pinned
        found = False
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            if not isinstance(node, dict):
                continue
            stack.extend(node.values())
            if node.get("link") is True and os.path.normpath(str(node.get("resolved") or "?")) not in dirs:
                found = True
            for field in ("resolved", "version"):
                spec = node.get(field)
                if isinstance(spec, str) and spec.startswith(("file:", "link:")):
                    path = tarball(spec)
                    if path and isinstance(node.get("integrity"), str) and node["integrity"]:
                        pinned.add(path)
                    elif file_path(spec) not in dirs:
                        found = True
        return found, pinned
    for resolution in re.findall(r"resolution:\s*\{([^}]*)\}", text):
        if re.search(r"(?:^|[\s,])integrity:\s*\S", resolution):
            pinned.update(p for p in (tarball(s) for s in re.findall(r"""tarball:\s*['"]?(file:[^\s'"(){},]+)""", resolution)) if p)
    specs = re.findall(r"""(?:^|[\s'"@(])((?:link|file):[^\s'"(){},:]*)""", text, re.M)
    return any(tarball(spec) not in pinned and file_path(spec) not in dirs for spec in specs), pinned


def local(folder: str, top: str | None = None) -> list[tuple[str, str]]:
    """(file, reason) of everything that makes a shared node_modules read outside this checkout: `workspace`, `local-dep`,
    `install-script`, `npmrc`. Read as text; empty when the dir is shareable. A `file:` tarball inside the dir that the lockfile
    pins by integrity is not a local dep (FB-1373); nor is a `file:` dir inside the install dir (`file_dirs`: the key hashes its
    content, the key build copies it); a `file:` dir elsewhere is. A postinstall made only of `nuxt prepare` is no install
    script (FB-1374)."""
    top = top or Repo().top
    dirs = file_dirs(folder)
    lock_local, pinned = lock_reads(folder, set(dirs))
    found = []
    for here in ancestors(folder, top):
        data = package(os.path.join(here, "package.json"))
        if data is not None and data.get("workspaces"):
            found.append((os.path.join(here, "package.json"), "workspace"))
        if pnpm_workspace(os.path.join(here, "pnpm-workspace.yaml")):
            found.append((os.path.join(here, "pnpm-workspace.yaml"), "workspace"))
    path = os.path.join(folder, "package.json")
    data = package(path)
    if data is None:
        found.append((path, "local-dep"))
    else:
        for field in DEPS:
            specs = data.get(field)
            if isinstance(specs, dict) and any(isinstance(v, str) and v.startswith(LOCAL_SPECS) and tarball(v) not in pinned
                                               and file_path(v) not in dirs for v in specs.values()):
                found.append((path, "local-dep"))
                break
        scripts = data.get("scripts")
        if isinstance(scripts, dict) and any(name in scripts for name in SCRIPTS) and nuxt_prepare(data) is None:
            found.append((path, "install-script"))
    if lock_local:
        found.append((os.path.join(folder, lockfile(folder) or ""), "local-dep"))
    if os.path.exists(os.path.join(folder, ".npmrc")):
        found.append((os.path.join(folder, ".npmrc"), "npmrc"))
    return found


def packages_under(folder: str) -> list[str]:
    """Every dir under `folder` (itself included) with a package.json or a tsconfig, skipping node_modules, dot dirs and dirs with
    an install of their own."""
    out = []
    for here, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d != "node_modules" and not d.startswith(".")
                         and lockfile(os.path.join(here, d)) is None)
        out.append(here)
    return out


def writers(folder: str) -> list[tuple[str, str]]:
    """(file, reason) of everything a gate may write inside node_modules: a vite, vitest or astro package whose config sets no
    `cacheDir` (or one under node_modules), an astro package with no top-level `cacheDir` of its own outside node_modules (vite's does not move
    `node_modules/.astro`), a vitest package at major 5 or later with no `fsModuleCachePath` outside node_modules (or `fsModuleCache: false`),
    a nuxt package whose nuxt.config sets no `cacheDir` or `buildDir` (or one under
    node_modules, FB-1374), a `tsBuildInfoFile` under node_modules, a pnpm install dir off pnpm's global virtual store (`pnpm_store`:
    pnpm's own install writes that tree on any `pnpm exec`, DK-284). Read as text; empty when safe."""
    found = []
    gap = pnpm_store(folder) if lockfile(folder) == "pnpm-lock.yaml" else None
    if gap:
        found.append(gap)
    for here in packages_under(folder):
        names = sorted(os.listdir(here))
        data = package(os.path.join(here, "package.json")) if "package.json" in names else None
        if isinstance(data, dict) and any(isinstance(data.get(f), dict) and set(BUILDERS) & set(data[f]) for f in DEPS):
            configs = [n for n in names if any(fnmatch.fnmatch(n, pat) for pat in CONFIGS)]
            if not configs:
                found.append((os.path.join(here, "package.json"), "no-config"))
            texts = {name: read(os.path.join(here, name)).decode("utf-8", "replace") for name in configs}
            for name, text in texts.items():
                got = re.search(r"""cacheDir\s*:\s*(['"`])([^'"`]*)\1""", text)
                if got and "node_modules" in got.group(2):
                    found.append((os.path.join(here, name), "cachedir-in-node_modules"))
                elif not got and not name.startswith("vitest.workspace."):
                    found.append((os.path.join(here, name), "no-cachedir"))
                elif fnmatch.fnmatch(name, "astro.config.*"):  # astro's own `cacheDir`, apart from vite's: the sync step and the build write it
                    own = literal(without_block(text, "vite"), "cacheDir")
                    if own is None:
                        found.append((os.path.join(here, name), "no-astro-cachedir"))
                    elif "node_modules" in own:
                        found.append((os.path.join(here, name), "astro-cachedir-in-node_modules"))
            if configs and all(n.startswith("vitest.workspace.") for n in configs):
                found.append((os.path.join(here, configs[0]), "no-cachedir"))
            if configs and lists(data, "vitest", VITEST_CACHE_FROM):
                moved = [literal(text, "fsModuleCachePath") for text in texts.values()]
                off = any(re.search(r"\bfsModuleCache\s*:\s*false\b", text) for text in texts.values())
                first = next((n for n in configs if n.startswith("vitest.config.")), configs[0])
                if any(m is not None and "node_modules" in m for m in moved):
                    found.append((os.path.join(here, first), "vitest-cache-in-node_modules"))
                elif not off and not any(m is not None for m in moved):
                    found.append((os.path.join(here, first), "no-vitest-cache"))
        if isinstance(data, dict) and any(isinstance(data.get(f), dict) and "nuxt" in data[f] for f in DEPS):
            configs = [n for n in names if fnmatch.fnmatch(n, "nuxt.config.*")]
            if not configs:
                found.append((os.path.join(here, "package.json"), "no-nuxt-config"))
            for name in configs:
                text = read(os.path.join(here, name)).decode("utf-8", "replace")
                for knob in NUXT_KNOBS:
                    got = re.search(rf"""\b{knob}\s*:\s*(['"`])([^'"`]*)\1""", text)
                    if got and "node_modules" in got.group(2):
                        found.append((os.path.join(here, name), f"{knob.lower()}-in-node_modules"))
                    elif not got:
                        found.append((os.path.join(here, name), f"no-{knob.lower()}"))
        for name in names:
            if name.startswith("tsconfig") and name.endswith(".json"):
                text = read(os.path.join(here, name)).decode("utf-8", "replace")
                got = re.search(r'"tsBuildInfoFile"\s*:\s*"([^"]*)"', text)
                if got and "node_modules" in got.group(1):
                    found.append((os.path.join(here, name), "tsbuildinfo-in-node_modules"))
    return found


def written(modules: str) -> list[str]:
    """The writer dirs (`.vite`, `.cache`, `.tmp`, ...) present directly under a node_modules; a scratch dir is never one."""
    try:
        names = os.listdir(modules)
    except OSError:
        return []
    return sorted(n for n in names if n not in SCRATCH_DIRS and any(fnmatch.fnmatch(n, pat) for pat in WRITER_DIRS))


def unscratch(modules: str) -> None:
    """Remove each empty scratch dir directly under a node_modules: a dir a running tool still holds a file in is kept."""
    for name in SCRATCH_DIRS:
        path = os.path.join(modules, name)
        if os.path.isdir(path) and not os.path.islink(path):
            try:
                os.rmdir(path)
            except OSError:
                pass  # not empty: a run is using it, or a killed one left its file; written() ignores it either way


def stamp_of(modules: str) -> str:
    return read(os.path.join(modules, STAMP)).decode("utf-8", "replace").strip()


def outward(modules: str, copies: tuple[str, ...] = ()) -> str | None:
    """The first entry of `modules`, of each `@scope/` dir and of pnpm's `.pnpm/*/node_modules/` that is a symlink resolving outside
    `modules` and outside each of `copies` (by `os.path.realpath`), else None: a local entry the static test missed. A copy is a
    `file:` dir the key build copied into the key tree, which npm links to when the spec reads `file:./` (npm 11 never copies those)."""
    inside = os.path.realpath(modules)
    roots = [inside, *(os.path.realpath(c) for c in copies)]
    dirs = [modules]
    try:
        entries = sorted(os.listdir(modules))
    except OSError:
        return None
    dirs += [os.path.join(modules, e) for e in entries if e.startswith("@") and os.path.isdir(os.path.join(modules, e))
             and not os.path.islink(os.path.join(modules, e))]
    pnpm = os.path.join(modules, ".pnpm")
    if os.path.isdir(pnpm) and not os.path.islink(pnpm):
        dirs += [os.path.join(pnpm, e, "node_modules") for e in sorted(os.listdir(pnpm))]
    for folder in dirs:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if stat.S_ISLNK(os.lstat(path).st_mode) and not any((os.path.realpath(path) + os.sep).startswith(r + os.sep) for r in roots):
                return os.path.relpath(path, os.path.dirname(modules))
    return None


def install(label: str, cwd: str, name: str, tag: str, extra: tuple[str, ...] = ()) -> None:
    """Run the lockfile's install in `cwd` (then `extra` flags), its stdout on our stderr; a missing program, a timeout or a non-zero
    exit is a Fail whose text ends in `next:`. `label` is the install dir the messages name."""
    program, args = LOCKS[name][0], (*LOCKS[name][1], *extra)
    command = " ".join([program, *args])
    if shutil.which(program) is None:
        raise Fail(f"{tag} {program} is not on PATH, and {label} has no install · next: install it, then {command} there")
    print(f"{tag} {command} in {label} (no install there)", file=sys.stderr, flush=True)
    try:
        code = subprocess.run([program, *args], cwd=cwd, stdout=sys.stderr, timeout=INSTALL_TIMEOUT).returncode
    except subprocess.TimeoutExpired:
        raise Fail(f"{tag} {command} in {label} timed out after {INSTALL_TIMEOUT} s · next: run it there and read its output") from None
    if code != 0:
        raise Fail(f"{tag} {command} in {label} exited {code} · next: run it there and read its output")


def remove_tree(path: str) -> None:
    """Remove a key tree we own: a link is unlinked, never followed."""
    if os.path.islink(path):
        os.unlink(path)
    elif os.path.lexists(path):
        shutil.rmtree(path, ignore_errors=True)


def touch(repo: Repo, k: str) -> None:
    """Mark the key tree of `k` used now: the mtime of `<key>/.used`, the clock `sweep` reads."""
    path = os.path.join(repo.tree(k), USED)
    with open(path, "a", encoding="utf-8"):
        pass
    os.utime(path, None)


def last_use(repo: Repo, k: str) -> float:
    """The mtime of `<key>/.used`, else of the tree itself (a tree built before the stamp existed)."""
    for path in (os.path.join(repo.tree(k), USED), repo.tree(k)):
        try:
            return os.lstat(path).st_mtime
        except OSError:
            continue
    return 0.0


def size_of(repo: Repo, k: str) -> int:
    """The bytes on disk of the key tree of `k`, read from `<key>/.size`; walked (links never followed) and written there when absent."""
    path = os.path.join(repo.tree(k), SIZE)
    text = read(path).decode("utf-8", "replace").strip()
    if text.isdigit():
        return int(text)
    total = 0
    for here, dirs, files in os.walk(repo.tree(k)):
        for entry in dirs + files:
            try:
                total += os.lstat(os.path.join(here, entry)).st_blocks * 512
            except OSError:
                continue
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"{total}\n")
    except OSError:
        pass  # measured again next time
    return total


def build(repo: Repo, folder: str, label: str, k: str, name: str, tag: str) -> str | None:
    """Build the key tree of `k` in place under the key's flock (the caller holds it): copy package.json (less a `nuxt prepare`
    postinstall), the lockfile and each `file:` dir (`file_dirs`) to where the lockfile names it, install with the tree as cwd (npm with
    `--install-links` when there is such a dir, so it lands as a real copy), scan for an outward link, stamp last. None when stamped;
    else the entry the scan refused (`<key>.local` is written)."""
    tree = repo.tree(k)
    if os.path.lexists(tree):
        if stamp_of(repo.nm(k)) == k and not os.path.islink(tree):
            return None
        remove_tree(tree)  # an unstamped tree: a red or killed build
    os.makedirs(tree)
    for item in ("package.json", name, *sorted(lock_reads(folder)[1])):  # a pinned tarball sits where the lockfile names it
        if os.path.isfile(os.path.join(folder, item)):
            os.makedirs(os.path.dirname(os.path.join(tree, item)), exist_ok=True)
            shutil.copyfile(os.path.join(folder, item), os.path.join(tree, item))
    dirs = file_dirs(folder)
    for path, files in dirs.items():  # a `file:` dir sits in the tree where the spec names it; npm reads it there
        for rel in files:
            os.makedirs(os.path.dirname(os.path.join(tree, path, rel)), exist_ok=True)
            shutil.copyfile(os.path.join(folder, path, rel), os.path.join(tree, path, rel))
    data = package(os.path.join(folder, "package.json"))
    if nuxt_prepare(data):  # FB-1374: prepare in the key tree would write its own buildDir and caches there; each lane runs it
        data["scripts"] = {n: s for n, s in data["scripts"].items() if n != "postinstall"}
        with open(os.path.join(tree, "package.json"), "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
    try:
        install(label, tree, name, tag, ("--install-links",) if dirs and name == "package-lock.json" else ())
    except Fail:
        remove_tree(tree)
        raise
    bad = outward(repo.nm(k), tuple(os.path.join(tree, path) for path in dirs))
    if bad:
        with open(os.path.join(repo.root, k + ".local"), "w", encoding="utf-8") as marker:
            marker.write(bad + "\n")
        remove_tree(tree)
        return bad
    os.makedirs(repo.nm(k), exist_ok=True)
    with open(os.path.join(repo.nm(k), STAMP), "w", encoding="utf-8") as handle:
        handle.write(k + "\n")
    size_of(repo, k)
    return None


def prepare(folder: str, label: str, tag: str) -> None:
    """After a link: run the dir's `nuxt prepare` (FB-1374) in the dir, so its buildDir exists per lane, with JITI_FS_CACHE=false so
    loading nuxt.config writes no jiti cache into the shared tree. A missing bin, a timeout or a non-zero exit removes the link (the
    next ensure links and prepares again) and is a Fail whose text ends in `next:`."""
    program = nuxt_prepare(package(os.path.join(folder, "package.json")))
    if program is None:
        return
    modules, command = os.path.join(folder, "node_modules"), f"{program} prepare"
    bins = os.path.join(os.path.abspath(modules), ".bin")
    if not os.path.isfile(os.path.join(bins, program)):
        os.unlink(modules)
        raise Fail(f"{tag} {command} in {label} is not in node_modules/.bin · next: add nuxt to the package, then {command} there")
    print(f"{tag} {command} in {label} (linked)", file=sys.stderr, flush=True)
    env = {**os.environ, "JITI_FS_CACHE": "false", "PATH": bins + os.pathsep + os.environ.get("PATH", "")}
    try:
        code = subprocess.run([os.path.join(bins, program), "prepare"], cwd=folder, stdout=sys.stderr, env=env,
                              timeout=INSTALL_TIMEOUT).returncode
    except subprocess.TimeoutExpired:
        os.unlink(modules)
        raise Fail(f"{tag} {command} in {label} timed out after {INSTALL_TIMEOUT} s · next: run it there and read its output") from None
    if code != 0:
        os.unlink(modules)
        raise Fail(f"{tag} {command} in {label} exited {code} · next: run it there and read its output")


def refusal(repo: Repo, folder: str, k: str) -> str | None:
    """The first reason a linked dir may not share a key tree (the `why` of its install), else None. `pnpm-global` first: pnpm
    shares that tree through its own store, so nothing that only stops a link matters (DK-284)."""
    if pnpm_global(folder):
        return "pnpm-global"
    for _file, reason in local(folder, repo.top):
        return reason
    if lockfile(folder) == "pnpm-lock.yaml":
        return "pnpm"  # pnpm exec/run in a linked lane reinstalls through the link; its key build needs pnpm-workspace.yaml (2026-11-28 probe)
    if writers(folder):
        return "writers"
    if os.path.exists(os.path.join(repo.root, k + ".local")):
        return "local-scan"
    if written(repo.nm(k)):
        return "written"
    return None


def settle(repo: Repo, folder: str, label: str, k: str, name: str, tag: str) -> dict:
    """One install dir under the key's flock: reuse, else link, else install in this tree. A real `node_modules` in a linked worktree
    that nothing refuses moves to the link whatever its stamp (`replaced: tree`); a refused one, or the main checkout's, stays."""
    modules = os.path.join(folder, "node_modules")
    try:
        mode = os.lstat(modules).st_mode
    except OSError:
        mode = None
    real = mode is not None and not stat.S_ISLNK(mode)
    if mode is not None and not real:
        if os.readlink(modules) == repo.nm(k) and stamp_of(repo.nm(k)) == k and refusal(repo, folder, k) is None:
            touch(repo, k)
            return {"outcome": "reused"}
        os.unlink(modules)  # the link only, never followed
    why = refusal(repo, folder, k) if repo.linked else None
    keep = real and (not repo.linked or why is not None)  # the main checkout's real dir, or one a refusal keeps
    if keep and stamp_of(modules) == k:
        return {"outcome": "reused"}
    if repo.linked and not keep and why is None:
        built = os.path.isdir(repo.nm(k)) and stamp_of(repo.nm(k)) == k
        bad = None if built else build(repo, folder, label, k, name, tag)
        if bad is None:
            if real:
                remove_tree(modules)  # the real dir goes only once the key tree stands: never followed, never left half-moved
            os.symlink(repo.nm(k), modules)
            touch(repo, k)
            prepare(folder, label, tag)
            return {"outcome": "linked" if built else "installed", **({} if built else {"where": "key"}), **({"replaced": "tree"} if real else {})}
        why = "local-scan"
    shared = why == "pnpm-global" or (not repo.linked and pnpm_global(folder))  # pnpm links it to its own store (DK-284)
    if keep or shared:
        why = None  # a kept real dir is reinstalled in place: no `why`, as a tree always did
    install(label, folder, name, tag)
    os.makedirs(modules, exist_ok=True)
    with open(os.path.join(modules, STAMP), "w", encoding="utf-8") as handle:
        handle.write(k + "\n")
    return {"outcome": "installed", "where": "pnpm-global" if shared else "tree", **({"why": why} if why else {})}


def record(repo: Repo, row: dict) -> None:
    """Append one row to the store every worktree shares, under the lock the store uses. A failure is one `warn:` line."""
    folder = os.path.join(repo.common, "kit")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "runs.jsonl.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(os.path.join(folder, "runs.jsonl"), "a", encoding="utf-8") as out:
                out.write(json.dumps(row, separators=(",", ":")) + "\n")
    except OSError as exc:
        print(f"warn: run row not written: {exc}", file=sys.stderr)


def ensure(folder: str, tag: str = TAG, repo: Repo | None = None) -> dict | None:
    """Settle the install dir `folder` (relative to the checkout's top or absolute): `reused`, `linked` or `installed`. One row and one
    stderr line per call. None when the dir has no lockfile of ours (nothing to do). A refused install is a Fail."""
    repo = repo or Repo()
    folder = os.path.relpath(os.path.realpath(folder), repo.top) if os.path.isabs(folder) else os.path.normpath(folder)
    label = folder
    name = lockfile(folder)
    if name is None:
        return None
    started, k = time.monotonic(), key(folder)
    os.makedirs(repo.root, exist_ok=True)
    with open(os.path.join(repo.root, k + ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        got = settle(repo, folder, label, k, name, tag)
    row = {"run": f"{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}-{os.getpid()}",
           "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "target": f"deps:{label}",
           "outcome": got["outcome"], "key": k, "wall_s": round(time.monotonic() - started, 3), **{n: got[n] for n in ("where", "why", "replaced") if n in got}}
    record(repo, row)
    print(" ".join([TAG, label, got["outcome"], k, *[got[n] for n in ("where", "why") if n in got], *([f"replaced:{got['replaced']}"] if "replaced" in got else [])]),
          file=sys.stderr, flush=True)
    return {**got, "key": k}


def after(folders: list[str]) -> list[str]:
    """After the units ran: the dirs among `folders` whose linked key tree gained a writer dir, each logged `linked-written`. An empty
    scratch dir the run left in a linked tree is removed."""
    out = []
    for folder in folders:
        modules = os.path.join(folder or ".", "node_modules")
        if os.path.islink(modules):
            unscratch(modules)
        if os.path.islink(modules) and written(modules):
            out.append(folder or ".")
            print(f"{TAG} {folder or '.'} linked-written {os.path.basename(os.path.dirname(os.readlink(modules)))} "
                  f"({', '.join(written(modules))}): the next run installs in its own tree", file=sys.stderr, flush=True)
    return out


def sweep(repo: Repo | None = None, now: float | None = None, cap: int = CAP_BYTES) -> list[str]:
    """Remove each `<key>/` that has no stamp or was unused for KEEP_S, then, while the kept trees pass `cap` bytes, the least recently
    used first; a tree whose flock is held is never removed. A key tree lives by its last use alone. Each `<key>.local` older than 14 days goes.
    Only 16-hex names are touched; a link is never followed."""
    repo = repo or Repo()
    now = time.time() if now is None else now
    if not os.path.isdir(repo.root):
        return []
    gone, kept = [], []
    for name in sorted(os.listdir(repo.root)):
        path = os.path.join(repo.root, name)
        if name.endswith(".local") and KEY_RE.match(name[:-len(".local")]) and os.path.isfile(path):
            if now - os.lstat(path).st_mtime > LOCAL_MARKER_DAYS * 86400:
                os.unlink(path)
            continue
        if not KEY_RE.match(name) or not os.path.isdir(path) or os.path.islink(path):
            continue
        used = last_use(repo, name)
        if stamp_of(repo.nm(name)) == name and now - used <= KEEP_S:
            kept.append((used, name, size_of(repo, name)))
            continue
        if drop(repo, name, used):
            gone.append(name)
    total = sum(size for _used, _name, size in kept)
    for used, name, size in sorted(kept):
        if total <= cap:
            break
        if drop(repo, name, used):
            gone.append(name)
            total -= size
    return gone


def drop(repo: Repo, name: str, seen: float) -> bool:
    """Remove the key tree `name` under its flock; False (kept) when a builder or a linker holds the flock, or when the tree was used
    after `seen`, the last use the caller judged it by."""
    with open(os.path.join(repo.root, name + ".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        if last_use(repo, name) > seen:
            return False
        shutil.rmtree(repo.tree(name), ignore_errors=True)
    print(f"{TAG} swept {name}", file=sys.stderr, flush=True)
    return True


def tracked(repo: Repo) -> list[str]:
    """The install dirs of this checkout: each dir with a tracked lockfile outside node_modules."""
    names = git("ls-files", "-z", cwd=repo.top).split("\0")
    return sorted({os.path.dirname(p) or "." for p in names if os.path.basename(p) in LOCKS and "node_modules/" not in "/" + p})


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("ensure", "key", "local", "writers", "sweep"):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    verb, rest = argv[0], argv[1:]
    try:
        repo = Repo()
        os.chdir(repo.top)
        if verb == "sweep":
            sweep(repo)
        elif verb == "ensure":
            for folder in tracked(repo) if rest == ["--tracked"] else rest:
                ensure(folder, repo=repo)
        elif len(rest) != 1:
            print(f"usage: deps.py {verb} <dir>", file=sys.stderr)
            return 2
        elif verb == "key":
            print(key(rest[0]))
        else:
            found = local(rest[0], repo.top) if verb == "local" else writers(rest[0])
            for path, reason in found:
                print(f"deps {verb}: {os.path.relpath(path, repo.top) if os.path.isabs(path) else os.path.normpath(path)} {reason}")
            return 1 if found else 0
    except Fail as fail:
        print(fail, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
