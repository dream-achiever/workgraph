# SPDX-License-Identifier: Apache-2.0
"""Shared work log: any agent picks up where another stopped (product plan C2).

One item per task, kept as ``~/.agents/worklog/<project>/<id>.json``. After
every change the folder also gets a readable ``OPEN.md``, so a client without
a shell can still see what is open. ``<project>`` is the name of the git
repository that holds the current folder (or the folder name outside git).

This is the built-in form of the older ``~/.agents/bin/handoff`` script. It
keeps the same files and field names, so items that script wrote keep
working, and the script can still read items written here.

- ``workgraph agents work start "title" [--ticket K]`` creates an item owned
  by the calling agent.
- ``claim ID [--force]`` takes an item. Another agent's claim holds for two
  hours; ``--force`` takes it over anyway and records who was replaced.
  ``claim`` warns when another agent's claimed item lists the same files.
- ``log ID --done/--next/--gap/--file/--note`` records progress.
- ``next-done ID N`` ticks off open next step number N.
- ``status ID open|in-progress|blocked|done [--reason]``. An item cannot be
  ``done`` while it still has open next steps.
- ``resume``, ``list [--all] [--everywhere]`` and ``show ID`` read the log.

All text is checked: control characters and secret-looking values are
refused, so the log never stores a password.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import shutil
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import looks_secret as looks_secret
from workgraph.agents.worklog_store import _CONTROL_RE as _CONTROL_RE
from workgraph.agents.worklog_store import _ID_RE as _ID_RE
from workgraph.agents.worklog_store import _PROJECT_RE as _PROJECT_RE
from workgraph.agents.worklog_store import CLAIM_HOURS as CLAIM_HOURS
from workgraph.agents.worklog_store import HUB_ALIASES as HUB_ALIASES
from workgraph.agents.worklog_store import HUB_PROJECT as HUB_PROJECT
from workgraph.agents.worklog_store import MAX_TITLE as MAX_TITLE
from workgraph.agents.worklog_store import _alias as _alias
from workgraph.agents.worklog_store import _check_id as _check_id
from workgraph.agents.worklog_store import _clean as _clean
from workgraph.agents.worklog_store import _clear_claim as _clear_claim
from workgraph.agents.worklog_store import _find as _find
from workgraph.agents.worklog_store import _git as _git
from workgraph.agents.worklog_store import _inside as _inside
from workgraph.agents.worklog_store import _load as _load
from workgraph.agents.worklog_store import _locked as _locked
from workgraph.agents.worklog_store import _now as _now
from workgraph.agents.worklog_store import _overlaps as _overlaps
from workgraph.agents.worklog_store import _parse as _parse
from workgraph.agents.worklog_store import _pending as _pending
from workgraph.agents.worklog_store import _save as _save
from workgraph.agents.worklog_store import _set_claim as _set_claim
from workgraph.agents.worklog_store import _stamp as _stamp
from workgraph.agents.worklog_store import _text as _text
from workgraph.agents.worklog_store import _write as _write
from workgraph.agents.worklog_store import agent_name as agent_name
from workgraph.agents.worklog_store import claim_expiry as claim_expiry
from workgraph.agents.worklog_store import claim_live as claim_live
from workgraph.agents.worklog_store import render_open as render_open
from workgraph.agents.worklog_store import safe_project as safe_project
from workgraph.agents.worklog_store import to_markdown as to_markdown
from workgraph.agents.worklog_store import trim_title as trim_title
from workgraph.agents.worklog_store import worklog_root as worklog_root
from workgraph.wiring import moved_names as _moved_names

STATUSES = ("open", "in-progress", "blocked", "done")
MAX_TEXT = 500
SESSION_LINES = 8


# ---------------------------------------------------------------- basics


def resolve_project(
    cwd: Path | None = None,
    explicit: str | None = None,
    *,
    hub_dir: Path | None = None,
) -> tuple[str, str]:
    """``(project, warning)``: the project for ``cwd`` and why it may surprise.

    Order: ``explicit`` (hub aliases fold into ``hub``); the hub folder is
    ``hub``; the git repository name; else the folder name, with a warning,
    because a work item filed under a random folder is easy to lose.
    """
    if explicit:
        return safe_project(_alias(explicit)), ""
    folder = cwd or Path.cwd()
    hub = hub_dir if hub_dir is not None else HubPaths.default().agents_dir
    if _inside(folder, hub):
        return HUB_PROJECT, ""
    top = _git(folder, "rev-parse", "--show-toplevel")
    if top:
        return safe_project(_alias(Path(top).name)), ""
    name = safe_project(_alias(folder.name))
    return name, (
        f"{folder} is not inside a git repository; using project {name!r}. "
        "Pass --project NAME to file it elsewhere."
    )


def project_name(
    cwd: Path | None = None,
    explicit: str | None = None,
    *,
    hub_dir: Path | None = None,
) -> str:
    """The project for ``cwd``: see ``resolve_project``."""
    return resolve_project(cwd, explicit, hub_dir=hub_dir)[0]


def migrate_hub_aliases(paths: HubPaths) -> list[str]:
    """Move items filed under a hub alias into ``hub`` once, with a backup.

    Returns the moved item ids. The old folders are copied to
    ``~/.mcp/backups/<stamp>-worklog-hub/`` before anything moves.
    """
    root = worklog_root(paths)
    if not root.is_dir():
        return []
    old = [
        d
        for d in sorted(root.iterdir())
        if d.is_dir() and d.name.lower() in HUB_ALIASES
    ]
    if not old:
        return []
    stamp = clock.local().strftime("%Y%m%d-%H%M%S")
    backup = paths.backups_dir / f"{stamp}-worklog-hub"
    moved: list[str] = []
    with _locked(paths):
        target = root / HUB_PROJECT
        target.mkdir(parents=True, exist_ok=True)
        for folder in old:
            shutil.copytree(folder, backup / folder.name, dirs_exist_ok=True)
            for file in sorted(folder.glob("*.json")):
                try:
                    item = _load(file)
                except (OSError, ValueError):
                    continue
                dest = target / file.name
                if dest.exists():
                    continue  # same id twice: leave it where it is, in the backup
                item["project"] = HUB_PROJECT
                _write(dest, json.dumps(item, indent=2) + "\n")
                file.unlink()
                moved.append(str(item.get("id") or file.stem))
            if not any(folder.glob("*.json")):
                (folder / "OPEN.md").unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    folder.rmdir()
            else:
                render_open(folder)
        render_open(target)
    return moved


# ---------------------------------------------------------------- storage


def get_item(paths: HubPaths, iid: str) -> dict[str, Any]:
    """One item by id, from any project."""
    return _load(_find(paths, iid))


def _all_items(
    paths: HubPaths, project: str | None, *, include_done: bool
) -> list[dict[str, Any]]:
    root = worklog_root(paths)
    if not root.is_dir():
        return []
    dirs = (
        [root / safe_project(project)]
        if project
        else sorted(d for d in root.iterdir() if d.is_dir())
    )
    out = []
    for folder in dirs:
        for file in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                item = _load(file)
            except (OSError, ValueError):
                continue
            if include_done or item.get("status") != "done":
                out.append(item)
    return sorted(out, key=lambda i: str(i.get("created") or i.get("updated") or ""))


def open_items(
    paths: HubPaths, project: str | None = None, everywhere: bool = False
) -> list[dict[str, Any]]:
    """Items not yet done, oldest first, for one project or every project."""
    if not everywhere and not project:
        raise ValueError("name a project or pass everywhere=True")
    return _all_items(paths, None if everywhere else project, include_done=False)


def open_item_summaries(
    paths: HubPaths,
    project: str | None = None,
    everywhere: bool = False,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Read-only view of open items for tools without a shell (MCP).

    One dict per item, oldest first: id, project, status, owner, whether the
    claim is live, title, ticket, branch, open next steps, gaps, files and
    the last update. Never writes or renders ``OPEN.md``.
    """
    out: list[dict[str, Any]] = []
    for item in open_items(paths, project, everywhere):
        out.append(
            {
                "id": item.get("id"),
                "project": item.get("project"),
                "status": item.get("status"),
                "owner": item.get("owner") or None,
                "claim_live": claim_live(item, now),
                "title": item.get("title"),
                "ticket": item.get("ticket") or None,
                "branch": item.get("branch") or None,
                "blocked_reason": item.get("blocked_reason") or None,
                "next": [_text(n) for n in _pending(item)],
                "gaps": [_text(g) for g in item.get("gaps", [])],
                "files": [str(f) for f in item.get("files", [])],
                "updated": item.get("updated") or item.get("created"),
            }
        )
    return out


def stale_items(
    paths: HubPaths, days: int, now: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """Open items in any project with no change for ``days`` days or more."""
    cutoff = _now(now) - dt.timedelta(days=days)
    out = []
    for item in _all_items(paths, None, include_done=False):
        changed = _parse(str(item.get("updated") or item.get("created") or ""))
        if changed is None or changed <= cutoff:
            out.append(item)
    return out


# ---------------------------------------------------------------- claims


def file_conflicts(
    paths: HubPaths,
    item: Mapping[str, Any],
    me: str,
    now: dt.datetime | None = None,
) -> list[str]:
    """Warnings for files that another agent's live claim also lists."""
    mine = [str(f) for f in item.get("files", [])]
    if not mine:
        return []
    project = str(item.get("project") or "")
    warnings = []
    for other in _all_items(paths, project or None, include_done=False):
        if other.get("id") == item.get("id") or other.get("owner") == me:
            continue
        if not claim_live(other, now):
            continue
        shared = sorted(
            {f for f in mine for g in other.get("files", []) if _overlaps(f, str(g))}
        )
        if shared:
            warnings.append(
                f"{other.get('owner')} is working on {other.get('id')} "
                f"({other.get('title')}) and lists the same files: {', '.join(shared)}"
            )
    return warnings


# ---------------------------------------------------------------- changes


def start_item(
    paths: HubPaths,
    title: str,
    project: str,
    *,
    ticket: str = "",
    agent: str | None = None,
    branch: str = "",
    repo_path: str = "",
    next_steps: Iterable[str] = (),
    files: Iterable[str] = (),
    gaps: Iterable[str] = (),
    title_trim: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Create a new item owned by the caller and return it.

    ``next_steps``, ``files`` and ``gaps`` are recorded in the same write, so
    an agent needs one call, not a start and a log. With ``title_trim`` a long
    title is cut at a word boundary and its full text becomes the first next
    step; without it the error names the limit and the length.
    """
    full = ""
    if title_trim:
        title, full = trim_title(title)
    else:
        length = len(" ".join(str(title).split()))
        if length > MAX_TITLE:
            raise ValueError(
                f"title is {length} characters; the limit is {MAX_TITLE}. Put the "
                "detail in --next, or pass --title-trim to cut it at a word and "
                "keep the full text as the first next step"
            )
    title = _clean("title", title, MAX_TITLE)
    steps = ([full[:MAX_TEXT]] if full else []) + list(next_steps)
    next_t = [_clean("next", t, MAX_TEXT) for t in steps]
    file_t = [_clean("file", t, MAX_TEXT) for t in files]
    gap_t = [_clean("gap", t, MAX_TEXT) for t in gaps]
    ticket = _clean("ticket", ticket, 60, required=False)
    branch = _clean("branch", branch, MAX_TITLE, required=False)
    me = agent or agent_name()
    moment = _now(now)
    with _locked(paths):
        folder = worklog_root(paths) / safe_project(_alias(project))
        folder.mkdir(parents=True, exist_ok=True)
        iid = uuid.uuid4().hex[:8]
        while (folder / f"{iid}.json").exists():
            iid = uuid.uuid4().hex[:8]
        item: dict[str, Any] = {
            "id": iid,
            "project": folder.name,
            "title": title,
            "ticket": ticket,
            "status": "in-progress",
            "blocked_reason": "",
            "owner": me,
            "claimed_at": "",
            "claim_expires": "",
            "branch": branch,
            "repo_path": repo_path,
            "created": _stamp(moment),
            "created_by": me,
            "done": [],
            "next": [
                {"text": t, "by": me, "at": _stamp(moment), "done": False}
                for t in next_t
            ],
            "gaps": [{"text": t, "by": me, "at": _stamp(moment)} for t in gap_t],
            "files": list(dict.fromkeys(file_t)),
            "notes": [],
            "history": [{"at": _stamp(moment), "by": me, "event": "start"}],
        }
        _set_claim(item, me, moment)
        _save(folder / f"{iid}.json", item, moment)
    return item


def claim_item(
    paths: HubPaths,
    iid: str,
    *,
    force: bool = False,
    agent: str | None = None,
    now: dt.datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Take an item; return it and any file-overlap warnings.

    Refused while another agent's claim is under two hours old, unless
    ``force``. A forced takeover is written into the item's notes.
    """
    me = agent or agent_name()
    moment = _now(now)
    with _locked(paths):
        path = _find(paths, iid)
        item = _load(path)
        if item.get("status") == "done":
            raise ValueError(f"{iid} is done; start a new item instead")
        prev = str(item.get("owner") or "")
        held = claim_live(item, moment) and prev not in ("", me)
        if held and not force:
            expiry = claim_expiry(item)
            until = expiry.strftime("%H:%M") if expiry else "?"
            raise ValueError(
                f"{iid} is claimed by {prev} until {until}. Pick other work, "
                "or use --force if that agent is gone."
            )
        if held:
            item["notes"].append(
                {
                    "text": f"{me} took over from {prev} (claim --force)",
                    "by": me,
                    "at": _stamp(moment),
                }
            )
        _set_claim(item, me, moment)
        if item.get("status") in ("open", "blocked"):
            item["status"] = "in-progress"
            item["blocked_reason"] = ""
        event: dict[str, Any] = {"at": _stamp(moment), "by": me, "event": "claim"}
        event["from"] = prev
        if held:
            event["forced"] = True
        item["history"].append(event)
        _save(path, item, moment)
    return item, file_conflicts(paths, item, me, moment)


def log_item(
    paths: HubPaths,
    iid: str,
    *,
    done: Iterable[str] = (),
    next_steps: Iterable[str] = (),
    gaps: Iterable[str] = (),
    files: Iterable[str] = (),
    notes: Iterable[str] = (),
    agent: str | None = None,
    now: dt.datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Record progress; return the item and any file-overlap warnings."""
    me = agent or agent_name()
    moment = _now(now)
    at = _stamp(moment)
    done_t = [_clean("done", t, MAX_TEXT) for t in done]
    next_t = [_clean("next", t, MAX_TEXT) for t in next_steps]
    gap_t = [_clean("gap", t, MAX_TEXT) for t in gaps]
    file_t = [_clean("file", t, MAX_TEXT) for t in files]
    note_t = [_clean("note", t, MAX_TEXT) for t in notes]
    with _locked(paths):
        path = _find(paths, iid)
        item = _load(path)
        item["done"] += [{"text": t, "by": me, "at": at} for t in done_t]
        item["next"] += [{"text": t, "by": me, "at": at, "done": False} for t in next_t]
        item["gaps"] += [{"text": t, "by": me, "at": at} for t in gap_t]
        item["notes"] += [{"text": t, "by": me, "at": at} for t in note_t]
        for file in file_t:
            if file not in item["files"]:
                item["files"].append(file)
        if item.get("owner") == me and item.get("status") != "done":
            _set_claim(item, me, moment)
        item["history"].append({"at": at, "by": me, "event": "log"})
        _save(path, item, moment)
    warnings = file_conflicts(paths, item, me, moment) if file_t else []
    return item, warnings


def next_done(
    paths: HubPaths,
    iid: str,
    number: int,
    *,
    agent: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Tick off open next step ``number`` (1-based, as ``show`` numbers them)."""
    me = agent or agent_name()
    moment = _now(now)
    with _locked(paths):
        path = _find(paths, iid)
        item = _load(path)
        pending = _pending(item)
        if not 1 <= number <= len(pending):
            raise ValueError(
                f"next step {number} does not exist (there are {len(pending)})"
            )
        step = pending[number - 1]
        step["done"] = True
        item["done"].append(
            {"text": step.get("text", ""), "by": me, "at": _stamp(moment)}
        )
        _save(path, item, moment)
    return step


def set_status(
    paths: HubPaths,
    iid: str,
    status: str,
    *,
    reason: str = "",
    agent: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Change the status. ``done`` is refused while next steps are open."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    reason = _clean("reason", reason, MAX_TEXT, required=False)
    me = agent or agent_name()
    moment = _now(now)
    with _locked(paths):
        path = _find(paths, iid)
        item = _load(path)
        if status == "done" and _pending(item):
            raise ValueError(
                f"{iid} still has {len(_pending(item))} open next step(s). Tick "
                "them off with next-done, or move them to a new item."
            )
        if status == "done":
            from workgraph.agents import components

            gaps = components.harvest_gaps(paths, item)
            if gaps:
                raise ValueError(
                    f"{iid} touched files owned by component skills; record what "
                    "you learned first (`workgraph agents work harvest "
                    f"{iid}` shows the plan). Missing: " + "; ".join(gaps)
                )
        item["status"] = status
        item["blocked_reason"] = reason if status == "blocked" else ""
        if status in ("done", "open", "blocked"):
            _clear_claim(item)
        item["history"].append(
            {
                "at": _stamp(moment),
                "by": me,
                "event": f"status:{status}",
                "reason": reason,
            }
        )
        _save(path, item, moment)
    return item


def harvest_item(
    paths: HubPaths,
    iid: str,
    *,
    extend: Iterable[str] = (),
    create: Iterable[str] = (),
    skip: Iterable[tuple[str, str]] = (),
    skip_unmapped: str = "",
    skip_all: str = "",
    agent: str | None = None,
    now: dt.datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Record harvest decisions (component skill extended, created or skipped).

    Returns the item and the gaps still open. ``extend``/``create`` must name a
    hub skill whose SKILL.md changed after the item started; a skip needs a
    reason. ``skip_all`` (reason) covers every component at once.
    """
    from workgraph.agents import components

    me = agent or agent_name()
    moment = _now(now)
    at = _stamp(moment)
    wanted: list[tuple[str, str, str]] = (
        [(n, "extend", "") for n in extend]
        + [(n, "create", "") for n in create]
        + [(n, "skip", r) for n, r in skip]
        + ([("unmapped", "skip", skip_unmapped)] if skip_unmapped else [])
        + ([("*", "skip", skip_all)] if skip_all else [])
    )
    with _locked(paths):
        path = _find(paths, iid)
        item = _load(path)
        since = _parse(str(item.get("created") or ""))
        errors = [
            err
            for name, decision, reason in wanted
            if (err := components.check_decision(paths, name, decision, reason, since))
        ]
        if errors:
            raise ValueError("; ".join(errors))
        if wanted:
            item.setdefault("harvest", [])
            for name, decision, reason in wanted:
                item["harvest"].append(
                    {
                        "component": name,
                        "decision": decision,
                        "reason": _clean("reason", reason, MAX_TEXT, required=False),
                        "by": me,
                        "at": at,
                    }
                )
            item["history"].append({"at": at, "by": me, "event": "harvest"})
            _save(path, item, moment)
    return item, components.harvest_gaps(paths, item)


# ---------------------------------------------------------------- reading


def session_block(paths: HubPaths, project: str, now: dt.datetime | None = None) -> str:
    """A short block for a session-start hook: open items, oldest first.

    One line per item (id, status, title, first open next step), at most
    ``SESSION_LINES`` lines. Empty when nothing is open.
    """
    items = open_items(paths, project)
    if not items:
        return ""
    lines = []
    shown = items if len(items) <= SESSION_LINES else items[: SESSION_LINES - 1]
    for item in shown:
        pending = _pending(item)
        step = f" -> next: {pending[0].get('text', '')}" if pending else ""
        mark = "*" if claim_live(item, now) else ""
        title = str(item.get("title", ""))[:80]
        lines.append(f"{item.get('id')} [{item.get('status')}{mark}] {title}{step}")
    if len(shown) < len(items):
        lines.append(
            f"... and {len(items) - len(shown)} more: workgraph agents work list"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI


# The commands moved to workgraph.agents.worklog_cli (ADR-0105); their old names stay
# reachable here, loaded on first use, so this module does not import it.
__getattr__, __dir__ = _moved_names(
    __name__,
    {
        "_dispatch": "workgraph.agents.worklog_cli",
        "_emit": "workgraph.agents.worklog_cli",
        "_harvest_cmd": "workgraph.agents.worklog_cli",
        "_summary": "workgraph.agents.worklog_cli",
        "_warn": "workgraph.agents.worklog_cli",
        "add_work_parser": "workgraph.agents.worklog_cli",
        "cmd_work": "workgraph.agents.worklog_cli",
    },
)
