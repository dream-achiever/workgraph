# SPDX-License-Identifier: Apache-2.0
"""Write, find and inject capsules; per-session notice state.

A capsule is the previous agent's short summary plus facts workgraph collects
itself (first and latest requests, files edited, git state, open work items).
It is a lead, not evidence: the summary is grounding-checked against those
facts and the transcript, and every token no source contains is marked.

Layout under :func:`config.data_dir` (mode 700, files mode 600)::

    <project>/<stamp>-<session>.md   one capsule
    <project>/latest.md              symlink to the newest
    <project>/.consumed              capsules already injected at a start
    .state/<session>.json            notice throttle, capsule written
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.handoff import config
from workgraph.agents.handoff.assess import Assessment
from workgraph.agents.handoff.transcript import Stats

LEAD_NOTE = (
    "**How to use this capsule:** it is a lead, not evidence. Re-read the files and "
    "the work item before acting; anything not confirmed by a tool call in the new "
    "chat is `Unknown`."
)


def sh(argv: list[str], cwd: str | None = None) -> str:
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def project_of(cwd: str | None, base: Path | None = None) -> str:
    """The work-log project for ``cwd`` (same rule as ``agents work``)."""
    from workgraph.agents.worklog import project_name

    root = base or config.home()
    return project_name(Path(cwd or os.getcwd()), hub_dir=root / ".agents")


def _clip(text: str, n: int) -> str:
    text = text.strip()
    return text if len(text) <= n else text[:n] + " …"


def _work_items(project: str, base: Path) -> list[dict[str, Any]]:
    try:
        from workgraph.agents.context import HubPaths
        from workgraph.agents.worklog import open_item_summaries

        return open_item_summaries(HubPaths(base), project)
    except Exception:  # c) the work log is optional context, never a blocker
        from workgraph import report

        report.exception(
            "handoff",
            "read open work items",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return []


def _work_lines(items: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for it in items:
        out.append(f"- `{it.get('id')}` [{it.get('status')}] {it.get('title')}")
        nxt = it.get("next") or []
        if nxt:
            out.append(f"  - next: {nxt[0]}")
    return out


@dataclass
class Capsule:
    path: Path
    project: str
    unverified: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "project": self.project,
            "unverified": self.unverified,
        }


def render(
    s: Stats,
    a: Assessment,
    summary: str,
    reason: str,
    base: Path,
    now: dt.datetime | None = None,
) -> tuple[str, str, list[str]]:
    """``(project, markdown, unverified tokens)`` for one capsule."""
    from workgraph.agents import verify_text

    cwd = s.cwd or os.getcwd()
    project = project_of(cwd, base)
    items = _work_items(project, base)
    git = sh(["git", "status", "--short", "--branch"], cwd)
    stat = sh(["git", "diff", "--stat"], cwd)
    files = list(dict.fromkeys(reversed(s.files)))[:30]
    first = s.prompts[0] if s.prompts else "(not recorded)"
    recent = s.prompts[-3:]
    unverified: list[str] = []
    body = summary.strip()
    if body:
        sources = [
            git,
            stat,
            json.dumps(items),
            "\n".join(s.prompts),
            "\n".join(s.files),
            cwd,
        ]
        if s.source:
            with contextlib.suppress(OSError):
                sources.append(
                    Path(s.source).read_text(encoding="utf-8", errors="replace")
                )
        bad = verify_text.unverified(body, "\n".join(sources), home=str(base))
        unverified = [t.text for t in bad]
        body = verify_text.mark(body, bad).rstrip("\n")
    stamp = (now or clock.local()).strftime("%Y-%m-%d %H:%M")
    out = [
        f"# Context capsule: {project}",
        "",
        f"- Created: {stamp} from session `{s.session}` (model `{s.model or '?'}`, "
        f"{a.tokens // 1000}k tokens, {a.pct}% of window, {a.turns} prompts)",
        f"- Why a new chat: {reason or '; '.join(a.reasons) or 'requested'}",
        f"- Repo: `{cwd}` on `{s.branch or '?'}`",
        "",
        LEAD_NOTE,
        "",
        "## Summary written by the previous agent",
        "",
        body or "_(none given: rely on the facts below)_",
        "",
        "## Original request",
        "",
        "> " + _clip(first, 800).replace("\n", "\n> "),
        "",
        "## Latest requests",
        "",
    ]
    out += [
        f"{i}. " + _clip(p, 400).replace("\n", " ") for i, p in enumerate(recent, 1)
    ] or ["(none)"]
    out += [
        "",
        "## Open work items (`workgraph agents work show <id>` for done/next/gaps)",
        "",
    ]
    out += _work_lines(items) or ["(none)"]
    out += ["", "## Files changed in the previous chat (most recent first)", ""]
    out += [f"- `{f}`" for f in files] or ["(none)"]
    out += ["", "## Git state at handoff", "", "```", git or "(not a git repo)"]
    out += [stat] if stat else []
    out += ["```", ""]
    return project, "\n".join(out), unverified


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _private_write(path: Path, text: str) -> None:
    """Write ``text`` readable by the owner only (0600), like the capsule:
    session state and the consumed list name sessions and capsule files, and
    the doctor's secrets check flags them at 0644."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)  # an older file keeps its mode through O_CREAT


def write(
    s: Stats,
    a: Assessment,
    summary: str,
    reason: str,
    base: Path | None = None,
    now: dt.datetime | None = None,
) -> Capsule:
    root = base or config.home()
    project, text, unverified = render(s, a, summary, reason, root, now)
    data = config.data_dir(root)
    _private_dir(data)
    folder = data / project
    _private_dir(folder)
    stamp = (now or clock.local()).strftime("%Y%m%d-%H%M%S")
    path = folder / f"{stamp}-{(s.session or 'manual')[:8]}.md"
    _private_write(path, text)
    latest = folder / "latest.md"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(path.name)
    if s.session:
        state = load_state(s.session, root)
        state["capsule"] = str(path)
        save_state(s.session, state, root)
    return Capsule(path, project, unverified)


def latest(
    project: str,
    cfg: dict[str, Any],
    base: Path | None = None,
    *,
    any_age: bool = False,
) -> Path | None:
    link = config.data_dir(base) / project / "latest.md"
    if not link.exists():
        return None
    target = link.resolve()
    age_h = (time.time() - target.stat().st_mtime) / 3600
    return target if any_age or age_h <= float(cfg["capsule_max_age_hours"]) else None


def consumed(project: str, base: Path | None = None) -> set[str]:
    path = config.data_dir(base) / project / ".consumed"
    try:
        return set(path.read_text(encoding="utf-8").split())
    except OSError:
        return set()


def mark_consumed(project: str, capsule: Path, base: Path | None = None) -> None:
    folder = config.data_dir(base) / project
    if not folder.is_dir():
        return
    done = consumed(project, base) | {capsule.name}
    _private_write(folder / ".consumed", "\n".join(sorted(done)) + "\n")


# ---- per-session state ------------------------------------------------------------
def _state_path(session: str, base: Path | None) -> Path:
    safe = "".join(c for c in session if c.isalnum() or c in "-_.")[:80] or "unknown"
    return config.data_dir(base) / ".state" / f"{safe}.json"


def load_state(session: str, base: Path | None = None) -> dict[str, Any]:
    try:
        raw = json.loads(_state_path(session, base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save_state(session: str, state: dict[str, Any], base: Path | None = None) -> None:
    path = _state_path(session, base)
    _private_dir(path.parent.parent)
    _private_dir(path.parent)
    _private_write(path, json.dumps(state))
