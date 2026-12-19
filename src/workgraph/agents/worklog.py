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

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import looks_secret

CLAIM_HOURS = 2
STATUSES = ("open", "in-progress", "blocked", "done")
MAX_TITLE = 200
MAX_TEXT = 500
SESSION_LINES = 8
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PROJECT_RE = re.compile(r"[^A-Za-z0-9_.-]")
# The hub folder is one fixed project; older names written by hand or by the
# folder name are aliases of it (product plan v3 D1.4).
HUB_PROJECT = "hub"
HUB_ALIASES = frozenset({"agents", ".agents", "agent-hub"})


# ---------------------------------------------------------------- basics


def worklog_root(paths: HubPaths) -> Path:
    """The folder that holds one sub-folder per project."""
    return paths.agents_dir / "worklog"


def _now(now: dt.datetime | None) -> dt.datetime:
    moment = now or clock.local()
    return moment.astimezone() if moment.tzinfo is None else moment


def _stamp(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse(stamp: str) -> dt.datetime | None:
    if not stamp:
        return None
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return moment.astimezone() if moment.tzinfo is None else moment


def agent_name(env: Mapping[str, str] | None = None) -> str:
    """Who is calling: $WORKGRAPH_AGENT, $HANDOFF_AGENT, else guessed from env."""
    env = os.environ if env is None else env
    for key in ("WORKGRAPH_AGENT", "HANDOFF_AGENT"):
        if env.get(key):
            return _clean("agent name", env[key], 60)
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    for prefix, name in (
        ("CURSOR_", "cursor"),
        ("CODEX_", "codex"),
        ("GEMINI_", "gemini"),
    ):
        if any(k.startswith(prefix) for k in env):
            return name
    if env.get("COPILOT_AGENT") or env.get("GITHUB_COPILOT"):
        return "copilot"
    if any("JUNIE" in k for k in env):
        return "junie"
    if any(k.startswith("KIRO") for k in env):
        return "kiro"
    return "unknown"


def _git(cwd: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def safe_project(name: str) -> str:
    """A project name that is safe to use as a folder name."""
    cleaned = _PROJECT_RE.sub("-", name.strip()).strip(".")
    if not cleaned:
        raise ValueError("project name is empty")
    return cleaned


def _alias(name: str) -> str:
    return HUB_PROJECT if name.lower() in HUB_ALIASES else name


def _inside(folder: Path, root: Path) -> bool:
    try:
        folder.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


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


def _clean(label: str, text: str, limit: int, *, required: bool = True) -> str:
    text = " ".join(str(text).split())
    if not text:
        if required:
            raise ValueError(f"{label} is empty")
        return ""
    if len(text) > limit:
        raise ValueError(f"{label} is over {limit} characters")
    if _CONTROL_RE.search(text):
        raise ValueError(f"{label} has control characters")
    if looks_secret(text):
        raise ValueError(
            f"{label} looks like it contains a secret; refer to where it is "
            "kept (an env var, the Keychain, a secret name) instead"
        )
    return text


def _check_id(iid: str) -> str:
    if not _ID_RE.match(iid):
        raise ValueError(f"{iid!r} is not a work item id")
    return iid


# ---------------------------------------------------------------- storage


@contextmanager
def _locked(paths: HubPaths) -> Generator[None]:
    """One lock for the whole log, the same file the old script locks."""
    root = worklog_root(paths)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    for key in ("done", "next", "gaps", "files", "notes", "history"):
        if not isinstance(data.get(key), list):
            data[key] = []
    data.setdefault("status", "open")
    data.setdefault("title", path.stem)
    data.setdefault("id", path.stem)
    return data


def _find(paths: HubPaths, iid: str) -> Path:
    _check_id(iid)
    root = worklog_root(paths)
    hits = sorted(root.glob(f"*/{iid}.json")) if root.is_dir() else []
    if not hits:
        raise ValueError(f"no work item {iid}")
    return hits[0]


def _save(path: Path, item: dict[str, Any], moment: dt.datetime) -> None:
    item["updated"] = _stamp(moment)
    _write(path, json.dumps(item, indent=2) + "\n")
    render_open(path.parent, moment)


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


def _text(entry: object) -> str:
    return str(entry.get("text", "")) if isinstance(entry, dict) else str(entry)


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


def claim_expiry(item: Mapping[str, Any]) -> dt.datetime | None:
    """When the current claim ends: ``claimed_at`` + 2 h, else ``claim_expires``."""
    claimed = _parse(str(item.get("claimed_at") or ""))
    if claimed is not None:
        return claimed + dt.timedelta(hours=CLAIM_HOURS)
    return _parse(str(item.get("claim_expires") or ""))


def claim_live(item: Mapping[str, Any], now: dt.datetime | None = None) -> bool:
    """True while someone holds a claim on the item that has not expired."""
    if not item.get("owner") or item.get("status") == "done":
        return False
    expiry = claim_expiry(item)
    return expiry is not None and expiry > _now(now)


def _set_claim(item: dict[str, Any], owner: str, moment: dt.datetime) -> None:
    item["owner"] = owner
    item["claimed_at"] = _stamp(moment)
    # Kept for the old handoff script, which only reads claim_expires.
    item["claim_expires"] = _stamp(moment + dt.timedelta(hours=CLAIM_HOURS))


def _clear_claim(item: dict[str, Any]) -> None:
    item["claimed_at"] = ""
    item["claim_expires"] = ""


def _overlaps(a: str, b: str) -> bool:
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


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


def trim_title(title: str, limit: int = MAX_TITLE) -> tuple[str, str]:
    """``(short title, full text or "")``: cut at a word boundary under ``limit``.

    The full text is returned so the caller can keep it as the first next step.
    """
    text = " ".join(str(title).split())
    if len(text) <= limit:
        return text, ""
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") or text[: limit - 1]
    return cut + "…", text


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


def _pending(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        n for n in item.get("next", []) if isinstance(n, dict) and not n.get("done")
    ]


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


def to_markdown(
    item: Mapping[str, Any], *, full: bool = True, now: dt.datetime | None = None
) -> str:
    """One item as markdown, in the same layout the old script used."""
    ticket = f" ticket {item['ticket']}" if item.get("ticket") else ""
    lines = [
        f"### {item.get('title')} `{item.get('id')}` [{item.get('status')}]{ticket}"
    ]
    owner = item.get("owner") or "nobody"
    if claim_live(item, now):
        expiry = claim_expiry(item)
        claim = f" (claimed until {expiry.strftime('%H:%M') if expiry else '?'})"
    else:
        claim = " (claim expired: free to take)"
    lines.append(
        f"- owner: {owner}{claim}; branch `{item.get('branch') or '-'}`; "
        f"updated {str(item.get('updated', '?'))[:16]}"
    )
    if item.get("status") == "blocked" and item.get("blocked_reason"):
        lines.append(f"- blocked: {item['blocked_reason']}")
    pending = _pending(item)
    if pending:
        lines.append("- next:")
        lines += [f"  {i}. {n.get('text', '')}" for i, n in enumerate(pending, 1)]
    if item.get("gaps"):
        lines.append("- gaps / unsure:")
        lines += [f"  - {g.get('text', '')} ({g.get('by', '?')})" for g in item["gaps"]]
    if full:
        if item.get("done"):
            lines.append("- done:")
            lines += [
                f"  - {d.get('text', '')} ({d.get('by', '?')}, {str(d.get('at', ''))[:16]})"  # noqa: E501
                for d in item["done"]
            ]
        if item.get("files"):
            lines.append("- files: " + ", ".join(f"`{f}`" for f in item["files"]))
        if item.get("notes"):
            lines.append("- notes:")
            lines += [
                f"  - {n.get('text', '')} ({n.get('by', '?')})" for n in item["notes"]
            ]
    return "\n".join(lines)


def render_open(folder: Path, now: dt.datetime | None = None) -> None:
    """Rewrite ``OPEN.md`` in one project folder from its item files."""
    items = []
    for file in sorted(folder.glob("*.json")):
        try:
            item = _load(file)
        except (OSError, ValueError):
            continue
        if item.get("status") != "done":
            items.append(item)
    items.sort(key=lambda i: str(i.get("created") or ""))
    body = [
        f"# Open work in {folder.name}",
        "",
        "Generated by `workgraph agents work`. Continue with `workgraph agents work "
        "claim <id>`; record progress with `workgraph agents work log`.",
        "",
    ]
    body += [to_markdown(i, full=False, now=now) + "\n" for i in items] or [
        "Nothing open.",
        "",
    ]
    _write(folder / "OPEN.md", "\n".join(body))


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


def add_work_parser(asub: Any) -> argparse.ArgumentParser:
    """Register ``work`` and its subcommands on the ``agents`` subparsers.

    Every subcommand takes ``--json`` (machine interface, product plan v3
    principle 13): one JSON object on stdout, and on failure a non-zero exit
    with ``{"error": ...}``.
    """
    work: argparse.ArgumentParser = asub.add_parser(
        "work", help="Shared work log: continue another agent's work"
    )
    work.add_argument("--project", help="Project name (default: current git repo)")
    wsub = work.add_subparsers(dest="work_command", required=True)

    def sub(name: str, help_text: str) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = wsub.add_parser(name, help=help_text)
        parser.add_argument("--json", action="store_true", help="Print JSON")
        # Also accepted after the subcommand; SUPPRESS keeps the value given
        # before it when this one is absent.
        parser.add_argument("--project", default=argparse.SUPPRESS, help="Project name")
        return parser

    start = sub("start", "New item owned by you; prints its id")
    start.add_argument("title")
    start.add_argument("--ticket", default="")
    for flag in ("next", "file", "gap"):
        start.add_argument(f"--{flag}", action="append", default=[], metavar="TEXT")
    start.add_argument(
        "--title-trim",
        action="store_true",
        help="Cut a long title at a word; keep the full text as the first next step",
    )
    start.add_argument("--quiet", action="store_true", help="Print the id only")
    claim = sub("claim", "Take an item (another claim holds 2 h)")
    claim.add_argument("id")
    claim.add_argument("--force", action="store_true", help="Take over a live claim")
    log = sub("log", "Record done steps, next steps, gaps, files")
    log.add_argument("id")
    for flag in ("done", "next", "gap", "file", "note"):
        log.add_argument(f"--{flag}", action="append", default=[], metavar="TEXT")
    nd = sub("next-done", "Tick off next step number N")
    nd.add_argument("id")
    nd.add_argument("n", type=int)
    status = sub("status", "Set the status")
    status.add_argument("id")
    status.add_argument("status", choices=STATUSES)
    status.add_argument("--reason", default="")
    hv = sub("harvest", "Record what you learned into component skills")
    hv.add_argument("id")
    hv.add_argument("--extend", action="append", default=[], metavar="SKILL")
    hv.add_argument("--create", action="append", default=[], metavar="SKILL")
    hv.add_argument(
        "--skip",
        action="append",
        default=[],
        nargs=2,
        metavar=("SKILL", "REASON"),
        help="Nothing reusable learned for SKILL",
    )
    hv.add_argument("--skip-unmapped", default="", metavar="REASON")
    hv.add_argument("--skip-all", default="", metavar="REASON")
    sub("resume", "Open items in this project, in full")
    lst = sub("list", "Open items, one line each")
    lst.add_argument("--all", action="store_true", help="Include done items")
    lst.add_argument("--everywhere", action="store_true", help="Every project")
    show = sub("show", "One item as markdown")
    show.add_argument("id")
    return work


def _warn(warnings: list[str]) -> None:
    for line in warnings:
        print(f"warning: {line}", file=sys.stderr)


def _emit(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_work(
    args: argparse.Namespace, paths: HubPaths, now: dt.datetime | None = None
) -> int:
    """Run one ``agents work`` subcommand; return the exit code."""
    as_json = bool(getattr(args, "json", False))
    try:
        moved = migrate_hub_aliases(paths)
        if moved and not as_json:
            print(
                f"note: moved {len(moved)} item(s) from agents/agent-hub into "
                f"project {HUB_PROJECT!r} (backup in "
                f"{paths.display(paths.backups_dir)})",
                file=sys.stderr,
            )
        return _dispatch(args, paths, now, as_json)
    except (ValueError, OSError) as exc:
        if isinstance(exc, ValueError):
            # an answer to the input (unknown id, unchanged skill), not a
            # failure of the tool (ADR-0099); OSError stays a failure
            from workgraph import featurelog

            featurelog.verdict(f"agents work {args.work_command}: {exc}")
        if as_json:
            _emit({"error": str(exc), "command": args.work_command})
        print(f"agents work {args.work_command}: {exc}", file=sys.stderr)
        return 1


def _dispatch(
    args: argparse.Namespace,
    paths: HubPaths,
    now: dt.datetime | None,
    as_json: bool = False,
) -> int:
    sub = args.work_command
    explicit = getattr(args, "project", None)
    hub_dir = paths.agents_dir
    if sub == "start":
        cwd = Path.cwd()
        project, warning = resolve_project(cwd, explicit, hub_dir=hub_dir)
        if warning:
            _warn([warning])
        item = start_item(
            paths,
            args.title,
            project,
            ticket=args.ticket or "",
            branch=_git(cwd, "rev-parse", "--abbrev-ref", "HEAD"),
            repo_path=_git(cwd, "rev-parse", "--show-toplevel") or str(cwd),
            next_steps=getattr(args, "next", []) or [],
            files=getattr(args, "file", []) or [],
            gaps=getattr(args, "gap", []) or [],
            title_trim=bool(getattr(args, "title_trim", False)),
            now=now,
        )
        if as_json:
            _emit(
                {
                    "id": item["id"],
                    "project": item["project"],
                    "status": item["status"],
                    "title": item["title"],
                    "next": len(_pending(item)),
                }
            )
        else:
            print(item["id"])
        return 0
    if sub == "claim":
        item, warnings = claim_item(paths, args.id, force=args.force, now=now)
        _warn(warnings)
        if as_json:
            _emit({**_summary(item, now), "warnings": warnings})
        else:
            print(to_markdown(item, now=now))
        return 0
    if sub == "log":
        item, warnings = log_item(
            paths,
            args.id,
            done=args.done,
            next_steps=args.next,
            gaps=args.gap,
            files=args.file,
            notes=args.note,
            now=now,
        )
        _warn(warnings)
        if as_json:
            _emit({**_summary(item, now), "warnings": warnings})
        else:
            print(f"logged on {args.id}")
        return 0
    if sub == "next-done":
        step = next_done(paths, args.id, args.n, now=now)
        if as_json:
            _emit({"id": args.id, "done": step.get("text", "")})
        else:
            print(f"done: {step.get('text', '')}")
        return 0
    if sub == "status":
        item = set_status(paths, args.id, args.status, reason=args.reason, now=now)
        if as_json:
            _emit(_summary(item, now))
        else:
            print(f"{args.id} -> {args.status}")
        return 0
    if sub == "harvest":
        return _harvest_cmd(args, paths, now, as_json)
    if sub == "show":
        item = get_item(paths, args.id)
        if as_json:
            _emit(_summary(item, now, full=True))
        else:
            print(to_markdown(item, now=now))
        return 0
    project = project_name(explicit=explicit, hub_dir=hub_dir)
    if sub == "resume":
        items = open_items(paths, project)
        if as_json:
            _emit({"project": project, "items": [_summary(i, now) for i in items]})
            return 0
        if not items:
            print(
                f"No open work for {project}. Start one with: "
                'workgraph agents work start "<title>"'
            )
            return 0
        print(f"# Open work in {project} (oldest first)\n")
        for item in items:
            print(to_markdown(item, now=now) + "\n")
        print(
            "Take one with `workgraph agents work claim <id>`. Leave items another "
            "agent claimed unless the claim expired."
        )
        return 0
    everywhere = args.everywhere
    items = _all_items(paths, None if everywhere else project, include_done=args.all)
    if as_json:
        _emit(
            {
                "project": None if everywhere else project,
                "items": [_summary(i, now) for i in items],
            }
        )
        return 0
    if not items:
        where = "" if everywhere else f" for {project}"
        print(f"No {'' if args.all else 'open '}work recorded{where}.")
        return 0
    for item in items:
        mark = "*" if claim_live(item, now) else ""
        print(
            f"{item.get('id')}  {item.get('status', ''):<11} "
            f"{str(item.get('project', ''))[:22]:<22} "
            f"{(item.get('owner') or '-') + mark:<8} next:{len(_pending(item))}  "
            f"{str(item.get('title', ''))[:70]}"
        )
    print("(* = claimed right now)")
    return 0


def _harvest_cmd(
    args: argparse.Namespace,
    paths: HubPaths,
    now: dt.datetime | None,
    as_json: bool,
) -> int:
    from workgraph.agents import components

    item, gaps = harvest_item(
        paths,
        args.id,
        extend=args.extend,
        create=args.create,
        skip=[(n, r) for n, r in args.skip],
        skip_unmapped=args.skip_unmapped,
        skip_all=args.skip_all,
        now=now,
    )
    res = components.resolve(
        paths, [str(f) for f in item.get("files", [])], str(item.get("repo_path") or "")
    )
    if as_json:
        _emit(
            {
                "id": item["id"],
                "owned": res.owned,
                "unmapped": res.unmapped,
                "harvest": item.get("harvest", []),
                "gaps": gaps,
            }
        )
        return 0
    for name, files in sorted(res.owned.items()):
        print(f"{name}: {', '.join(files[:4])}")
    if res.unmapped:
        print(f"(no component skill): {', '.join(res.unmapped[:6])}")
    for h in item.get("harvest", []):
        print(
            f"decided: {h['decision']} {h['component']} {h.get('reason', '')}".rstrip()
        )
    if gaps:
        print("still needed before done:")
        for gap in gaps:
            print(f"- {gap}")
        print(
            "Write what you verified into the skill (skill component-skill-author), "
            "then: --extend SKILL | --create SKILL | --skip SKILL REASON"
        )
    else:
        print("harvest complete; the item can be closed")
    return 0


def _summary(
    item: Mapping[str, Any], now: dt.datetime | None, *, full: bool = False
) -> dict[str, Any]:
    """One item for ``--json``; ``full`` adds done steps, notes and history."""
    out: dict[str, Any] = {
        "id": item.get("id"),
        "project": item.get("project"),
        "status": item.get("status"),
        "title": item.get("title"),
        "ticket": item.get("ticket") or None,
        "owner": item.get("owner") or None,
        "claim_live": claim_live(item, now),
        "branch": item.get("branch") or None,
        "blocked_reason": item.get("blocked_reason") or None,
        "next": [_text(n) for n in _pending(item)],
        "gaps": [_text(g) for g in item.get("gaps", [])],
        "files": [str(f) for f in item.get("files", [])],
        "harvest": list(item.get("harvest", [])),
        "updated": item.get("updated") or item.get("created"),
    }
    if full:
        out["done"] = [_text(d) for d in item.get("done", [])]
        out["notes"] = [_text(n) for n in item.get("notes", [])]
        out["history"] = list(item.get("history", []))
    return out
