#!/usr/bin/env -S uv run --quiet --script
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""kit-pyenv: the Python interpreter of one environment per dependency set, built once and then found by a stat.

    uv run --quiet --no-project python scripts/kit/kit-pyenv.py [--python SPEC] [--script FILE] [DEP]...

Prints one line, the absolute path of `<root>/<key>/bin/python`, and nothing else on stdout; a recipe runs a tool as
`"$(... kit-pyenv.py --script scripts/kit/docs.py)" scripts/kit/docs.py ...`. The key is the sha256 of the sorted deps, the
Python spec and the uv version, so a changed dependency, Python or uv gives a new environment and nothing is ever edited in
place. The root is `$KIT_PYENV_ROOT`, else `~/.devkit/cache/pyenv`: outside every checkout, shared by every project on the host.

The first call for a key builds it under a flock on `<root>/<key>.lock` (`uv venv`, then `uv pip install`; the other callers
wait, at most `$KIT_PYENV_WAIT` seconds, 600 by default, and re-check the key once they hold the lock). The environment is
final only when `<root>/<key>/.ready` exists, written last, so a build that died leaves a directory the next caller removes
and builds again. A call whose key is ready creates no file and starts no process: the uv version is read from a small file
beside the environments, keyed by the stat of the uv binary.

`--script FILE` reads the dependencies and `requires-python` from FILE's PEP 723 header (a header without them: no deps,
`>=3.11`); `--python SPEC` wins over the header. A space inside a dependency is dropped. uv is `$UV` (uv sets it for what it
runs), else PATH, else /opt/homebrew/bin, /usr/local/bin and ~/.local/bin. Exit 0 and the path, or exit 1 and one line
`kit-pyenv: <what> · next: <fix>` on stderr. Stdlib only, Python >= 3.11."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

DEFAULT_PYTHON = ">=3.11"
UV_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin")
HEADER = re.compile(r"(?m)^# /// script$\s((?:^#(?: .*)?$\s)+?)^# ///$")


class Refusal(Exception):
    """A failure that ends the run with the one `kit-pyenv:` line."""


def root_dir() -> Path:
    return Path(os.environ.get("KIT_PYENV_ROOT") or (Path.home() / ".devkit" / "cache" / "pyenv"))


def clean_dep(dep: str) -> str:
    return "".join(dep.split())


def read_header(path: str) -> tuple[list[str], str]:
    """The deps and the requires-python of a script's PEP 723 header; ([], default) when it has none."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise Refusal(f"cannot read {path} ({exc.strerror}) · next: pass an existing script to --script") from exc
    found = HEADER.search(text)
    if not found:
        return [], DEFAULT_PYTHON
    body = "\n".join(line[2:] if line.startswith("# ") else line[1:] for line in found.group(1).splitlines())
    try:
        meta = tomllib.loads(body)
    except tomllib.TOMLDecodeError as exc:
        raise Refusal(f"{path} has a malformed PEP 723 header ({exc}) · next: fix the `# /// script` block") from exc
    return [clean_dep(d) for d in meta.get("dependencies") or []], str(meta.get("requires-python") or DEFAULT_PYTHON)


def env_key(deps: list[str], python: str, uv_version: str) -> str:
    """The key of one environment: the sorted deps (a repeat counts once), the Python spec and the uv version."""
    payload = json.dumps({"deps": sorted(set(deps)), "python": python, "uv": uv_version}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:20]


def find_uv() -> str:
    own = os.environ.get("UV")
    if own and os.access(own, os.X_OK):
        return own
    found = shutil.which("uv")
    if found:
        return found
    for d in UV_DIRS:
        cand = Path(d).expanduser() / "uv"
        if os.access(cand, os.X_OK):
            return str(cand)
    raise Refusal(f"uv not found (UV, PATH, {', '.join(UV_DIRS)}) · next: install uv")


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    for name in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    return env


def uv_version(uv: str, root: Path) -> str:
    """`uv --version`, remembered in a file keyed by the uv binary's path, mtime and size: a second call only stats."""
    real = os.path.realpath(uv)
    st = os.stat(real)
    memo = root / f"uv-version-{hashlib.sha256(f'{real}:{st.st_mtime_ns}:{st.st_size}'.encode()).hexdigest()[:16]}"
    try:
        return memo.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    done = subprocess.run([uv, "--version"], capture_output=True, text=True, env=child_env(), check=False)
    version = done.stdout.strip()
    if done.returncode or not version:
        raise Refusal(f"`{uv} --version` failed ({done.stderr.strip() or 'no output'}) · next: reinstall uv")
    root.mkdir(parents=True, exist_ok=True)
    tmp = memo.with_name(f"{memo.name}.{os.getpid()}")
    tmp.write_text(version + "\n", encoding="utf-8")
    os.replace(tmp, memo)
    return version


def ready(env_dir: Path) -> bool:
    return (env_dir / ".ready").exists() and os.access(env_dir / "bin" / "python", os.X_OK)


def run_uv(argv: list[str], what: str) -> None:
    """A uv step: its stdout goes to stderr (ours is the interpreter line only); a failure is one refusal."""
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=sys.stderr, env=child_env(), check=False)
    if done.returncode:
        raise Refusal(f"{what} failed (exit {done.returncode}) · next: read the uv lines above; a dependency or a Python it cannot find is the usual cause")


def build(uv: str, env_dir: Path, deps: list[str], python: str) -> None:
    if env_dir.exists():
        shutil.rmtree(env_dir)  # a build that died: no `.ready`, so the directory is ours to remove
    try:
        run_uv([uv, "venv", "--quiet", "--python", python, str(env_dir)], f"uv venv --python {python}")
        if deps:
            run_uv([uv, "pip", "install", "--quiet", "--python", str(env_dir / "bin" / "python"), *deps],
                   "uv pip install " + " ".join(deps))
        (env_dir / ".ready").write_text(json.dumps({"deps": sorted(set(deps)), "python": python}) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(env_dir, ignore_errors=True)
        raise


def locked_build(uv: str, root: Path, key: str, deps: list[str], python: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    limit = float(os.environ.get("KIT_PYENV_WAIT") or 600)
    deadline = time.monotonic() + limit
    with open(root / f"{key}.lock", "a", encoding="utf-8") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Refusal(f"waited {limit:g}s for the build of env {key} · next: a build is stuck; remove {root / (key + '.lock')} after it ends")
                time.sleep(0.1)
        if not ready(root / key):  # whoever held the lock may have built it
            build(uv, root / key, deps, python)


def interpreter(deps: list[str], python: str) -> str:
    uv = find_uv()
    root = root_dir()
    key = env_key(deps, python, uv_version(uv, root))
    if not ready(root / key):
        locked_build(uv, root, key, deps, python)
    return str(root / key / "bin" / "python")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="kit-pyenv.py", description="print the interpreter of the env for a dependency set")
    ap.add_argument("--python", help="the Python spec for uv (default: the script's requires-python, else >=3.11)")
    ap.add_argument("--script", help="read the dependencies and requires-python from this file's PEP 723 header")
    ap.add_argument("deps", nargs="*", help="a dependency, as `uv pip install` takes it")
    args = ap.parse_args(argv)
    deps = [clean_dep(d) for d in args.deps]
    python = args.python
    try:
        if args.script:
            header_deps, header_python = read_header(args.script)
            deps = header_deps + deps
            python = python or header_python
        print(interpreter(deps, python or DEFAULT_PYTHON))
    except Refusal as exc:
        print(f"kit-pyenv: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
