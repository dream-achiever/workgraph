# SPDX-License-Identifier: Apache-2.0
"""Lessons ledger: the setup learns from its own mistakes (ADR-0044).

Loop:

1. **Capture (automatic).** After solving a problem, an agent that made a
   mistake or had to backtrack runs ``workgraph agents lessons add``. The
   instruction to do this ships in the capability-map block of AGENTS.md, so
   every client gets it. Repeats merge into one lesson and raise its count.
2. **Surface (automatic).** ``CAPABILITIES.md`` shows how many lessons wait per
   component; ``lessons list`` shows recurring ones first.
3. **Promote (gated).** ``lessons promote <id>`` writes the lesson into the
   component's own file (a skill's ``SKILL.md``) or the global AGENTS.md. Only
   a human approves this step, because lesson text comes from agent runs that
   read tickets, web pages and tool output, and unreviewed text in every
   agent's instructions is a prompt-injection channel.
4. **Keep (automatic).** Every sync re-renders promoted lessons, so a skill
   upgrade that overwrites ``SKILL.md`` gets its lessons back.

The ledger is ``~/.agents/lessons/ledger.json``. It never holds secrets: text
is length-limited, control characters are rejected, and URLs and shell-looking
text are refused at capture.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext

MAX_TEXT = 300
READY_COUNT = 2  # seen this often: suggest promotion
COMPONENT_RE = re.compile(r"^(rules|(skill|mcp|hook|chain|agent):[A-Za-z0-9_.-]+)$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SUSPECT_RE = re.compile(
    r"https?://|`|\$\(|\|\s*(sh|bash)\b|ignore (all |previous )|"
    r"(api[_-]?key|token|password|secret)\s*[:=]",
    re.I,
)

LESSONS_START = "<!-- LESSONS:START (managed by `workgraph agents lessons`) -->"
LESSONS_END = "<!-- LESSONS:END -->"
_BLOCK_RE = re.compile(r"<!-- LESSONS:START.*?<!-- LESSONS:END -->\n?", re.S)


def ledger_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "lessons" / "ledger.json"


def _load(paths: HubPaths) -> dict[str, Any]:
    path = ledger_path(paths)
    if not path.is_file():
        return {"lessons": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("lessons"), dict):
        raise ValueError(f"{path}: expected {{'lessons': {{...}}}}")
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = ledger_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _clean(label: str, text: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise ValueError(f"{label} is empty")
    if len(text) > MAX_TEXT:
        raise ValueError(f"{label} is over {MAX_TEXT} characters; say it shorter")
    if _CONTROL_RE.search(text) or _SUSPECT_RE.search(text):
        raise ValueError(
            f"{label} has a URL, backtick, shell text, secret-like text or an "
            "instruction to ignore rules; describe the mistake in plain words"
        )
    return text


def lesson_id(component: str, mistake: str) -> str:
    key = f"{component}\n{' '.join(mistake.lower().split())}"
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def add_lesson(
    paths: HubPaths,
    component: str,
    mistake: str,
    fix: str,
    session: str = "",
) -> tuple[str, int]:
    """Record a lesson; return ``(id, times seen)``. Same mistake merges."""
    if not COMPONENT_RE.match(component):
        raise ValueError(
            "component must be 'rules' or skill:/mcp:/hook:/chain:/agent:<name>"
        )
    mistake, fix = _clean("mistake", mistake), _clean("fix", fix)
    paths.agents_dir.joinpath("lessons").mkdir(parents=True, exist_ok=True)
    with open(ledger_path(paths).with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(paths)
        lid = lesson_id(component, mistake)
        entry = data["lessons"].setdefault(
            lid,
            {
                "component": component,
                "mistake": mistake,
                "fix": fix,
                "status": "pending",
                "count": 0,
                "sessions": [],
                "first_seen": time.strftime("%Y-%m-%d"),
            },
        )
        entry["count"] += 1
        entry["last_seen"] = time.strftime("%Y-%m-%d")
        if session and session not in entry["sessions"]:
            entry["sessions"].append(session)
        if entry["status"] == "pending":
            entry["fix"] = fix  # newest wording wins until it is promoted
        _save(paths, data)
        return lid, int(entry["count"])


def list_lessons(paths: HubPaths, status: str | None = None) -> list[tuple[str, Any]]:
    items = [
        (lid, e)
        for lid, e in _load(paths)["lessons"].items()
        if status is None or e["status"] == status
    ]
    return sorted(items, key=lambda i: (-i[1]["count"], i[0]))


def _target(paths: HubPaths, component: str) -> Path:
    kind, _, name = component.partition(":")
    if kind == "skill":
        return paths.skills_dir / name / "SKILL.md"
    return paths.instructions


def _render(lessons: list[Any]) -> str:
    lines = [LESSONS_START, "## Lessons learned (approved)", ""]
    for _lid, e in lessons:
        tag = "" if e["component"] == "rules" else f"[{e['component']}] "
        lines.append(f"- {tag}Mistake: {e['mistake']} Fix: {e['fix']}")
    lines.append(LESSONS_END)
    return "\n".join(lines) + "\n"


def _apply_block(ctx: SyncContext, path: Path, lessons: list[Any]) -> bool:
    if not path.is_file():
        ctx.warn(f"lessons: {ctx.paths.display(path)} is missing; lessons not applied")
        return False
    old = path.read_text(encoding="utf-8")
    block = _render(lessons)
    if _BLOCK_RE.search(old):
        new = _BLOCK_RE.sub(lambda _m: block, old, count=1)
    else:
        new = old.rstrip("\n") + "\n\n" + block
    return ctx.write_text(path, new)


def sync_lessons(ctx: SyncContext) -> None:
    """Re-render promoted lessons into their targets (idempotent)."""
    try:
        applied = [i for i in list_lessons(ctx.paths) if i[1]["status"] == "applied"]
    except (ValueError, OSError) as exc:
        ctx.warn(f"lessons: {exc}")
        return
    by_target: dict[Path, list[Any]] = {}
    for item in applied:
        by_target.setdefault(_target(ctx.paths, item[1]["component"]), []).append(item)
    for path, items in by_target.items():
        if _apply_block(ctx, path, items):
            ctx.change(f"lessons: {ctx.paths.display(path)}")


def promote_lesson(ctx: SyncContext, lid: str) -> Path:
    with open(
        ledger_path(ctx.paths).with_suffix(".lock"), "w", encoding="utf-8"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(ctx.paths)
        entry = data["lessons"].get(lid)
        if entry is None:
            raise ValueError(f"no lesson {lid}")
        target = _target(ctx.paths, entry["component"])
        if not target.is_file():
            raise ValueError(
                f"{entry['component']}: {ctx.paths.display(target)} does not exist"
            )
        entry["status"] = "applied"
        _save(ctx.paths, data)
    sync_lessons(ctx)
    return target


def retag_lesson(paths: HubPaths, lid: str, component: str) -> str:
    """Move a *pending* lesson to another component; return its new id.

    Routing only: the lesson stays pending and still needs a human to promote
    it. Applied or rejected lessons are refused. A lesson that already exists
    under the new component absorbs the count and sessions.
    """
    if not COMPONENT_RE.match(component):
        raise ValueError(
            "component must be 'rules' or skill:/mcp:/hook:/chain:/agent:<name>"
        )
    with open(ledger_path(paths).with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(paths)
        entry = data["lessons"].get(lid)
        if entry is None:
            raise ValueError(f"no lesson {lid}")
        if entry.get("status") != "pending":
            raise ValueError(
                f"lesson {lid} is {entry.get('status')}; only pending lessons move"
            )
        if entry["component"] == component:
            return lid
        new = lesson_id(component, entry["mistake"])
        moved = dict(entry, component=component)
        moved.setdefault("retagged_from", []).append(entry["component"])
        if new in data["lessons"]:
            old = data["lessons"][new]
            old["count"] = int(old.get("count", 0)) + int(entry.get("count", 0))
            old["sessions"] = list(
                dict.fromkeys(old.get("sessions", []) + entry.get("sessions", []))
            )
        else:
            data["lessons"][new] = moved
        del data["lessons"][lid]
        _save(paths, data)
        return new


def unapply_lesson(ctx: SyncContext, lid: str) -> Path:
    """Roll back a promoted lesson: back to pending, its target re-rendered.

    Used by the feedback loop when an automatically applied lesson did not
    stop the mistake. The target keeps the other applied lessons; with none
    left the managed block is removed.
    """
    with open(
        ledger_path(ctx.paths).with_suffix(".lock"), "w", encoding="utf-8"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(ctx.paths)
        entry = data["lessons"].get(lid)
        if entry is None:
            raise ValueError(f"no lesson {lid}")
        if entry.get("status") != "applied":
            raise ValueError(f"lesson {lid} is {entry.get('status')}, not applied")
        entry["status"] = "pending"
        entry["rolled_back"] = int(entry.get("rolled_back", 0)) + 1
        _save(ctx.paths, data)
    target = _target(ctx.paths, entry["component"])
    rest = [
        i
        for i in list_lessons(ctx.paths, "applied")
        if _target(ctx.paths, i[1]["component"]) == target
    ]
    if rest:
        _apply_block(ctx, target, rest)
    elif target.is_file():
        old = target.read_text(encoding="utf-8")
        new = _BLOCK_RE.sub("", old).rstrip("\n") + "\n"
        if new != old:
            ctx.write_text(target, new)
    return target


def reject_lesson(paths: HubPaths, lid: str) -> None:
    with open(ledger_path(paths).with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(paths)
        if lid not in data["lessons"]:
            raise ValueError(f"no lesson {lid}")
        data["lessons"][lid]["status"] = "rejected"
        _save(paths, data)


def pending_counts(paths: HubPaths) -> dict[str, int]:
    """Pending lessons per component (for the capability map)."""
    try:
        items = list_lessons(paths, "pending")
    except (ValueError, OSError):
        return {}
    counts: dict[str, int] = {}
    for _lid, e in items:
        counts[e["component"]] = counts.get(e["component"], 0) + 1
    return dict(sorted(counts.items()))
