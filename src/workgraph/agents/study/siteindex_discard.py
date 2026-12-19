# SPDX-License-Identifier: Apache-2.0
"""Skipping a website also drops the pages already indexed from it
(ADR-0077 §39).

``study site signin --skip HOST`` (and ``--skip-from``, and the automatic
not-helpful review) once only stopped future indexing: the site's
``graph.db`` stayed, so search kept answering from a site you had removed.
``discard`` moves each skipped site's index folder to the macOS Trash
(``~/.Trash/workgraph-siteindex-<time>/<host>``), so a mistaken skip can be
brought back from the Trash; without a Trash folder it is deleted.
"""

from __future__ import annotations

import datetime as dt
import shutil
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store

# Where removed indexes go; tests point it at a temporary folder.
TRASH: Callable[[], Path] = lambda: Path.home() / ".Trash"  # noqa: E731


def _pages(db: Path) -> int:
    try:
        con = _state.connect(db, readonly=True, timeout_s=5)
        try:
            return int(con.execute("SELECT count(*) FROM pages").fetchone()[0])
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def discard(
    paths: HubPaths, hosts: Iterable[str], now: dt.datetime | None = None
) -> dict[str, int]:
    """Move the index of each host to the Trash; returns host -> pages it held.
    Hosts without an index are left out of the result."""
    out: dict[str, int] = {}
    trash = TRASH()
    stamp = (now or clock.local()).strftime("%Y%m%d-%H%M%S")
    dest = trash / f"workgraph-siteindex-{stamp}"
    for host in dict.fromkeys(hosts):
        folder = store.folder(paths, host)
        if not (folder / "graph.db").is_file():
            continue
        out[host] = _pages(folder / "graph.db")
        if trash.is_dir():
            dest.mkdir(exist_ok=True)
            target = dest / folder.name
            if target.exists():  # same host twice in one second
                shutil.rmtree(target)
            shutil.move(str(folder), str(target))
        else:
            shutil.rmtree(folder)
    return out


def summary(gone: dict[str, int]) -> str:
    """One line for the person, or "" when nothing was indexed."""
    if not gone:
        return ""
    where = "moved to the Trash" if TRASH().is_dir() else "deleted"
    return (
        f"{sum(gone.values())} indexed pages of {len(gone)} websites {where}: "
        + ", ".join(sorted(gone))
    )


def leftovers(paths: HubPaths) -> list[str]:
    """Skipped hosts whose index is still on disk: skips made before skip
    dropped pages (2026-11-29) or written to choices.json by hand. Their
    folders kept answering searches and goal rescores kept rewriting them."""
    from workgraph.agents.study import siteindex_alive as alive
    from workgraph.agents.study import siteindex_blocklist as blocklist
    from workgraph.agents.study import siteindex_signin as signin

    have = set(store.hosts(paths))
    skipped = [h for h, c in signin.choices(paths).items() if c == "skip"]
    # left out by the alive check: dead, parked, broken certificate, 404,
    # malware/phishing (2026-12-12); their pages kept answering searches
    gone = [h for h, v in alive.load(paths).items() if v.get("state") in alive.GONE]
    bad = blocklist.load(paths)
    from workgraph.agents.study.siteindex_never import never

    # malware/phishing, and kinds never indexed: news, ethical hacking,
    # government, package repositories, service companies
    flagged = [h for h in have if blocklist.listed(h, bad) or never(h)]
    return sorted(
        {h for h in [*skipped, *gone, *flagged] if store.folder(paths, h).name in have}
    )


def sweep(paths: HubPaths, now: dt.datetime | None = None) -> dict[str, int]:
    """Drop the index of every skipped host that still has one."""
    return discard(paths, leftovers(paths), now)


def company_leftovers(
    paths: HubPaths, sites: list[dict[str, Any]], now: dt.datetime | None = None
) -> dict[str, int]:
    """Drop the index of each product/AI company website that is no longer
    in ``sites`` (no engineering post of it is left to read)."""
    from workgraph.agents.study import siteindex_company_posts as cposts

    keep = {store.folder(paths, s["host"]).name for s in sites}
    drop = [
        h for h in store.hosts(paths) if h not in keep and cposts.is_company_site(h)
    ]
    return discard(paths, drop, now)
