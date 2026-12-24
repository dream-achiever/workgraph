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
import json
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
    ("agents/mcp_gate_store.py", "append"): (
        "fcntl lock file of the audit log: opened only to flock it, nothing is "
        "written; the log itself is appended with O_APPEND under that lock"
    ),
    ("agents/worklog_store.py", "_locked"): (
        "fcntl lock file: opened only to flock it, nothing is written; its name "
        "is shared with older installed versions"
    ),
    ("agents/schedule/runner.py", "_start_lane"): (
        "the log file is handed to a detached child as stdout/stderr; the "
        "child writes it, not this process"
    ),
    ("agents/study/pack/background.py", "start"): (
        "the log file is handed to a background child as stdout/stderr"
    ),
    ("agents/study/siteindex/signin_close.py", "start"): (
        "the log file is handed to a background child as stdout/stderr"
    ),
    ("daemon_reindex.py", "spawn_background_reindex"): (
        "the log file is handed to the daemon child as stdout/stderr"
    ),
}

# (file, function) -> why a direct write_text(json.dumps(...)) is fine there
JSON_WRITE_ALLOW: dict[tuple[str, str], str] = {}

_TEMP_DIR = (
    "scratch file in a fresh temp folder of this call; nobody else reads it "
    "and the folder is removed afterwards"
)
_DEV_OUT = (
    "a path the developer chose (--out/--dir) in a foreground command; it may "
    "be /dev/stdout or a pipe, which an atomic replace cannot write"
)

# (file, function) -> why an in-place Path.write_text/write_bytes is fine there
WRITE_ALLOW: dict[tuple[str, str], str] = {
    ("agents/patch_stage.py", "test_in_copy"): _TEMP_DIR,
    ("agents/pending.py", "_sandbox"): _TEMP_DIR,
    ("agents/study/pack/sanity.py", "_node_check"): _TEMP_DIR,
    ("agents/study/siteindex/pdf.py", "text_of"): _TEMP_DIR,
    ("agents/career/cli.py", "_brag"): _DEV_OUT,
    ("agents/career/cli_stories.py", "_export"): _DEV_OUT,
    ("agents/career/cli_stories_safe.py", "_redact"): _DEV_OUT,
    ("agents/verify_text.py", "cmd_verify_text"): _DEV_OUT,
    ("agents/study/pack/learn.py", "export_anki"): _DEV_OUT,
    ("agents/study/pack/learn.py", "export_markdown"): _DEV_OUT,
    ("agents/career/fde_data.py", "generate"): _DEV_OUT + " (a new, empty folder)",
    ("agents/career/fde_sim.py", "prepare"): _DEV_OUT + " (a new, empty folder)",
    ("agents/bundle.py", "_write"): _DEV_OUT + " (the bundle folder)",
}

_LOCK_FILE = (
    "fcntl lock file: opened only to flock it, nothing is written; its name "
    "is shared with older installed versions"
)

# (file, function) -> why open(..., "w"/"x"), os.open(O_TRUNC) or
# os.open(O_APPEND) is fine there
OPEN_ALLOW: dict[tuple[str, str], str] = {
    ("agents/brief/runner.py", "_lock"): _LOCK_FILE,
    ("agents/evolve/runner.py", "_lock"): _LOCK_FILE,
    ("agents/lessons.py", "add_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "promote_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "retag_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "unapply_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "reject_lesson"): _LOCK_FILE,
    ("agents/schedule/runner.py", "_flock"): _LOCK_FILE,
    ("agents/sync.py", "run_sync"): _LOCK_FILE,
    ("agents/todo.py", "_locked"): _LOCK_FILE,
    ("agents/mcp_install.py", "_extract_member"): (
        "extracts into a fresh temp folder; the checked binary is then renamed "
        "into place"
    ),
    ("agents/study/videos/talks.py", "_cookie_jar"): _TEMP_DIR,
    ("agents/mcp_gate_store.py", "append"): (
        "hash-chained audit log: reading the previous head, the O_APPEND write "
        "and the new head must sit in one critical section under the gate's "
        "own lock file"
    ),
}

# (file, function) -> why calling fcntl directly is fine there
FCNTL_ALLOW: dict[tuple[str, str], str] = {
    ("agents/backup.py", "run_backup"): _LOCK_FILE,
    ("agents/brief/runner.py", "_lock"): _LOCK_FILE,
    ("agents/evolve/runner.py", "_lock"): _LOCK_FILE,
    ("agents/lessons.py", "add_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "promote_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "retag_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "unapply_lesson"): _LOCK_FILE,
    ("agents/lessons.py", "reject_lesson"): _LOCK_FILE,
    ("agents/mcp_gate_store.py", "append"): _LOCK_FILE,
    ("agents/schedule/runner.py", "_flock"): _LOCK_FILE,
    ("agents/study/pack/improve.py", "_lock"): _LOCK_FILE,
    ("agents/study/notes/kb.py", "_writer_lock"): _LOCK_FILE,
    ("agents/study/pack/rebuild.py", "lock"): _LOCK_FILE,
    ("agents/study/pack/runner.py", "_generation_lock"): _LOCK_FILE,
    ("agents/sync.py", "run_sync"): _LOCK_FILE,
    ("agents/todo.py", "_locked"): _LOCK_FILE,
    ("agents/worklog_store.py", "_locked"): _LOCK_FILE,
    ("instance.py", "acquire"): (
        "single-instance lock held for the daemon's life, the pid written into "
        "the lock file it holds"
    ),
    ("instance.py", "release"): "releases the single-instance lock",
    ("agents/study/siteindex/headless.py", "_lifeline"): (
        "F_DUPFD_CLOEXEC on pipe descriptors for Chrome; no file state"
    ),
}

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
        arg = call.args[pos] if len(call.args) > pos else None
        if isinstance(arg, ast.Constant):
            mode = arg.value
        for k in call.keywords:
            if k.arg == "mode" and isinstance(k.value, ast.Constant):
                mode = k.value.value
        if isinstance(mode, str) and _APPEND_MODE.match(mode):
            found.append((rel, func, line))
    _check("append with state.append_line", found, APPEND_ALLOW)


# SyncContext.write_text(path, text) is itself an atomic writer (a unique
# mkstemp temp file and os.replace): calls on these receivers are not Path
# writes.
_ATOMIC_RECEIVERS = ("ctx", "SyncContext(")


def test_no_in_place_write_text_or_write_bytes() -> None:
    """``Path.write_text/write_bytes`` truncate first: a kill or a job timeout
    mid-write leaves half a file. Use ``state.write_text_atomic`` /
    ``state.write_bytes_atomic``."""
    found = []
    for rel, func, line, call in _calls():
        f = call.func
        if rel == STATE or not isinstance(f, ast.Attribute):
            continue
        if f.attr not in ("write_text", "write_bytes"):
            continue
        if ast.unparse(f.value).startswith(_ATOMIC_RECEIVERS):
            continue
        found.append((rel, func, line))
    _check("write state with state.write_text_atomic", found, WRITE_ALLOW)


def _int_flags(node: ast.AST) -> set[str]:
    return {
        n.attr
        for n in ast.walk(node)
        if isinstance(n, ast.Attribute) and _dotted(n.value) == "os"
    }


def test_no_truncating_or_appending_open() -> None:
    """``open(p, "w")`` and ``os.open(p, O_TRUNC)`` write in place;
    ``os.open(p, O_APPEND)`` appends without the lock. Use the state writers."""
    found = []
    for rel, func, line, call in _calls():
        if rel == STATE:
            continue
        name = _dotted(call.func)
        if name == "os.open" and len(call.args) > 1:
            if _int_flags(call.args[1]) & {"O_TRUNC", "O_APPEND"}:
                found.append((rel, func, line))
            continue
        if isinstance(call.func, ast.Name) and call.func.id == "open":
            pos = 1
        elif isinstance(call.func, ast.Attribute) and call.func.attr == "open":
            if name.startswith(("os.", "webbrowser.")):
                continue
            pos = 0  # Path.open(mode)
        else:
            continue
        mode: object = None
        arg = call.args[pos] if len(call.args) > pos else None
        if isinstance(arg, ast.Constant):
            mode = arg.value
        for k in call.keywords:
            if k.arg == "mode" and isinstance(k.value, ast.Constant):
                mode = k.value.value
        if isinstance(mode, str) and set(mode) & set("wx"):
            found.append((rel, func, line))
    _check("write state with the state writers", found, OPEN_ALLOW)


def test_no_fcntl_outside_state() -> None:
    """Locks go through ``state.locked`` / ``state.append_text``; a direct
    ``fcntl`` call needs a reason (``from fcntl import`` would hide calls)."""
    found = [
        (rel, func, line)
        for rel, func, line, call in _calls()
        if rel != STATE and _dotted(call.func).startswith("fcntl.")
    ]
    hidden = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "fcntl":
                hidden.append(f"  {path.relative_to(SRC)}:{node.lineno}")
            if isinstance(node, ast.Import):
                hidden += [
                    f"  {path.relative_to(SRC)}:{node.lineno}: as {a.asname}"
                    for a in node.names
                    if a.name == "fcntl" and a.asname
                ]
    assert not hidden, "import fcntl plainly (ADR-0102):\n" + "\n".join(hidden)
    _check("lock with state.locked", found, FCNTL_ALLOW)


# -- direct JSON reads (baseline that only shrinks, ADR-0102 addendum) -------

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# "file::function" -> direct reads there today; lower or drop an entry when a
# site moves to state.read_json, never raise or add one
JSON_READ_BASELINE = FIXTURES / "json_read_baseline.json"
# the list as it was on 2026-12-24, never edited: the live list must stay in it
JSON_READ_FROZEN = FIXTURES / "json_read_baseline_frozen.json"


def _reads_a_file(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("read_text", "read_bytes")
        for n in ast.walk(node)
    )


def _json_read_sites() -> dict[str, int]:
    """``json.loads(<...>.read_text()/read_bytes())`` and ``json.load(...)``
    outside state.py, counted per file and function."""
    out: dict[str, int] = {}
    for rel, func, _line, call in _calls():
        if rel == STATE or not call.args:
            continue
        name = _dotted(call.func)
        direct = name.endswith("json.loads") and _reads_a_file(call.args[0])
        if direct or name.endswith("json.load"):
            key = f"{rel}::{func}"
            out[key] = out.get(key, 0) + 1
    return out


def _json_read_problems(
    found: dict[str, int], allowed: dict[str, int], frozen: dict[str, int]
) -> list[str]:
    bad = [
        f"  {k}: {n} direct read(s), baseline {allowed.get(k, 0)}"
        for k, n in sorted(found.items())
        if n > allowed.get(k, 0)
    ]
    bad += [
        f"  {k}: baseline {n} but {found.get(k, 0)} found (lower or remove it)"
        for k, n in sorted(allowed.items())
        if found.get(k, 0) < n
    ]
    bad += [
        f"  {k}: baseline {n} is above the frozen {frozen.get(k, 0)} "
        "(it may only shrink)"
        for k, n in sorted(allowed.items())
        if n > frozen.get(k, 0)
    ]
    return bad


def test_no_new_direct_json_read() -> None:
    """Saved JSON is read with ``state.read_json`` (missing -> default,
    broken -> set aside and reported, old version -> migrated). The direct
    reads of 2026-12-24 are a baseline that may only shrink, and an entry
    that matches nothing fails."""
    allowed = json.loads(JSON_READ_BASELINE.read_text(encoding="utf-8"))
    frozen = json.loads(JSON_READ_FROZEN.read_text(encoding="utf-8"))
    bad = _json_read_problems(_json_read_sites(), allowed, frozen)
    assert not bad, "read JSON state with state.read_json (ADR-0102):\n" + "\n".join(
        bad
    )


def test_json_read_guard_catches_growth_and_stale_entries() -> None:
    """The guard itself: a new site, a stale entry and a grown entry fail."""
    frozen = {"a.py::f": 2}
    assert _json_read_problems({"a.py::f": 2}, {"a.py::f": 2}, frozen) == []
    assert _json_read_problems({"a.py::f": 1}, {"a.py::f": 1}, frozen) == []
    assert _json_read_problems({"b.py::g": 1}, {"a.py::f": 0}, frozen)  # new site
    assert _json_read_problems({}, {"a.py::f": 2}, frozen)  # stale entry
    assert _json_read_problems({"a.py::f": 3}, {"a.py::f": 3}, frozen)  # grown
