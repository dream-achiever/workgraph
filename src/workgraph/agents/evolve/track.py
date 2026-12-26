# SPDX-License-Identifier: Apache-2.0
"""Progress of accepted ideas, derived from evidence only (ADR-0079).

A model never sets a status. Each accepted idea carries evidence checks (the
``plan`` check kinds: path, grep, no_grep, glob_min, git_ancestor, test) that
all failed when it was accepted, so they measure the new work. Every run:

* all checks pass                    -> ``done``
* was done, a check fails again      -> ``regressed``
* some checks pass or a commit names the idea id -> ``in-progress``
* otherwise                          -> ``planned``

Every status change is appended to the idea's history with the check
outcomes that caused it.
"""

from __future__ import annotations

import datetime as dt
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.hub.plan_evidence import KINDS, run_check

_REL_OK = re.compile(r"^(?!/)(?!.*\.\.)[\w./*\-@+ ]+$")
# a test check runs unattended, so arguments are allowlisted one by one:
# a fixed runner prefix, a few harmless flags, and relative test paths or
# node ids. Options that load code or config (-p, -c, --rootdir, ...) fail.
_TEST_PREFIXES = (
    ["uv", "run", "--quiet", "pytest"],
    ["uv", "run", "pytest"],
    ["uv", "run", "python", "-m", "pytest"],
    ["python3", "-m", "pytest"],
    ["python", "-m", "pytest"],
    ["pytest"],
)
_TEST_FLAGS = {"-q", "-x", "--quiet", "-v"}
_NODE_OK = re.compile(
    r"^(?!/)(?!.*\.\.)[\w./\-]+\.py(::[\w\[\]\-.]+)*$" r"|^(?!/)(?!.*\.\.)[\w./\-]+/?$"
)
_NPM_OK = (["npm", "test"], ["npm", "test", "--silent"], ["npm", "run", "test"])


def test_command_problem(cmd: str) -> str:
    """Why this unattended test command is refused ('' when allowed)."""
    try:
        tokens = shlex.split(cmd)
    except ValueError as exc:
        return f"test: {exc}"
    if any(tokens == list(t) for t in _NPM_OK):
        return ""
    prefix = next((p for p in _TEST_PREFIXES if tokens[: len(p)] == p), None)
    if prefix is None:
        return "test: only pytest or npm test commands may run unattended"
    rest = tokens[len(prefix) :]
    paths = [t for t in rest if not t.startswith("-")]
    bad = [t for t in rest if t.startswith("-") and t not in _TEST_FLAGS]
    bad += [t for t in paths if not _NODE_OK.match(t)]
    if bad:
        return f"test: argument(s) not allowed unattended: {' '.join(bad)}"
    if not paths:
        return "test: name the test file(s) that prove the idea"
    return ""


MAX_PATTERN = 200
# a quantified group that itself holds a quantifier, e.g. (a+)+ or (\w*x)*:
# the shape behind catastrophic backtracking
_NESTED_QUANT = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*[+*{]")


def regex_risk(pattern: str) -> str:
    """Why a model-written pattern may backtrack for ever ('' when bounded)."""
    if len(pattern) > MAX_PATTERN:
        return f"pattern longer than {MAX_PATTERN} characters"
    if re.search(r"\\[1-9]|\(\?P=", pattern):
        return "back-references are not allowed"
    if _NESTED_QUANT.search(pattern):
        return "nested quantifiers are not allowed (catastrophic backtracking)"
    return ""


def check_problem(check: Any) -> str:
    """Why a check is not acceptable ('' when it is)."""
    if not isinstance(check, dict) or len(check) != 1:
        return f"malformed check {check!r}"
    kind, arg = next(iter(check.items()))
    if kind not in KINDS:
        return f"unknown check kind {kind!r}"
    if kind == "path":
        return (
            "" if isinstance(arg, str) and _REL_OK.match(arg) else "path: relative path"
        )
    if kind in ("grep", "no_grep"):
        if not isinstance(arg, dict) or not isinstance(arg.get("path"), str):
            return f"{kind}: needs {{path, pattern}}"
        if not _REL_OK.match(arg["path"]) or not arg.get("pattern"):
            return f"{kind}: relative path and a pattern"
        pattern = str(arg["pattern"])
        slow = regex_risk(pattern)
        if slow:
            return f"{kind}: {slow}"
        try:
            re.compile(pattern)
        except re.error as exc:
            return f"{kind}: bad pattern ({exc})"
        return ""
    if kind == "glob_min":
        ok = isinstance(arg, dict) and isinstance(arg.get("pattern"), str)
        return (
            "" if ok and _REL_OK.match(arg["pattern"]) else "glob_min: {pattern, min}"
        )
    if kind == "git_ancestor":
        return (
            "" if re.fullmatch(r"[0-9a-f]{7,40}", str(arg)) else "git_ancestor: a sha"
        )
    if kind == "test":
        return test_command_problem(str(arg).strip())
    return ""


def _check_path(check: dict[str, Any]) -> str:
    kind, arg = next(iter(check.items()))
    if kind == "path":
        return str(arg)
    if isinstance(arg, dict):
        return str(arg.get("path") or arg.get("pattern") or "")
    return ""


def strip_repo_prefix(check: Any, root: Path, alias: str = "") -> Any:
    """``LLD-Practice/x.md`` -> ``x.md`` when the model repeated the repo name
    (the folder name, or ``alias``: the repo key it was shown, e.g. ``hub``)."""
    if not isinstance(check, dict) or len(check) != 1:
        return check
    kind, arg = next(iter(check.items()))
    for name in dict.fromkeys(n for n in (root.name, alias) if n):
        prefix = name + "/"
        if (root / name).exists():
            continue  # a real sub-folder of the same name
        if kind == "path" and isinstance(arg, str) and arg.startswith(prefix):
            return {kind: arg[len(prefix) :]}
        if isinstance(arg, dict) and str(arg.get("path", "")).startswith(prefix):
            return {kind: {**arg, "path": str(arg["path"])[len(prefix) :]}}
    return check


def invented_tree(check: Any, root: Path) -> str:
    """A check under a top-level folder the repo does not have is invented."""
    rel = _check_path(check) if isinstance(check, dict) and check else ""
    first = rel.split("/", 1)[0]
    if "/" not in rel or not first or any(c in first for c in "*?["):
        return ""  # a new top-level file, or a glob: allowed
    if (root / first).is_dir():
        return ""
    return f"folder {first}/ does not exist in {root.name}"


def outcomes(
    idea: dict[str, Any], root: Path, tests: bool = True
) -> list[tuple[str, str]]:
    return [run_check(c, root, tests=tests) for c in idea.get("evidence") or []]


def linked_commits(iid: str, repos: list[Path]) -> list[str]:
    out: list[str] = []
    for repo in repos:
        try:
            done = subprocess.run(
                ["git", "-C", str(repo), "log", "--all", "--fixed-strings",
                 f"--grep={iid}", "--format=%h %s"],
                capture_output=True, text=True, timeout=30, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            continue
        out += [f"{repo.name} {line}" for line in done.stdout.splitlines() if line]
    return out


def derive(previous: str, results: list[tuple[str, str]], commits: list[str]) -> str:
    passed = sum(1 for o, _ in results if o == "pass")
    if results and passed == len(results):
        return "done"
    if previous in ("done", "regressed"):
        return "regressed"
    if passed or commits:
        return "in-progress"
    return "planned"


def accept_problem(idea: dict[str, Any], root: Path) -> str:
    """Why this idea cannot be accepted yet ('' when it can)."""
    checks = idea.get("evidence") or []
    if not checks:
        return "no evidence checks; add one with `evolve ideas evidence ID --add ...`"
    # A practice task (career track) creates its own new folder on purpose.
    new_dirs = idea.get("track") == "career"
    bad = [
        p
        for c in checks
        if (p := check_problem(c) or ("" if new_dirs else invented_tree(c, root)))
    ]
    if bad:
        return "; ".join(bad)
    res = outcomes(idea, root, tests=True)
    passing = [d for o, d in res if o == "pass"]
    unknown = [d for o, d in res if o not in ("pass", "fail")]
    if passing:
        return (
            "these checks pass already, so they cannot measure the new work: "
            + "; ".join(passing)
        )
    if unknown:
        return "these checks cannot be decided here: " + "; ".join(unknown)
    return ""


def update(
    idea: dict[str, Any],
    root: Path,
    repos: list[Path],
    today: dt.date,
    tests: bool = True,
    measure: Callable[[dict[str, Any]], tuple[str, str] | None] | None = None,
) -> str | None:
    """Re-derive the status in place; return the new status when it changed.

    ``measure`` reads the idea's target metric (``proof.outcome``) as one more
    check, so an idea with a target is done only when the metric rose."""
    res = outcomes(idea, root, tests=tests)
    if idea.get("target") and res and all(o == "pass" for o, _ in res):
        idea.setdefault("changed_on", today.isoformat())
    extra = measure(idea) if measure is not None else None
    if extra is not None:
        res.append(extra)
    commits = linked_commits(str(idea["id"]), repos)
    previous = str(idea.get("status"))
    status = derive(previous, res, commits)
    idea["checks"] = [{"outcome": o, "detail": d} for o, d in res]
    idea["passed"] = sum(1 for o, _ in res if o == "pass")
    idea["commits"] = commits
    idea["checked"] = today.isoformat()
    if status == previous:
        return None
    idea["status"] = status
    idea.setdefault("history", []).append(
        {
            "day": today.isoformat(),
            "from": previous,
            "to": status,
            "why": [f"{o}: {d}" for o, d in res] + [f"commit {c}" for c in commits[:3]],
        }
    )
    if status == "done":
        idea["done_on"] = today.isoformat()
    return status
