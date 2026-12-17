# SPDX-License-Identifier: Apache-2.0
"""Automatic fixes keyed by issue kind, beyond the ADR-0096 tier B list.

Each action is local, bounded per run, logged in ``fixes.jsonl`` with its
undo, and reversible. :data:`AUTO` says, per cause name, what already
repairs it by itself, so ``health status`` can tell "handled" from "needs a
code or config change".

* ``requeue-talks``: a talk marked failed after 3 transient errors (HTTP 429,
  timeouts, resets) is queued again after 1, 7, then 30 days. After the third
  try again it stays failed and its issue stays open.
"""

from __future__ import annotations

import datetime as dt
import re

from workgraph.agents.context import HubPaths
from workgraph.agents.health import fixes
from workgraph.agents.health.fixes import Fix

TRANSIENT = re.compile(
    r"HTTP Error 429|Too Many Requests|\b50[234]\b|timed? ?out|Connection "
    r"(?:reset|aborted|refused)|Temporary failure|Remote end closed",
    re.IGNORECASE,
)
BACKOFF_DAYS = (1, 7, 30)
MAX_TALKS = 20  # per run

# cause name -> what repairs it without the developer
AUTO = {
    "dead-domain": "health run pauses the domain for 7 days",
    "source-error": "health run turns the source off after 5 failing lists",
    "pages-blocked": "the crawl reads each page again from the feed or the "
    "archive every 7 days; guessed pages and listings it cannot read turn gone",
    "pages-network": "the crawl tries each page again after 1, 7 and 30 days "
    "(200 a run once a site's retries read)",
    "pages-short": "the crawl tries each page again after 1, 7 and 30 days "
    "(200 a run once a site's retries read)",
    "updated-mid-run": "the runner runs the step again once",
    "local-model-runtime-down": "the runner starts the local model runtime",
    "http-429-loop": "site reads stop at the first 429 and pause the host",
    "transient-error": "health run queues the command to run again "
    "(office queue, once a day)",
    # the Mac had no internet (DNS, no route): a scheduled job waits for it
    # and runs again when it is back; a backup pushes its local commit with
    # the next run (2026-12-15 05:42 backup push, DNS down after wake)
    "network": "the runner waits for the internet and runs the job again "
    "when it is back",
}


def auto_for(name: str, text: str) -> str:
    """What repairs this issue by itself ('' = needs a change)."""
    if name == "talk-failed":
        return (
            "health run queues it again after 1, 7 and 30 days"
            if TRANSIENT.search(text)
            else ""
        )
    return AUTO.get(name, "")


def _parse(raw: object) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def requeue_talks(paths: HubPaths, now: dt.datetime) -> list[Fix]:
    from workgraph.agents.study import talks

    rows = talks.load(paths)
    picked: list[str] = []
    for row in rows:
        if len(picked) >= MAX_TALKS:
            break
        if row.get("state") != "failed":
            continue
        if not TRANSIENT.search(str(row.get("reason") or "")):
            continue
        n = int(row.get("requeued") or 0)
        when = _parse(row.get("updated"))
        if n >= len(BACKOFF_DAYS) or when is None:
            continue
        if now - when < dt.timedelta(days=BACKOFF_DAYS[n]):
            continue
        row.update(
            state="queued",
            tries=0,
            requeued=n + 1,
            updated=now.isoformat("T", "seconds"),
        )
        picked.append(str(row["id"]))
    if not picked:
        return []
    talks.save(paths, rows)
    why = f"{len(picked)} talk(s) failed on a transient error; queued again"
    fix = fixes._new("requeue-talks", ",".join(picked), why, "", now)
    queued = {r["id"] for r in talks.load(paths) if r.get("state") == "queued"}
    fix.held = set(picked) <= queued  # check again
    fixes._append(paths, fix)
    return [fix]


def undo_requeue_talks(paths: HubPaths, fix: Fix) -> str:
    from workgraph.agents.study import talks

    ids = set(fix.target.split(","))
    rows = talks.load(paths)
    back = 0
    for row in rows:
        if row.get("id") in ids and row.get("state") == "queued":
            row["state"] = "failed"
            back += 1
    talks.save(paths, rows)
    return f"{back} talk(s) marked failed again"


def run(paths: HubPaths, now: dt.datetime) -> list[Fix]:
    out: list[Fix] = []
    for action in (requeue_talks,):
        try:
            out += action(paths, now)
        except (OSError, ValueError):
            continue
    return out
