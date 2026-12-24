# SPDX-License-Identifier: Apache-2.0
"""Session block and hub review: queues people see (B2, C5).

Lessons, human steps and unfinished work items used to pile up unseen: a field
review found 13 lessons waiting, 5 stale human steps and blocked handovers that
nobody had looked at. This module surfaces them in two places:

- :func:`session_block` -- a few lines printed at the start of every agent
  session (``workgraph agents session``; a ``SessionStart`` hook where the
  client has one, and a line in the managed instructions for the rest).
- :func:`build_review` -- ``workgraph agents review`` writes
  ``~/.agents/pending/hub-review.md``: every item that needs attention, each
  with the exact command that resolves it. ``agents sync`` refreshes it at most
  every :data:`REVIEW_EVERY_SECONDS`, so the autosync LaunchAgent keeps it
  current without its own schedule.

Agent-written text (lesson bodies, todo titles, work item titles) is shown in
these outputs but never copied into instruction files: that would make it an
injection channel into every agent (ADR-0044).
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.review_rank import WORK_STALE_DAYS as WORK_STALE_DAYS
from workgraph.agents.review_rank import _age_days as _age_days
from workgraph.state import write_text_atomic

REVIEW_EVERY_SECONDS = 6 * 3600
TODO_STALE_DAYS = 7
LESSONS_WAITING_LIMIT = 10
INFERRED_STALE_DAYS = 7
# Session-start hook output: "brief" (default, counts + one command each) or
# "full" (every component skill and work item, the pre-2026-12-18 output).
SESSION_BLOCK_ENV = "WORKGRAPH_SESSION_BLOCK"
E2E_ARCHIVE_DAYS = 30
_INFERRED_RE = re.compile(r"^\s*(?:[-*]\s*)?\**inferred\**\s*:", re.I | re.M)


def review_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "hub-review.md"


@dataclass
class Section:
    title: str
    lines: list[str] = field(default_factory=list)


# ---- sources (each returns lines; a broken source becomes one line, never a crash)
def todo_lines(paths: HubPaths, now: float) -> list[str]:
    from workgraph.agents.todo import list_items

    out = []
    for iid, item in list_items(paths):
        age = _age_days(str(item.get("created", "")), now)
        old = f" ({age:.0f} days old)" if age is not None and age >= 1 else ""
        out.append(f"`{iid}` {item.get('title', '')}{old} -> run it, then "
                   f"`workgraph agents todo done {iid}`")  # fmt: skip
    return out


def lesson_lines(paths: HubPaths) -> list[str]:
    from workgraph.agents.lessons import list_lessons

    return [
        f"`{lid}` [{item.get('component', '')}] seen {item.get('count', 1)}x: "
        f"{item.get('mistake', '')} -> `workgraph agents lessons review`"
        for lid, item in list_lessons(paths, "pending")
    ]


def work_lines(paths: HubPaths, now: float) -> list[str]:
    from workgraph.agents import worklog

    out = []
    for item in worklog.open_items(paths, everywhere=True):
        status = item.get("status", "open")
        updated = _age_days(str(item.get("updated", "")), now)
        if status != "blocked" and (updated is None or updated < WORK_STALE_DAYS):
            continue
        why = item.get("blocked_reason") or f"no update for {updated:.0f} days"
        out.append(
            f"`{item.get('id', '')}` [{item.get('project', '')}] {status}: "
            f"{item.get('title', '')} ({why}) -> `workgraph agents work claim "
            f"{item.get('id', '')}`"
        )
    return out


def inferred_lines(paths: HubPaths, now: float) -> list[str]:
    """Memory facts marked ``inferred:`` and not confirmed for a week (B6.3)."""
    root = paths.agents_dir / "memory"
    out: list[str] = []
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not _INFERRED_RE.search(text):
            continue
        age = (now - path.stat().st_mtime) / 86400
        if age >= INFERRED_STALE_DAYS:
            out.append(
                f"{paths.display(path)} has an inferred fact {age:.0f} days old -> "
                "confirm it (`verified:` with evidence) or delete it"
            )
    return out


def e2e_lines(paths: HubPaths, now: float) -> list[str]:
    root = paths.agents_dir / "skills"
    out: list[str] = []
    if not root.is_dir():
        return out
    for skill in sorted(root.glob("e2e-*/SKILL.md")):
        age = (now - skill.stat().st_mtime) / 86400
        if age >= E2E_ARCHIVE_DAYS:
            out.append(
                f"{skill.parent.name}: unchanged for {age:.0f} days -> if the work "
                f"is merged, `mv {paths.display(skill.parent)} "
                f"{paths.display(paths.agents_dir / 'skills-archive')}/`"
            )
    return out


def doctor_lines(paths: HubPaths, findings: list[Any] | None = None) -> list[str]:
    from workgraph.agents.doctor import run_doctor

    return [
        f"{f.level} [{f.area}] {f.message}" + (f" -> `{f.fix}`" if f.fix else "")
        for f in (run_doctor(paths) if findings is None else findings)
        if f.level in ("error", "warn")
    ]


def mode_lines(paths: HubPaths) -> list[str]:
    from workgraph.agents.mode_watch import review_lines

    return review_lines(paths)


def backup_lines(paths: HubPaths) -> list[str]:
    try:
        from workgraph.agents.backup import backup_health
    except ImportError:
        return []
    return list(backup_health(paths))


def gate_lines(paths: HubPaths) -> list[str]:
    try:
        from workgraph.agents.mcp_gate_cli import noisy_clients
    except ImportError:
        return []
    return list(noisy_clients(paths))


def restart_lines(paths: HubPaths) -> list[str]:
    from workgraph.agents.restart import pending_restarts

    return [
        f"{client}: MCP config changed {when}; it was running before that -> "
        f"restart {client}"
        for client, when in pending_restarts(paths)
    ]


def drift_lines(paths: HubPaths) -> list[str]:
    from workgraph.drift import review_lines

    return review_lines(paths.agents_dir)


def job_lines(paths: HubPaths) -> list[str]:
    from workgraph.agents.schedule.runner import problem_lines

    return problem_lines(paths)


def _safe(source: Callable[[], list[str]], label: str) -> list[str]:
    try:
        return source()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        return [f"could not read {label}: {exc}"]


TOP_TITLE = "Top 5 by impact and age"


def _doctor_findings(paths: HubPaths) -> list[Any]:
    from workgraph.agents.doctor import run_doctor

    try:
        return run_doctor(paths)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return []


def build_review(paths: HubPaths, *, now: float | None = None) -> list[Section]:
    """Every section; the first is the ranked top 5 (D6), each with a command."""
    from workgraph.agents.review_rank import TOP_N, rank, top_lines

    now = time.time() if now is None else now
    findings = _doctor_findings(paths)
    sources: list[tuple[str, Callable[[], list[str]]]] = [
        (
            TOP_TITLE,
            lambda: top_lines(rank(paths, now=now, doctor_findings=findings), TOP_N),
        ),
        ("Steps waiting for the developer", lambda: todo_lines(paths, now)),
        ("Lessons waiting for review", lambda: lesson_lines(paths)),
        ("Blocked or stale work items", lambda: work_lines(paths, now)),
        ("Scheduled jobs that failed or found gaps", lambda: job_lines(paths)),
        ("Secret files too open", lambda: mode_lines(paths)),
        ("Clients to restart", lambda: restart_lines(paths)),
        ("Doctor findings", lambda: doctor_lines(paths, findings)),
        ("Backup", lambda: backup_lines(paths)),
        ("Busy clients at the MCP gate", lambda: gate_lines(paths)),
        ("Inferred facts to confirm", lambda: inferred_lines(paths, now)),
        ("Test skills to archive", lambda: e2e_lines(paths, now)),
        (
            "Pinned-ref drift (candidates, never claimed deployed)",
            lambda: drift_lines(paths),
        ),
    ]
    return [Section(title, _safe(fn, title.lower())) for title, fn in sources]


def render_review(sections: list[Section], *, now: float | None = None) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    total = sum(len(s.lines) for s in sections if s.title != TOP_TITLE)
    out = [
        "# Hub review",
        "",
        f"Generated {stamp} by `workgraph agents review`. {total} item(s).",
        "Agents may fix items they are allowed to fix; rules, guard, registry and",
        "credentials stay with the developer.",
        "",
    ]
    for section in sections:
        out.append(f"## {section.title} ({len(section.lines)})")
        out.append("")
        out.extend(f"- {line}" for line in section.lines or ["nothing"])
        out.append("")
    return "\n".join(out)


def write_review(paths: HubPaths, *, now: float | None = None) -> list[Section]:
    sections = build_review(paths, now=now)
    path = review_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, render_review(sections, now=now))
    return sections


def review_due(paths: HubPaths, *, now: float | None = None) -> bool:
    path = review_path(paths)
    now = time.time() if now is None else now
    return not path.is_file() or now - path.stat().st_mtime > REVIEW_EVERY_SECONDS


# ---- session block ------------------------------------------------------------
def session_block(
    paths: HubPaths,
    project: str | None = None,
    *,
    now: float | None = None,
    brief: bool = False,
) -> str:
    """Short text for the start of a session; empty when nothing waits.

    ``brief`` (used by the session-start hook) keeps the count lines, lists only
    the component skills that own files changed in this repo and turns the
    other component skills and the unfinished work items into one count line
    each with the command that shows them in full.
    """
    from workgraph.agents import worklog
    from workgraph.agents.lessons import list_lessons
    from workgraph.agents.todo import list_items

    now = time.time() if now is None else now
    lines: list[str] = []
    counts: list[str] = []
    try:
        todo = list_items(paths)
        if todo:
            counts.append(f"{len(todo)} step(s) wait for the developer "
                          "(`workgraph agents todo list`)")  # fmt: skip
    except (OSError, ValueError):
        pass
    try:
        waiting = list_lessons(paths, "pending")
        if waiting:
            counts.append(f"{len(waiting)} lesson(s) wait for review "
                          "(`workgraph agents lessons review`)")  # fmt: skip
    except (OSError, ValueError):
        pass
    try:
        from workgraph.agents.hub import learn_config as learn_cfg

        waiting_count = feature_hooks.load("learn.report").waiting_count

        learn = learn_cfg.load(paths)
        waiting_learn = waiting_count(paths, learn) if learn.sources else 0
        if waiting_learn:
            counts.append(
                f"{waiting_learn} tooling commit(s) wait for a product decision "
                "(`workgraph agents learn scan`, skill `workgraph-learn`)"
            )
    except (OSError, ValueError):
        pass
    try:
        from workgraph.agents.schedule.runner import failed_count

        failed_jobs = failed_count(paths)
        if failed_jobs:
            counts.append(f"{failed_jobs} scheduled job(s) failed "
                          "(`workgraph agents schedule status`)")  # fmt: skip
    except (OSError, ValueError):
        pass
    try:
        from workgraph.agents.health.liveness import session_lines as live_lines

        counts += live_lines(paths)
    except (OSError, ValueError):
        pass
    if counts:
        lines.append("workgraph hub: " + "; ".join(counts) + ".")
    try:
        session_line = feature_hooks.load("evolve.report").session_line

        evolve = session_line(paths)
        if evolve:
            lines.append(evolve)
    except (OSError, ValueError):
        pass
    try:
        from workgraph.agents import feedback

        line = feedback.session_line(paths)
        if line:
            lines.append(line)
    except (OSError, ValueError):
        pass
    try:
        from workgraph.agents import components

        comps = components.load(paths)
        limit = 10**6 if brief else 6  # brief counts the rest, so it needs them all
        here = (
            components.context_lines(paths, Path.cwd(), comps, limit) if comps else []
        )
        if here and brief:
            lines.extend(_brief_component_lines(here))
        elif here:
            lines.append(
                "Component skills for this repo (load before you change their files; "
                "harvest after: `workgraph agents work harvest <id>`):"
            )
            lines.extend(here)
    except (OSError, ValueError):
        pass
    try:
        name = worklog.project_name(explicit=project)
        if brief:
            open_count = len(worklog.open_items(paths, name))
            work = ""
            if open_count:
                lines.append(
                    f"Unfinished work in this project: {open_count} item(s) "
                    "(`workgraph agents work resume` shows them)."
                )
        else:
            work = worklog.session_block(paths, name)
    except (OSError, ValueError):
        work = ""
    if work:
        lines.append(
            "Unfinished work in this project (continue with "
            "`workgraph agents work claim <id>`):"
        )
        lines.append(work)
    path = review_path(paths)
    if path.is_file():
        match = re.search(r"\. (\d+) item\(s\)\.", path.read_text(encoding="utf-8"))
        if match and int(match.group(1)):
            lines.append(
                f"Hub review: {match.group(1)} item(s) in {paths.display(path)}."
            )
    return "\n".join(lines)


def _brief_component_lines(here: list[str]) -> list[str]:
    """Brief form of ``components.context_lines``: owners of changed files and
    the unmapped-files note stay; the rest becomes one count. ``here`` must be
    uncut (no "... and N more" line), so no owner of a changed file is hidden."""
    owners = [x for x in here if "(owns files you changed" in x]
    notes = [x for x in here if "no component skill yet" in x]
    rest = len(here) - len(owners) - len(notes)
    out = []
    if owners:
        out.append(
            "Component skills that own files you changed (load before editing them):"
        )
        out.extend(owners)
    out.extend(x.removeprefix("- ") for x in notes)
    if rest > 0:
        out.append(
            f"{rest} other component skill(s) for this repo "
            "(`workgraph agents components context` lists them)."
        )
    return out


def session_mode(paths: HubPaths) -> str:
    """``inbox`` (default: one line, ADR-0109), ``lines`` (the per-queue lines
    of before, kept for one release) or ``full``. ``WORKGRAPH_SESSION_BLOCK``
    (``full``, or ``brief``/``lines``) wins over ``agents inbox config --session``."""
    import os

    env = os.environ.get(SESSION_BLOCK_ENV, "").strip().lower()
    if env == "full":
        return "full"
    if env in ("brief", "lines"):
        return "lines"
    from workgraph.agents.inbox import store as inbox_store

    return inbox_store.load_config(paths).session


def inbox_session_line(paths: HubPaths) -> str:
    """The inbox count and its top 3 on one line; a short pointer is added to
    the same line when component skills own files changed in this repo."""
    from workgraph.agents.inbox import build as inbox

    line = inbox.session_line(inbox.build(paths, fast=True, hook=True))
    try:
        from workgraph.agents import components

        comps = components.load(paths)
        here = (
            components.context_lines(paths, Path.cwd(), comps, 10**6) if comps else []
        )
        if any("(owns files you changed" in x for x in here):
            line += (" Component skills own files you changed: "
                     "`workgraph agents components context`.")  # fmt: skip
    except (OSError, ValueError):
        pass
    return line.strip()


def session_text(paths: HubPaths) -> str:
    """What the session-start hook prints: one inbox line unless the developer
    chose the old lines (see :func:`session_mode`)."""
    mode = session_mode(paths)
    if mode == "full":
        return session_block(paths)
    if mode == "lines":
        return session_block(paths, brief=True)
    return inbox_session_line(paths)


def session_main(argv: list[str] | None = None) -> int:
    """Hook entry (``python -m workgraph.agents.review``): print the block.

    Reads and ignores the hook's stdin payload. Always exits 0 so a broken hub
    never blocks a session.
    """
    import sys

    del argv
    try:
        if not sys.stdin.isatty():
            sys.stdin.read()
        text = session_text(HubPaths.default())
    except Exception as exc:
        _report.exception("review", "session_main", exc)
        text = f"workgraph hub: session block unavailable ({exc})"
    if text:
        print(text)
    return 0


# ---- CLI ----------------------------------------------------------------------
def add_review_parsers(asub: Any) -> None:
    asub.add_parser(
        "session",
        help="What waits at the start of a session (todo, lessons, work items)",
    ).add_argument("--project", default=None, help=argparse.SUPPRESS)
    review = asub.add_parser(
        "review", help="Write ~/.agents/pending/hub-review.md: everything to act on"
    )
    review.add_argument("--quiet", action="store_true", help="Only write the file")
    review.add_argument("--json", action="store_true", help="Print JSON")


def cmd_session(args: argparse.Namespace, paths: HubPaths) -> int:
    text = session_block(paths, getattr(args, "project", None))
    print(text or "workgraph hub: nothing waits.")
    return 0


def cmd_review(args: argparse.Namespace, paths: HubPaths) -> int:
    sections = write_review(paths)
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "file": str(review_path(paths)),
                    "sections": [
                        {
                            "title": sec.title,
                            "count": len(sec.lines),
                            "lines": sec.lines,
                        }
                        for sec in sections
                    ],
                },
                indent=2,
            )
        )
        return 0
    if not args.quiet:
        top = next((s for s in sections if s.title == TOP_TITLE), None)
        if top and top.lines:
            print(f"{TOP_TITLE}:")
            for n, line in enumerate(top.lines, 1):
                print(f"  {n}. {line}")
            print()
        for section in sections:
            if section.title != TOP_TITLE:
                print(f"{len(section.lines):3}  {section.title}")
        print(f"written: {paths.display(review_path(paths))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(session_main())
