# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: state goes through ``workgraph.state``; these scans keep it so.

Each test walks the syntax tree of every module in ``src/workgraph`` and fails
on a pattern that can corrupt state, tear a log line, hit "database is
locked" or hang forever. An allowlist entry names the file and the function
and says why the pattern is safe there; an entry that no longer matches
anything fails too, so the list never goes stale.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "workgraph"
STATE = "state.py"

# (file under src/workgraph, enclosing function) -> why it is safe
APPEND_ALLOW: dict[tuple[str, str], str] = {
    ("agents/backup.py", "run_backup"): (
        "fcntl lock file: opened only to flock it, nothing is written; its name "
        "is shared with older installed versions"
    ),
    ("agents/mcp_gate.py", "append"): (
        "fcntl lock file of the audit log: opened only to flock it, nothing is "
        "written; the log itself is appended with O_APPEND under that lock"
    ),
    ("agents/worklog.py", "_locked"): (
        "fcntl lock file: opened only to flock it, nothing is written; its name "
        "is shared with older installed versions"
    ),
    ("agents/schedule/runner.py", "_start_lane"): (
        "the log file is handed to a detached child as stdout/stderr; the "
        "child writes it, not this process"
    ),
    ("agents/study/background.py", "start"): (
        "the log file is handed to a background child as stdout/stderr"
    ),
    ("agents/study/siteindex_signin_close.py", "start"): (
        "the log file is handed to a background child as stdout/stderr"
    ),
    ("daemon.py", "spawn_background_reindex"): (
        "the log file is handed to the daemon child as stdout/stderr"
    ),
}

# (file, function) -> why a direct write_text(json.dumps(...)) is fine there
JSON_WRITE_ALLOW: dict[tuple[str, str], str] = {}

_SUBPROCESS = {"run", "call", "check_call", "check_output"}
_APPEND_MODE = re.compile(r"^[rwxbt+]*a[rwxbt+]*$")


class _Scan(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.stack: list[str] = []
        self.hits: list[tuple[str, str, int, ast.Call]] = []

    def _func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    def visit_Call(self, node: ast.Call) -> None:
        where = self.stack[-1] if self.stack else "<module>"
        self.hits.append((self.rel, where, node.lineno, node))
        self.generic_visit(node)


def _calls() -> Iterator[tuple[str, str, int, ast.Call]]:
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        scan = _Scan(rel)
        scan.visit(ast.parse(path.read_text(encoding="utf-8"), str(path)))
        yield from scan.hits


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    return ""


def _report(rule: str, hits: list[str], stale: list[str]) -> str:
    text = f"{rule} (ADR-0102):\n" + "\n".join(hits)
    if stale:
        text += "\nallowlist entries that match nothing (remove them):\n"
        text += "\n".join(stale)
    return text


def _check(
    rule: str, found: list[tuple[str, str, int]], allow: dict[tuple[str, str], str]
) -> None:
    hits = [f"  {r}:{n} in {f}()" for r, f, n in found if (r, f) not in allow]
    used = {(r, f) for r, f, _ in found}
    stale = [f"  {k}" for k in allow if k not in used]
    assert not hits and not stale, _report(rule, hits, stale)


def test_no_direct_json_write_text() -> None:
    """``x.write_text(json.dumps(...))`` is not atomic: use
    ``state.write_text_atomic`` / ``state.write_json_atomic``."""
    found = []
    for rel, func, line, call in _calls():
        if rel == STATE or not isinstance(call.func, ast.Attribute):
            continue
        if call.func.attr != "write_text" or not call.args:
            continue
        if any(
            isinstance(n, ast.Call) and _dotted(n.func).endswith("json.dumps")
            for n in ast.walk(call.args[0])
        ):
            found.append((rel, func, line))
    _check("write JSON state with state.write_json_atomic", found, JSON_WRITE_ALLOW)


def test_no_sqlite_connect_outside_state() -> None:
    """Every database opens through ``state.connect`` (busy wait, WAL for ours,
    read-only or immutable for another app's)."""
    found = [
        (rel, func, line)
        for rel, func, line, call in _calls()
        if rel != STATE and _dotted(call.func).endswith("sqlite3.connect")
    ]
    _check("open SQLite with state.connect", found, {})


def test_every_subprocess_call_has_a_timeout() -> None:
    """``subprocess.run/call/check_call/check_output`` need ``timeout=``
    (``None`` only with a comment saying why: a server or an interactive
    command). ``**kwargs`` does not count."""
    found = []
    for rel, func, line, call in _calls():
        name = _dotted(call.func)
        if not name.startswith("subprocess.") or name.split(".")[1] not in _SUBPROCESS:
            continue
        if not any(k.arg == "timeout" for k in call.keywords):
            found.append((rel, func, line))
    _check("give every subprocess call a timeout", found, {})


def test_no_subprocess_import_aliases() -> None:
    """Aliases (``from subprocess import run``) would hide calls from the scan."""
    hits = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                bad = [a.name for a in node.names if a.name in _SUBPROCESS]
                if bad:
                    hits.append(f"  {path.relative_to(SRC)}:{node.lineno}: {bad}")
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "subprocess" and a.asname:
                        hits.append(
                            f"  {path.relative_to(SRC)}:{node.lineno}: as {a.asname}"
                        )
    assert not hits, "import subprocess plainly (ADR-0102):\n" + "\n".join(hits)


def test_no_unlocked_append() -> None:
    """``open(path, "a")`` can interleave lines from two processes: use
    ``state.append_line``."""
    found = []
    for rel, func, line, call in _calls():
        if rel == STATE:
            continue
        if isinstance(call.func, ast.Name) and call.func.id == "open":
            pos = 1
        elif isinstance(call.func, ast.Attribute) and call.func.attr == "open":
            pos = 0  # Path.open(mode)
        else:
            continue
        mode: object = None
        if len(call.args) > pos and isinstance(call.args[pos], ast.Constant):
            mode = call.args[pos].value
        for k in call.keywords:
            if k.arg == "mode" and isinstance(k.value, ast.Constant):
                mode = k.value.value
        if isinstance(mode, str) and _APPEND_MODE.match(mode):
            found.append((rel, func, line))
    _check("append with state.append_line", found, APPEND_ALLOW)
