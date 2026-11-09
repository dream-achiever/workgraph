# SPDX-License-Identifier: Apache-2.0
"""Guided, resumable setup plans (product plan C6).

``workgraph agents setup PLAN`` walks an ordered list of steps kept as data
(TOML). A plan is a built-in name (``setup_plans/<name>.toml`` next to this
module) or a path to a TOML file::

    name = "demo"
    title = "What the plan sets up"

    [vars.matrix]              # optional; no default = required
    help = "Connection matrix file"
    default = "..."            # optional

    [[step]]
    id = "import"
    title = "Import the matrix"
    run = ["workgraph", "agents", "connections", "import", "{matrix}", "--yes"]
    check = ["test", "-f", "{home}/.agents/connections.json"]   # optional
    fix = "What to do when it fails"                          # optional
    timeout = 600                                             # optional, seconds

    [[step]]
    id = "login"
    title = "Log in to the VPN"
    human = "Why and how, for the developer"
    command = "the exact command to run"

Rules:

- ``run`` is an argv list, executed without a shell. ``{name}`` is replaced by
  a plan variable (``--var name=value``, the plan's default, or the built-in
  ``{home}``).
- ``human`` steps become an item in the action queue (``agents todo``) and
  pause the plan until that item is done; ``--resume`` then continues.
- ``check``, when it exits 0, marks the step as already done (idempotence).
- State is kept per plan in ``~/.agents/setup/<plan>.json`` after every step.
  A failing step stops the plan with the step, the tail of its output and the
  fix hint. ``--resume`` continues from the first step not done; ``--status``
  prints the table.

Exit codes: 0 finished, 1 a step failed, 3 paused on a human step.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents import todo
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import looks_secret

PLANS_DIR = Path(__file__).parent / "setup_plans"
EXIT_FAILED = 1
EXIT_PAUSED = 3
TAIL_LINES = 15
DEFAULT_TIMEOUT = 1800
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_VAR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

Runner = Callable[[Sequence[str], int], "subprocess.CompletedProcess[str]"]


def _resolve_argv(argv: Sequence[str]) -> list[str]:
    """``workgraph`` without it on PATH runs this interpreter's workgraph."""
    out = list(argv)
    if out and out[0] == "workgraph" and shutil.which("workgraph") is None:
        out = [sys.executable, "-m", "workgraph", *out[1:]]
    return out


def default_runner(
    argv: Sequence[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # argv list, never a shell string
        _resolve_argv(argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


# ---- plan --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Step:
    id: str
    title: str
    run: tuple[str, ...] = ()
    human: str = ""
    command: str = ""
    check: tuple[str, ...] = ()
    fix: str = ""
    timeout: int = DEFAULT_TIMEOUT


@dataclass(frozen=True, slots=True)
class Plan:
    name: str
    title: str
    steps: tuple[Step, ...]
    vars: dict[str, dict[str, str]] = field(default_factory=dict)
    source: str = ""


def builtin_plans() -> list[str]:
    return sorted(p.stem for p in PLANS_DIR.glob("*.toml"))


def _argv(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(a, str) and a for a in value)
    ):
        raise ValueError(f"{where}: must be a non-empty list of strings (argv)")
    return tuple(value)


def parse_plan(data: dict[str, Any], *, default_name: str, source: str) -> Plan:
    name = str(data.get("name") or default_name)
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"{source}: plan name {name!r} must be letters, digits, _.-")
    raw_vars = data.get("vars", {})
    if not isinstance(raw_vars, dict):
        raise ValueError(f"{source}: [vars] must be a table")
    plan_vars: dict[str, dict[str, str]] = {}
    for key, spec in raw_vars.items():
        if not isinstance(spec, dict):
            spec = {"default": str(spec)}
        plan_vars[str(key)] = {k: str(v) for k, v in spec.items()}
    raw_steps = data.get("step")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError(f"{source}: a plan needs at least one [[step]]")
    steps: list[Step] = []
    seen: set[str] = set()
    for i, raw in enumerate(raw_steps, 1):
        where = f"{source}: step {i}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: must be a table")
        sid = str(raw.get("id") or "")
        if not _NAME_RE.fullmatch(sid):
            raise ValueError(f"{where}: needs an id (letters, digits, _.-)")
        if sid in seen:
            raise ValueError(f"{where}: duplicate id {sid!r}")
        seen.add(sid)
        run = _argv(raw.get("run"), f"{where} run")
        human = str(raw.get("human") or "")
        if bool(run) == bool(human):
            raise ValueError(f"{where} ({sid}): give exactly one of run or human")
        command = str(raw.get("command") or "")
        if human and not command:
            raise ValueError(f"{where} ({sid}): a human step needs command")
        timeout = raw.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(timeout, int) or timeout <= 0:
            raise ValueError(f"{where} ({sid}): timeout must be a positive integer")
        steps.append(
            Step(
                id=sid,
                title=str(raw.get("title") or sid),
                run=run,
                human=human,
                command=command,
                check=_argv(raw.get("check"), f"{where} check"),
                fix=str(raw.get("fix") or ""),
                timeout=timeout,
            )
        )
    return Plan(
        name=name,
        title=str(data.get("title") or name),
        steps=tuple(steps),
        vars=plan_vars,
        source=source,
    )


def load_plan(ref: str) -> Plan:
    """A built-in plan name, or a path to a plan TOML file."""
    path = Path(ref).expanduser()
    if not path.is_file():
        if not _NAME_RE.fullmatch(ref) or not (PLANS_DIR / f"{ref}.toml").is_file():
            raise ValueError(
                f"no plan {ref!r}: built-in plans are {', '.join(builtin_plans())}, "
                "or pass a path to a TOML file"
            )
        path = PLANS_DIR / f"{ref}.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return parse_plan(data, default_name=path.stem, source=str(path))


# ---- variables ---------------------------------------------------------------------
def parse_vars(items: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"--var {item!r}: expected key=value")
        if looks_secret(value):
            raise ValueError(
                f"--var {key}: the value looks like a secret; plan variables are "
                "stored in the plan state, so pass a reference instead"
            )
        out[key] = value
    return out


def resolve_vars(plan: Plan, given: dict[str, str], paths: HubPaths) -> dict[str, str]:
    values = {"home": str(paths.home)}
    for key, spec in plan.vars.items():
        if "default" in spec:
            values[key] = spec["default"]
    values.update(given)
    used = {
        m
        for step in plan.steps
        for text in (*step.run, *step.check, step.command, step.human)
        for m in _VAR_RE.findall(text)
    }
    missing = sorted(used - values.keys())
    if missing:
        hints = [
            f"--var {k}=..." + (f"  ({plan.vars[k]['help']})" if k in plan.vars and
                                plan.vars[k].get("help") else "")
            for k in missing
        ]  # fmt: skip
        raise ValueError(f"plan {plan.name} needs: " + "; ".join(hints))
    return values


def substitute(text: str, values: dict[str, str]) -> str:
    return _VAR_RE.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _sub_argv(argv: Sequence[str], values: dict[str, str]) -> list[str]:
    return [substitute(a, values) for a in argv]


# ---- state -------------------------------------------------------------------------
def state_path(paths: HubPaths, plan_name: str) -> Path:
    return paths.agents_dir / "setup" / f"{plan_name}.json"


def load_state(paths: HubPaths, plan_name: str) -> dict[str, Any]:
    path = state_path(paths, plan_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"plan": plan_name, "vars": {}, "steps": {}}
    if not isinstance(data, dict) or not isinstance(data.get("steps"), dict):
        return {"plan": plan_name, "vars": {}, "steps": {}}
    data.setdefault("vars", {})
    return data


def _save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    path = state_path(paths, str(state["plan"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def error_tail(text: str, lines: int = TAIL_LINES) -> str:
    """The last lines of a step's output, with secret-looking lines hidden."""
    tail = text.strip().splitlines()[-lines:]
    return "\n".join(
        "[line hidden: looks like a secret]" if looks_secret(line) else line
        for line in tail
    )


def _todo_status(paths: HubPaths, iid: str) -> str:
    for item_id, item in todo.list_items(paths, include_closed=True):
        if item_id == iid:
            return str(item.get("status") or "open")
    return "missing"


# ---- run ---------------------------------------------------------------------------
@dataclass
class RunResult:
    code: int
    lines: list[str] = field(default_factory=list)


def _exec(
    runner: Runner, argv: list[str], timeout: int
) -> tuple[int, str]:  # (returncode, combined output)
    try:
        proc = runner(argv, timeout)
    except FileNotFoundError:
        return 127, f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    return proc.returncode, f"{proc.stdout or ''}\n{proc.stderr or ''}"


def run_plan(
    paths: HubPaths,
    plan: Plan,
    given_vars: dict[str, str] | None = None,
    *,
    resume: bool = False,
    dry_run: bool = False,
    runner: Runner = default_runner,
    echo: Callable[[str], None] = print,
) -> int:
    """Walk the plan; return 0 (done), 1 (step failed) or 3 (paused)."""
    previous = load_state(paths, plan.name)
    stored = {k: str(v) for k, v in previous.get("vars", {}).items()}
    given = {**(stored if resume else {}), **(given_vars or {})}
    values = resolve_vars(plan, given, paths)
    state: dict[str, Any] = previous if resume else {"plan": plan.name, "steps": {}}
    state["vars"] = {k: v for k, v in given.items() if k != "home"}
    state["source"] = plan.source
    state.pop("last_error", None)
    steps_state: dict[str, dict[str, Any]] = state["steps"]
    total = len(plan.steps)
    echo(f"plan {plan.name}: {plan.title}" + ("  (dry run)" if dry_run else ""))

    def mark(step: Step, status: str, **extra: Any) -> None:
        steps_state[step.id] = {
            "status": status,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            **extra,
        }
        if not dry_run:
            _save_state(paths, state)

    for n, step in enumerate(plan.steps, 1):
        head = f"[{n}/{total}] {step.id}: {step.title}"
        current = steps_state.get(step.id, {})
        if resume and current.get("status") == "done":
            echo(f"{head}  done earlier")
            continue
        if dry_run:
            if step.run:
                echo(f"{head}  would run: {' '.join(_sub_argv(step.run, values))}")
            else:
                cmd = substitute(step.command, values)
                echo(f"{head}  human step (todo): {cmd}")
            continue
        if step.check:
            code, _ = _exec(runner, _sub_argv(step.check, values), step.timeout)
            if code == 0:
                mark(step, "done", note="already done (check passed)")
                echo(f"{head}  already done")
                continue
        if step.human:
            command = substitute(step.command, values)
            iid, _created = todo.add_item(
                paths,
                title=f"setup {plan.name}: {step.title}",
                command=command,
                why=substitute(step.human, values),
            )
            if _todo_status(paths, iid) == "done":
                mark(step, "done", todo=iid, note="human step done")
                echo(f"{head}  done (todo {iid})")
                continue
            mark(step, "waiting", todo=iid)
            echo(f"{head}  WAITING for you")
            echo(f"  {substitute(step.human, values)}")
            echo(f"  run: {command}")
            echo(
                f"  then: workgraph agents todo done {iid} && "
                f"workgraph agents setup {_plan_ref(plan)} --resume"
            )
            return EXIT_PAUSED
        argv = _sub_argv(step.run, values)
        code, output = _exec(runner, argv, step.timeout)
        if code == 0:
            mark(step, "done")
            echo(f"{head}  ok")
            continue
        tail = error_tail(output)
        fix = substitute(step.fix, values) if step.fix else "fix the error above"
        mark(step, "failed", exit=code, error=tail)
        state["last_error"] = {"step": step.id, "exit": code, "error": tail}
        _save_state(paths, state)
        echo(f"{head}  FAILED (exit {code})")
        echo(f"  command: {' '.join(argv)}")
        for line in tail.splitlines():
            echo(f"  | {line}")
        echo(f"  fix: {fix}")
        echo(f"  then: workgraph agents setup {_plan_ref(plan)} --resume")
        return EXIT_FAILED
    if not dry_run:
        state["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save_state(paths, state)
    echo(f"plan {plan.name}: " + ("dry run, nothing run" if dry_run else "all done"))
    return 0


def _plan_ref(plan: Plan) -> str:
    builtin = PLANS_DIR / f"{plan.name}.toml"
    if plan.source and Path(plan.source) != builtin:
        return plan.source
    return plan.name


def status_lines(paths: HubPaths, plan: Plan) -> list[str]:
    state = load_state(paths, plan.name)
    steps_state = state.get("steps", {})
    rows = [f"plan {plan.name}: {plan.title}"]
    for n, step in enumerate(plan.steps, 1):
        cur = steps_state.get(step.id, {})
        status = str(cur.get("status") or "pending")
        note = cur.get("note") or ""
        if cur.get("todo"):
            note = f"todo {cur['todo']}" + (f"; {note}" if note else "")
        if status == "failed":
            note = f"exit {cur.get('exit')}"
        kind = "human" if step.human else "run"
        rows.append(f"{n:>2}. {step.id:<16} {status:<8} {kind:<5} {step.title}"
                    + (f"  ({note})" if note else ""))  # fmt: skip
    last = state.get("last_error")
    if (
        isinstance(last, dict)
        and steps_state.get(last.get("step"), {}).get("status") == "failed"
    ):
        rows.append(f"last error in {last.get('step')}:")
        rows.extend(f"  | {line}" for line in str(last.get("error", "")).splitlines())
    return rows


# ---- CLI -----------------------------------------------------------------------------
def add_setup_parser(
    asub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    parser = asub.add_parser(
        "setup",
        help="Guided, resumable setup plan (built-in: "
        + ", ".join(builtin_plans())
        + ", or a TOML path)",
    )
    parser.add_argument("plan", help="Built-in plan name or path to a plan TOML")
    parser.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Plan variable, used as {KEY} in steps (repeatable)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--resume", action="store_true", help="Continue from the first step not done"
    )
    mode.add_argument("--status", action="store_true", help="Print the step table")
    mode.add_argument(
        "--dry-run", action="store_true", help="List the steps; run nothing"
    )


def cmd_setup(
    args: argparse.Namespace,
    paths: HubPaths,
    *,
    runner: Runner = default_runner,
) -> int:
    plan = load_plan(args.plan)
    if args.status:
        print("\n".join(status_lines(paths, plan)))
        return 0
    return run_plan(
        paths,
        plan,
        parse_vars(args.var),
        resume=args.resume,
        dry_run=args.dry_run,
        runner=runner,
    )
