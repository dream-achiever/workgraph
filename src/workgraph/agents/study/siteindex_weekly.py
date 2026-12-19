# SPDX-License-Identifier: Apache-2.0
"""The weekly goal report of the website index (ADR-0077 §39.4).

One markdown page, ``siteindex/weekly.md``: per goal its completeness now
and a week ago (``siteindex_grid`` snapshots), the strong pages read in the
last 7 days, the topics still missing pages, sources waiting for your
decision (``siteindex_sources``) and how well the scorer agrees with your
marks (``siteindex_gold``). ``due`` says whether a week has passed since
the last report, so the scheduled job writes it once a week.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_grid as gridmod
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_goal import Goal
from workgraph.state import write_text_atomic

STRONG = 0.7
EVERY = 7


def path(paths: HubPaths) -> Path:
    return store.root(paths) / "weekly.md"


def due(paths: HubPaths, today: dt.date) -> bool:
    try:
        last = clock.date_at(path(paths).stat().st_mtime)
    except OSError:
        return True
    return (today - last).days >= EVERY


def _new_strong(paths: HubPaths, since: str, k: int = 12) -> list[dict[str, Any]]:
    out = []
    for h in store.hosts(paths):
        try:
            with store.connect(paths, h, create=False) as con:
                rows = con.execute(
                    "SELECT p.url, p.title, g.goal, g.content FROM pages p "
                    "JOIN page_goal g ON g.url=p.url WHERE p.status='ok' "
                    "AND p.fetched>=? AND g.content>=? AND COALESCE(p.xcanon,'')=''",
                    (since, STRONG),
                ).fetchall()
        except (OSError, sqlite3.Error):
            continue
        out += [
            {"url": r[0], "title": r[1] or r[0], "goal": r[2], "score": r[3], "site": h}
            for r in rows
        ]
    out.sort(key=lambda r: -r["score"])
    keep: dict[str, dict[str, Any]] = {}
    for r in out:
        keep.setdefault(r["url"], r)
    return list(keep.values())[:k]


def _missing(t: dict[str, Any]) -> str:
    return ", ".join(f"{k} {v}" for k, v in t["missing"].items())


def _week_ago(paths: HubPaths, today: dt.date) -> dict[str, Any]:
    cut = (today - dt.timedelta(days=EVERY)).isoformat()
    old = [s for s in gridmod.history(paths) if s.get("day", "") <= cut]
    return old[-1]["goals"] if old else {}


def build(
    paths: HubPaths,
    goals: list[Goal],
    today: dt.date | None = None,
    gold: dict[str, Any] | None = None,
) -> str:
    """The report as markdown (also saves today's grid snapshot)."""
    from workgraph.agents.study import siteindex_sources as sources

    today = today or clock.today()
    grid = gridmod.build(paths, goals)
    before = _week_ago(paths, today)
    gridmod.save(paths, grid, today)
    lines = [f"# Website index: goal report {today.isoformat()}", ""]
    lines += [
        "## Coverage",
        "",
        "| goal | complete topics | completeness | week ago |",
        "|---|---|---|---|",
    ]
    for g in grid["goals"]:
        b = before.get(g["goal"])
        ago = f"{b['completeness']:.0%}" if b else "-"
        lines.append(
            f"| {g['goal']} | {g['complete_topics']}/{g['of']} | "
            f"{g['completeness']:.0%} | {ago} |"
        )
    lines += ["", "## Strong pages read this week", ""]
    since = (today - dt.timedelta(days=EVERY)).isoformat()
    strong = _new_strong(paths, since)
    lines += [
        f"- [{r['title'][:90]}]({r['url']}) ({r['goal']}, {r['score']:.2f})"
        for r in strong
    ] or ["- none"]
    lines += ["", "## Still missing (biggest gaps first)", ""]
    for g in grid["goals"][:6]:
        miss = [t for t in g["topics"] if not t["complete"]][:6]
        if miss:
            lines.append(
                f"- **{g['goal']}**: "
                + "; ".join(f"{t['topic']} ({_missing(t)})" for t in miss)
            )
    waiting = [
        (h, r)
        for h, r in sources.load(paths)["discovered"].items()
        if r.get("status") == "suggested"
    ]
    lines += ["", "## Sources waiting for you", ""]
    lines += [
        f"- {h}: cited by {r.get('sites', 0)} of your sites "
        f"(`workgraph agents study site sources --approve {h}`)"
        for h, r in sorted(waiting, key=lambda x: -float(x[1].get("value") or 0))[:8]
    ] or ["- none"]
    tip = sources.hint(sources.gap_packs(paths, grid))
    if tip:
        lines += ["", "- " + tip]
    if gold is not None:
        lines += ["", "## Scorer vs your marks", ""]
        if gold.get("labels"):
            lines.append(
                f"- {gold['labels']} marked pages: precision "
                f"{gold['precision'] if gold['precision'] is not None else '-'}, "
                f"recall {gold['recall'] if gold['recall'] is not None else '-'}"
            )
        else:
            lines.append("- no marked pages yet (`study site mark URL useful`)")
    return "\n".join(lines) + "\n"


def write(paths: HubPaths, text: str) -> Path:
    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, text)
    return p
