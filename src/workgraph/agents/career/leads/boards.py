# SPDX-License-Identifier: Apache-2.0
"""Company job boards that answer "not found" for the whole board (ADR-0103).

A Greenhouse, Lever or Ashby board whose API answers HTTP 404 or 410 has
usually moved (the company renamed its board or changed ATS). After
:data:`MOVED_RUNS` such runs in a row spread over :data:`MOVED_DAYS` days or
more, the board is marked ``moved``: it is then fetched once every
:data:`RECHECK_DAYS` days instead of every run, and it is back to normal the
first time it answers. Nothing is ever removed or turned off here: whether to
keep, re-point or stop a board is the developer's decision (rule
developer-decides-money); the daily health check lists the boards with the
commands for each (``health.providers.dead_boards``).

State: ``~/.agents/career/leads/boards.json``, one row per board that has
answered "not found" at least once::

    {"lever:hotstar": {"missing_runs": 3, "days": ["2026-12-19", ...],
     "first_missing": "2026-12-19", "code": "404", "state": "moved",
     "moved_at": "2026-12-21", "checked": "2026-12-21", "last_ok": ""}}
"""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import read_json, write_text_atomic

KINDS = ("greenhouse", "lever", "ashby")  # company boards (one API call each)
MOVED_RUNS = 3  # "not found" runs in a row
MOVED_DAYS = 3  # ... on this many different days at least
RECHECK_DAYS = 7  # a moved board is asked again this often
MOVED = "moved"
_GONE = re.compile(r"HTTP Error (404|410)\b")


def path(paths: HubPaths) -> Path:
    from workgraph.agents.career.leads.config import leads_dir

    return leads_dir(paths) / "boards.json"


def is_board(name: str) -> bool:
    return name.partition(":")[0] in KINDS


def gone_code(status: str) -> str:
    """ "404"/"410" when ``status`` says the whole board was not found."""
    m = _GONE.search(status) if status.startswith("error") else None
    return m.group(1) if m else ""


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        raw = read_json(path(paths), default={})  # broken: set aside, reported
    except OSError:  # a) unreadable: start again
        return {}
    return (
        {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        if isinstance(raw, dict)
        else {}
    )


def save(paths: HubPaths, rows: dict[str, dict[str, Any]]) -> None:
    write_text_atomic(path(paths), json.dumps(rows, indent=1, sort_keys=True))


def due(row: dict[str, Any] | None, day: dt.date) -> bool:
    """Fetch this board on ``day``: always, unless it is moved and was
    checked fewer than :data:`RECHECK_DAYS` days ago."""
    if not row or row.get("state") != MOVED:
        return True
    try:
        checked = dt.date.fromisoformat(str(row.get("checked")))
    except ValueError:
        return True
    return (day - checked).days >= RECHECK_DAYS


def next_check(row: dict[str, Any]) -> str:
    try:
        checked = dt.date.fromisoformat(str(row.get("checked")))
    except ValueError:
        return ""
    return (checked + dt.timedelta(days=RECHECK_DAYS)).isoformat()


def waiting_status(row: dict[str, Any]) -> str:
    """The status line of a moved board this run did not fetch."""
    return (
        f"moved: HTTP {row.get('code', '404')} since {row.get('first_missing', '?')}"
        f"; checked weekly, next {next_check(row)}"
    )


def keep_moved(rows: dict[str, dict[str, Any]], status: dict[str, str]) -> None:
    """A moved board whose weekly check met another error (HTTP 502, a
    timeout) is still moved: its status says so, and the next run asks again
    (``checked`` stays). Before 2026-12-29 the board came back as a source
    error (lever:shopify)."""
    for name, st in status.items():
        row = rows.get(name) or {}
        if row.get("state") == MOVED and st.startswith("error") and not gone_code(st):
            status[name] = f"{waiting_status(row)}; this check failed: {st[7:]}"


def update(
    rows: dict[str, dict[str, Any]], status: dict[str, str], day: dt.date
) -> list[str]:
    """Fold one run's statuses into ``rows``; returns boards that became
    moved this run. A board that answered drops its "not found" streak (and
    its moved state); another error leaves the row as it was."""
    today = day.isoformat()
    newly: list[str] = []
    for name, st in status.items():
        if not is_board(name) or st.startswith(f"{MOVED}:"):
            continue  # not a board, or a moved board this run did not ask
        code = gone_code(st)
        if code:
            row = rows.setdefault(name, {"last_ok": ""})
            row["missing_runs"] = int(row.get("missing_runs") or 0) + 1
            row["days"] = sorted({*row.get("days", []), today})[-10:]
            row["first_missing"] = row.get("first_missing") or today
            row["code"] = code
            row["checked"] = today
            moved = row["missing_runs"] >= MOVED_RUNS and len(row["days"]) >= MOVED_DAYS
            if moved and row.get("state") != MOVED:
                row["state"], row["moved_at"] = MOVED, today
                newly.append(name)
        elif not st.startswith("error"):
            rows[name] = {"last_ok": today}  # it answered: back to normal
    return newly


# the public "list open jobs" API of each kind, and how to read its titles
_API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
}


def _titles(kind: str, data: bytes) -> list[str]:
    raw = json.loads(data)
    jobs = raw if kind == "lever" else (raw or {}).get("jobs", [])
    key = "text" if kind == "lever" else "title"
    return [str(j.get(key) or "") for j in jobs if isinstance(j, dict)]


def elsewhere(name: str, fetch: Any) -> list[dict[str, Any]]:
    """The same board slug on the other kinds that lists open jobs: where a
    moved company board usually went (2026-12-23: ``greenhouse:quora`` ->
    ``ashby:quora``). Facts for the developer only (job count and a sample
    title, to check the owner): nothing is added or turned off here."""
    kind, _, slug = name.partition(":")
    found: list[dict[str, Any]] = []
    for other in KINDS:
        if other == kind or not slug:
            continue
        try:
            titles = _titles(other, fetch(_API[other].format(slug)))
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()  # its response body: never left open
            continue  # not found there, or an answer that is not a board
        if titles:
            found.append(
                {
                    "board": f"{other}:{slug}",
                    "jobs": len(titles),
                    "title": titles[0][:80],
                }
            )
    return found


def look_elsewhere(
    rows: dict[str, dict[str, Any]], fetch: Any, day: dt.date
) -> list[str]:
    """For each moved board asked on ``day`` (so at most weekly), record in
    ``row["elsewhere"]`` the same slug on the other kinds; returns the boards
    with a new home found."""
    today = day.isoformat()
    hits: list[str] = []
    for name, row in rows.items():
        if row.get("state") != MOVED or row.get("checked") != today:
            continue
        if row.get("elsewhere_checked") == today:
            continue
        row["elsewhere"] = elsewhere(name, fetch)
        row["elsewhere_checked"] = today
        if row["elsewhere"]:
            hits.append(name)
    return hits


def watched(rows: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """Boards with an open "not found" streak, moved ones first."""
    out = [(n, r) for n, r in rows.items() if int(r.get("missing_runs") or 0) > 0]
    return sorted(out, key=lambda x: (x[1].get("state") != MOVED, x[0]))
