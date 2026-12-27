# SPDX-License-Identifier: Apache-2.0
"""``sites-to-index.txt``: the websites the index will visit, in order
(ADR-0077 §39).

A plain file you can open any time. It is rewritten from the live list
(``siteindex_crawl.candidates``) after every alive check, ``--keep`` and
sign-in choice, and after every index run, so dead and parked sites leave it
and renamed ones show under their new name without a manual step.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

NAME = "sites-to-index.txt"


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / NAME


def _pages(paths: HubPaths, host: str) -> int:
    """Pages read so far (0 when the site has no index yet)."""
    p = store.db_path(paths, host)
    if not p.is_file():
        return 0
    try:
        con = _state.connect(p, readonly=True, timeout_s=5)
        try:
            row = con.execute("SELECT COUNT(*) FROM pages WHERE status='ok'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return 0
    return int(row[0] or 0)


def render(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    choices: dict[str, str],
    left_out: int,
    now: dt.datetime | None = None,
    careers: int = 0,
    review_note: str = "",
    stop: Callable[[], bool] = lambda: False,
) -> str:
    stamp = (now or clock.local()).strftime("%Y-%m-%d %H:%M")
    rows = [s for s in sites if choices.get(s["host"]) != "skip"]
    skipped = len(sites) - len(rows)
    lines = [
        "# Websites workgraph will index, in this order (rank 1 first).",
        f"# {len(rows)} websites; updated {stamp} by workgraph (do not edit:"
        " it is rewritten after every index run and alive check).",
        f"# Left out: {left_out} gone or parked (`study site alive --show`),"
        f" {careers} career sites, {skipped} you skipped.",
        "# Company and career websites are replaced by the company's engineering"
        ' blog; change one in company-blogs.json (host -> blog URL, or "" to'
        " keep the site).",
        "# Remove one:  workgraph agents study site signin --skip HOST",
        *([review_note] if review_note else []),
        "# rank  bkm  scope  pages  choice  host",
    ]
    for i, s in enumerate(rows, 1):
        if stop():
            raise TimeoutError("the run's time is up: the old list stays")
        host = s["host"]
        scope = "whole" if s.get("whole") else "pages"
        moved = f"  (was {s['moved_from']})" if s.get("moved_from") else ""
        if s.get("blog_for"):
            moved += f"  (engineering blog of {', '.join(s['blog_for'])})"
        lines.append(
            f"{i:5}  {int(s.get('bookmarks', 0)):3}  {scope:5}  "
            f"{_pages(paths, host):5}  {choices.get(host) or '-':6}  {host}{moved}"
        )
    return "\n".join(lines) + "\n"


def write(
    paths: HubPaths,
    now: dt.datetime | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> Path:
    """Rewrite the list from the live candidates; returns its path."""
    from workgraph.agents.study.siteindex import alive, companies, crawl, signin

    # what crawl.candidates(alive=True) does, keeping the career count
    raw = alive.apply(paths, crawl.candidates(paths, alive=False))
    sites, careers = companies.apply(raw, companies.overrides(paths))
    states = alive.load(paths).values()
    left_out = sum(1 for v in states if v.get("state") in alive.GONE)
    choices = signin.choices(paths)
    note = _review(paths, sites, choices, now)
    text = render(
        paths,
        sites,
        choices,
        left_out,
        now,
        careers=len(careers),
        review_note=note,
        stop=stop,
    )
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, text)
    return p


def _review(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    choices: dict[str, str],
    now: dt.datetime | None,
) -> str:
    """Rewrite review-not-helpful.txt (removing flagged sites first when
    ``site_review_remove`` is on, which updates ``choices``); the header line."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import review

    auto = cfgmod.load(paths).site_review_remove
    p, gone = review.write(paths, sites, choices, now, auto=auto)
    if auto:
        return f"# Not helpful: removed automatically, listed in {p.name}" + (
            f" ({len(gone)} this time)" if gone else ""
        )
    flagged = sum(
        1
        for line in p.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    return f"# Not helpful: {flagged} flagged in {p.name} (review, then --skip-from it)"


def refresh(paths: HubPaths, stop: Callable[[], bool] = lambda: False) -> Path | None:
    """``write`` that never breaks the caller (an index run, a check). ``stop``:
    the run's time is up; the old list stays until the next run (killed at
    900 s while counting pages, 2026-12-27 11:18 and 18:27)."""
    try:
        return write(paths, stop=stop)
    except (OSError, ValueError, KeyError, sqlite3.Error):
        return None
