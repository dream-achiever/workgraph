# SPDX-License-Identifier: Apache-2.0
"""Can each step of a job start? Its interpreter, and its script's imports.

A job step runs under the scheduler's PATH (``daemon.tool_path_dirs``), with no
terminal ``VIRTUAL_ENV``, so ``python3`` or ``uv run --no-project`` can mean a
different Python than in the developer's terminal. resolution-learning failed
17 runs on ``No module named 'jsonschema'`` (2026-12-21/22) although it worked
in a terminal.

For each step: resolve the interpreter the scheduler would use; for a python,
shebang-python or ``uv run ... python`` step, collect the modules its script
imports (statically, following local modules and ``*.py`` files it loads by
path; imports guarded by ``except ImportError`` are optional, and so are the
imports inside the functions of a module the script uses) and ask that
interpreter ``importlib.util.find_spec`` for each one. ``find_spec`` finds a
module without running it, so no script code runs. A missing module is named
with its package and the exact fixed step, and :func:`add_command` gives the
``workgraph agents schedule add`` command that replaces the job with it.

Used by ``schedule add`` (a warning, the job is still added) and once a day by
the health check (``health.providers.step_imports``).
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.model import (
    DEFAULT_RETRY_MINUTES,
    DEFAULT_TIMEOUT_S,
    Job,
    Step,
)

PROBE_TIMEOUT_S = 180  # a `uv run --with` probe may build its environment once
MAX_FILES = 400  # local files followed per step
MAX_WALK = 20000  # files listed per repo to find a script loaded by path
_PY = re.compile(r"python(\d+(\.\d+)*)?")
# `uv run --with` could not reach the package index: the laptop is offline, the
# step is not broken. Seen 2026-12-25 (asleep, no DNS): six jobs were reported
# as steps that cannot start, for a whole day.
_OFFLINE = re.compile(
    r"dns error|failed to lookup address|error sending request for url"
    r"|client error \(Connect\)|Network is unreachable"
    r"|Temporary failure in name resolution",
    re.IGNORECASE,
)
_PY_FILE = re.compile(r"[\w.-]+\.py")
_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages", "build", "dist"}
# uv run options that take a value (the next argument)
_UV_VALUE = {
    "--with",
    "--with-editable",
    "--with-requirements",
    "--python",
    "-p",
    "--project",
    "--directory",
    "--env-file",
    "--extra",
    "--group",
    "--only-group",
    "--no-group",
    "--package",
    "--index",
    "--default-index",
    "--index-url",
    "--extra-index-url",
    "--find-links",
    "-f",
    "--cache-dir",
    "--config-file",
    "--python-preference",
    "--color",
    "--prerelease",
    "--resolution",
    "--exclude-newer",
    "--link-mode",
    "--refresh-package",
    "--reinstall-package",
    "--upgrade-package",
    "-P",
}
# python options that take a value
_PY_VALUE = {"-X", "-W", "-Q"}
# import name -> package name, where they differ
PACKAGES = {
    "yaml": "pyyaml",
    "PIL": "pillow",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "jwt": "pyjwt",
    "Crypto": "pycryptodome",
    "OpenSSL": "pyopenssl",
    "google": "google-api-python-client",
    "magic": "python-magic",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "pymupdf",
    "MySQLdb": "mysqlclient",
    "psycopg2": "psycopg2-binary",
    "pymysql": "PyMySQL",
    "attr": "attrs",
    "serial": "pyserial",
    "zmq": "pyzmq",
    "git": "GitPython",
}

PROBE = r"""
import importlib.util, json, sys
out = {"python": sys.version.split()[0], "executable": sys.executable,
       "missing": [], "site": []}
for name in sys.argv[1:]:
    try:
        spec = importlib.util.find_spec(name)
    except Exception:
        spec = None
    if spec is None:
        out["missing"].append(name)
        continue
    where = spec.origin or ""
    if not where or where == "namespace":
        where = " ".join(spec.submodule_search_locations or [])
    if "-packages" in where:
        out["site"].append(name)
print("WGPROBE " + json.dumps(out))
"""


def package_of(module: str) -> str:
    return PACKAGES.get(module, module)


# ---------------------------------------------------------------- resolve
@dataclass
class Resolved:
    """How the scheduler would run a step."""

    kind: str  # python | uv | workgraph | command | missing | skip
    interpreter: str = ""  # the executable, or the `uv run ... python` text
    prefix: list[str] = field(default_factory=list)  # runs `-c CODE` in that Python
    script: str = ""  # the script whose imports are checked
    module: str = ""  # `python -m MODULE`
    command_at: int = 0  # uv: index of the command (python / script) in argv
    args_at: int = 0  # index in argv of the script's own first argument
    note: str = ""


def _which(cmd: str, path: str) -> str:
    if os.sep in cmd:
        p = Path(cmd).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else ""
    return shutil.which(cmd, path=path) or ""


def _shebang(exe: str) -> list[str]:
    try:
        with open(exe, "rb") as fh:
            head = fh.read(256)
    except OSError:
        return []
    if not head.startswith(b"#!"):
        return []
    line = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace")
    return shlex.split(line)


def _py_target(rest: list[str]) -> tuple[str, str, int]:
    """``(script, module, index of the script's first argument)`` of python's
    arguments; ``-c`` gives neither."""
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "-m":
            return "", rest[i + 1] if i + 1 < len(rest) else "", i + 2
        if a == "-c" or a == "-":
            return "", "", len(rest)
        if a in _PY_VALUE:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a, "", i + 1
    return "", "", len(rest)


def _abs(script: str, cwd: str) -> str:
    p = Path(os.path.expanduser(script))
    if not p.is_absolute():
        p = Path(os.path.expanduser(cwd or "~")) / p
    return str(p)


def _inline_deps(script: str) -> bool:
    """A PEP 723 ``# /// script`` block: uv takes the script's own deps."""
    try:
        return "# /// script" in Path(script).read_text(errors="replace")[:4000]
    except OSError:
        return False


def resolve(argv: list[str], path: str, cwd: str = "") -> Resolved:
    """The interpreter and target of a step, as the scheduler would run it."""
    if not argv:
        return Resolved("skip", note="empty step")
    first = os.path.expanduser(argv[0])
    base = os.path.basename(first)
    if base == "workgraph":  # its own install is checked by the self-install
        return Resolved("workgraph", note="workgraph's own install")
    exe = _which(first, path)
    if not exe:
        return Resolved("missing", note=f"{argv[0]}: command not found on PATH")
    if base == "uv" and argv[1:2] == ["run"]:
        i = 2
        while i < len(argv) and argv[i].startswith("-"):
            opt = argv[i]
            i += 1 if "=" in opt or opt not in _UV_VALUE else 2
        cmd = argv[i:]
        if not cmd:
            return Resolved("skip", note="uv run without a command")
        text = shlex.join([exe, *argv[1:i]])
        if _PY.fullmatch(os.path.basename(cmd[0])):
            script, module, k = _py_target(cmd[1:])
            return Resolved(
                "uv",
                f"{text} {cmd[0]}",
                [exe, *argv[1 : i + 1]],
                _abs(script, cwd) if script else "",
                module,
                i,
                i + 1 + k,
            )
        if cmd[0].endswith(".py"):
            script = _abs(cmd[0], cwd)
            if _inline_deps(script):
                return Resolved("skip", note="uv script with its own dependencies")
            return Resolved(
                "uv",
                f"{text} python",
                [exe, *argv[1:i], "python"],
                script,
                "",
                i,
                i + 1,
            )
        return Resolved("command", exe, note="uv run of a tool")
    if _PY.fullmatch(base):
        script, module, k = _py_target(argv[1:])
        return Resolved(
            "python",
            exe,
            [exe],
            _abs(script, cwd) if script else "",
            module,
            args_at=1 + k,
        )
    bang = _shebang(exe)
    if bang:
        interp = (
            bang[1] if os.path.basename(bang[0]) == "env" and len(bang) > 1 else bang[0]
        )
        if _PY.fullmatch(os.path.basename(interp)):
            real = _which(interp, path)
            if not real:
                return Resolved(
                    "missing", note=f"{exe}: interpreter {interp} not found"
                )
            return Resolved("python", real, [real], exe, args_at=1)
    return Resolved("command", exe)


# ---------------------------------------------------------------- imports
def _repo_root(p: Path) -> Path:
    for d in [p.parent, *p.parent.parents]:
        if (d / ".git").exists():
            return d
    return p.parent


def _catches_import_error(node: ast.Try) -> bool:
    for h in node.handlers:
        if h.type is None:
            return True
        names = [h.type] if not isinstance(h.type, ast.Tuple) else list(h.type.elts)
        for n in names:
            if isinstance(n, ast.Name) and n.id in (
                "ImportError",
                "ModuleNotFoundError",
                "Exception",
                "BaseException",
            ):
                return True
    return False


def _imports(tree: ast.AST, lazy: bool = True) -> list[tuple[str, int, list[str]]]:
    """``(module, level, names)`` of every import not guarded as optional;
    ``lazy=False``: not those inside a function either (they run on a call)."""
    out: list[tuple[str, int, list[str]]] = []

    def walk(node: ast.AST, optional: bool) -> None:
        if not lazy and isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            return
        if isinstance(node, ast.Try) and _catches_import_error(node):
            for stmt in node.body:
                walk(stmt, True)
            for other in [*node.handlers, *node.orelse, *node.finalbody]:
                walk(other, optional)
            return
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for stmt in node.orelse:
                walk(stmt, optional)
            return
        if not optional:
            if isinstance(node, ast.Import):
                out.extend((a.name, 0, []) for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                out.append(
                    (node.module or "", node.level, [a.name for a in node.names])
                )
        for child in ast.iter_child_nodes(node):
            walk(child, optional)

    walk(tree, False)
    return out


def _literals(tree: ast.AST) -> set[str]:
    return {
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and _PY_FILE.fullmatch(n.value)
    }


class _Finder:
    """Local files of one repo, by name (built once, on first use)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._by_name: dict[str, list[Path]] | None = None

    def find(self, name: str) -> list[Path]:
        if not (self.root / ".git").exists():  # not a repo: its folder alone
            return []
        if self._by_name is None:
            self._by_name = {}
            count = 0
            for d, dirs, files in os.walk(self.root):
                dirs[:] = [
                    x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS
                ]
                for f in files:
                    if f.endswith(".py"):
                        self._by_name.setdefault(f, []).append(Path(d) / f)
                if "__init__.py" in files:  # a package: "name/"
                    key = os.path.basename(d) + "/"
                    self._by_name.setdefault(key, []).append(Path(d) / "__init__.py")
                count += len(files)
                if count > MAX_WALK:
                    break
        return self._by_name.get(name, [])


def _local(module: str, dirs: list[Path]) -> list[Path] | None:
    """Files of a local ``module`` (``a.b``) under ``dirs``; ``None``: not local."""
    parts = module.split(".")
    for d in dirs:
        top = d / parts[0]
        if (d / f"{parts[0]}.py").is_file() or top.is_dir():
            files = []
            for k in range(1, len(parts) + 1):
                p = d.joinpath(*parts[:k])
                for f in (p.with_suffix(".py"), p / "__init__.py"):
                    if f.is_file():
                        files.append(f)
            return files
    return None


def external_imports(script: Path) -> list[str]:
    """Top-level names of the modules ``script`` needs from its interpreter."""
    root = _repo_root(script)
    finder = _Finder(root)
    todo: list[Path] = [script]
    seen: set[Path] = set()
    external: set[str] = set()
    while todo and len(seen) < MAX_FILES:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        dirs = list(dict.fromkeys([f.parent, script.parent, root]))
        # the script's own imports all count (its functions are its work); a
        # module it uses counts only at module level: an import inside one of
        # its functions runs when that function is called, maybe never
        for module, level, names in _imports(tree, lazy=f == script):
            if level:  # relative: a sibling module or package
                base = f.parent
                for _ in range(level - 1):
                    base = base.parent
                for target in [module] if module else names:
                    todo += _local(target, [base]) or []
                continue
            local = _local(module, dirs)
            if local is None:
                # a module of this repo elsewhere: scripts put other repo
                # folders on sys.path at run time (sys.path.insert)
                top = module.split(".")[0]
                local = (
                    finder.find(f"{top}.py")[:1] or finder.find(f"{top}/")[:1] or None
                )
            if local is None:
                external.add(module.split(".")[0])
            else:
                todo += local
                for n in names:  # `from pkg import mod`
                    todo += _local(f"{module}.{n}", dirs) or []
        for lit in _literals(tree):
            near = f.parent / lit
            todo += [near] if near.is_file() else finder.find(lit)[:3]
    external.discard("__future__")
    return sorted(external)


# ---------------------------------------------------------------- probe
Runner = Callable[[list[str], dict[str, str], str], tuple[int, str]]


def _run(argv: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 127, str(exc)
    return done.returncode, done.stdout + "\n" + done.stderr


def scheduler_env(home: Path) -> dict[str, str]:
    """The environment a job step gets: the scheduler's PATH, no terminal venv."""
    from workgraph.daemon import tool_path_dirs

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX")
    }
    env["PATH"] = ":".join(tool_path_dirs(home))
    return env


@dataclass
class Problem:
    """A step that cannot start, or lacks a module, with its fix."""

    step: int  # 1-based
    argv: list[str]
    interpreter: str
    text: str  # one line: what is wrong
    missing: list[str] = field(default_factory=list)  # module names
    packages: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)  # the fixed step argv
    python: str = ""  # the interpreter's version

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _fixed(
    argv: list[str], r: Resolved, missing: list[str], site: list[str], path: str
) -> list[str]:
    pkgs = [package_of(m) for m in missing]
    if r.kind == "uv":
        at = r.command_at
        extra = [x for p in pkgs for x in ("--with", p)]
        return [*argv[:at], *extra, *argv[at:]]
    uv = _which("uv", path)
    if not uv or not r.script:
        return []
    # a plain python step: the same script under `uv run` with every package
    # it takes from site-packages, so the job no longer depends on what is
    # installed into that interpreter
    keep = sorted({package_of(m) for m in site} | set(pkgs))
    return [
        uv,
        "run",
        "--no-project",
        *[x for p in keep for x in ("--with", p)],
        "python",
        r.script,
        *argv[r.args_at :],
    ]


def check_step(
    n: int,
    step: Step,
    home: Path,
    run: Runner = _run,
    unchecked: list[str] | None = None,
) -> Problem | None:
    """``None`` when the step can start with every module it imports, or when
    it could not be checked because its packages could not be fetched (no
    network); that step's line is added to ``unchecked``."""
    env = scheduler_env(home)
    path = env["PATH"]
    r = resolve(step.argv, path, step.cwd)
    line = shlex.join(step.argv)
    if r.kind == "missing":
        return Problem(n, step.argv, "", f"step {n} `{line}`: {r.note}")
    if r.kind not in ("python", "uv") or not (r.script or r.module):
        return None
    if r.script:
        if not Path(r.script).is_file():
            return Problem(
                n,
                step.argv,
                r.interpreter,
                f"step {n} `{line}`: script not found: {r.script}",
            )
        names = external_imports(Path(r.script))
    else:
        names = [r.module.split(".")[0]]
    if not names:
        return None
    cwd = os.path.expanduser(step.cwd) if step.cwd else str(home)
    rc, out = run([*r.prefix, "-c", PROBE, *names], env, cwd)
    got = next(
        (json.loads(x[8:]) for x in out.splitlines() if x.startswith("WGPROBE ")), None
    )
    if got is None:
        tail = " ".join(out.split())[-300:]
        if _OFFLINE.search(out):
            if unchecked is not None:
                unchecked.append(f"step {n} `{line}`: not checked, no network: {tail}")
            return None
        return Problem(
            n,
            step.argv,
            r.interpreter,
            f"step {n} `{line}`: its Python did not start (exit {rc}): {tail}",
        )
    missing = list(got.get("missing") or [])
    if not missing:
        return None
    pkgs = [package_of(m) for m in missing]
    named = ", ".join(
        f"'{m}'" + (f" (package {p})" if p != m else "")
        for m, p in zip(missing, pkgs, strict=True)
    )
    interp = (
        f"{got.get('executable') or r.interpreter} {got.get('python') or ''}".strip()
    )
    return Problem(
        n,
        step.argv,
        r.interpreter,
        f"step {n} `{line}`: No module named {named} for {interp}",
        missing,
        pkgs,
        _fixed(step.argv, r, missing, list(got.get("site") or []), path),
        str(got.get("python") or ""),
    )


def check_job(
    job: Job,
    home: Path | None = None,
    run: Runner = _run,
    unchecked: list[str] | None = None,
) -> list[Problem]:
    home = home or Path.home()
    out = []
    for n, step in enumerate(job.steps, 1):
        p = check_step(n, step, home, run, unchecked)
        if p:
            out.append(p)
    return out


# ---------------------------------------------------------------- fix command
def add_command(job: Job, problems: list[Problem]) -> tuple[str, list[str]]:
    """The ``workgraph agents schedule add`` command that replaces ``job`` with
    its fixed steps, and the job fields that command cannot carry."""
    fixed = {p.step: p.fixed for p in problems if p.fixed}
    steps = [fixed.get(n, s.argv) for n, s in enumerate(job.steps, 1)]
    parts = ["workgraph", "agents", "schedule", "add", job.name]
    for argv in steps:
        parts += ["--step", shlex.join(argv)]
    lost: list[str] = []
    timeouts = {s.timeout_s for s in job.steps}
    if len(timeouts) > 1:
        lost.append("per-step timeouts (--timeout sets one for all: the longest)")
    if max(timeouts) != DEFAULT_TIMEOUT_S:
        parts += ["--timeout", str(max(timeouts))]
    for t in job.at:
        parts += ["--at", t]
    if job.every_minutes:
        parts += ["--every", str(job.every_minutes)]
    for e in job.on:
        parts += ["--on", e]
    for w in job.watch:
        parts += ["--watch", w]
    if job.days:
        parts += ["--days", ",".join(job.days)]
    for r in job.requires:
        parts += ["--requires", r]
    if job.ensure:
        parts += ["--ensure", shlex.join(job.ensure)]
    if job.ensure_wait_minutes:
        parts += ["--ensure-wait", str(job.ensure_wait_minutes)]
    if job.retry_minutes != DEFAULT_RETRY_MINUTES:
        parts += ["--retry", str(job.retry_minutes)]
    if job.once_per_day_after_success:
        parts.append("--once-per-day")
    for x in job.expects:
        parts += ["--expects", x]
    for wrote in job.writes:
        parts += [
            "--writes",
            wrote if isinstance(wrote, str) else json.dumps(wrote, sort_keys=True),
        ]
    if job.notify:
        parts += ["--notify", job.notify]
    if job.advise:
        parts.append("--advise")
    if job.models:
        parts.append("--models")
    if not job.enabled:
        parts.append("--disabled")
    if any(s.cwd for s in job.steps):
        lost.append("step working folders (cwd)")
    for name in ("lane", "quiet_hours", "origin"):
        if getattr(job, name):
            lost.append(name)
    return shlex.join(parts), lost


# ---------------------------------------------------------------- daily, cached
def cache_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "step-imports.json"


def _schedule_sig(paths: HubPaths) -> str:
    from workgraph.agents.schedule.model import schedule_file

    try:
        return hashlib.sha1(schedule_file(paths).read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def cached(paths: HubPaths) -> dict[str, list[dict[str, Any]]]:
    """The last daily result, while the schedule is the one it checked;
    reads only (``health status`` changes nothing)."""
    from workgraph.state import read_json

    data = read_json(cache_file(paths), default={})
    if not isinstance(data, dict) or data.get("sig") != _schedule_sig(paths):
        return {}
    jobs = data.get("jobs")
    return dict(jobs) if isinstance(jobs, dict) else {}


def daily(
    paths: HubPaths,
    today: dt.date,
    *,
    run: Runner = _run,
    jobs: dict[str, Job] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Check every enabled job at most once a day (again when the schedule
    changes) and save the result for :func:`cached`: ``{job: [problem + fix]}``."""
    from workgraph.agents.schedule.model import load_jobs
    from workgraph.state import read_json, write_json_atomic

    sig = _schedule_sig(paths)
    path = cache_file(paths)
    data = read_json(path, default={})
    if (
        isinstance(data, dict)
        and data.get("day") == today.isoformat()
        and data.get("sig") == sig
        and isinstance(data.get("jobs"), dict)
    ):
        return dict(data["jobs"])
    out: dict[str, list[dict[str, Any]]] = {}
    unchecked: dict[str, list[str]] = {}
    for name, job in (jobs if jobs is not None else load_jobs(paths)).items():
        if not job.enabled:
            continue
        skipped: list[str] = []
        problems = check_job(job, paths.home, run, skipped)
        if skipped:
            unchecked[name] = skipped
        if problems:
            cmd, lost = add_command(job, problems)
            out[name] = [p.to_json() | {"command": cmd, "lost": lost} for p in problems]
    path.parent.mkdir(parents=True, exist_ok=True)
    # a step not checked (offline) leaves the day open: the next health run checks again
    day = "" if unchecked else today.isoformat()
    data = {"day": day, "sig": sig, "jobs": out}
    if unchecked:
        data["unchecked"] = unchecked
    write_json_atomic(path, data)
    return out
