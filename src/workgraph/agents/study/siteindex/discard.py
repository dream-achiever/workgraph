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
from workgraph.agents.study.siteindex import store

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
    if out:
        _forget(paths, list(out))
    return out


def _forget(paths: HubPaths, hosts: list[str]) -> None:
    """What other stores kept from the dropped sites: their topics in
    ``topics.json`` and their review cards (deck ``sites``)."""
    from workgraph.agents.study.siteindex import graph, practice

    graph.forget_topics(paths, hosts)
    practice.retire(paths, hosts)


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
    from workgraph.agents.study.siteindex import alive, blocklist, signin

    have = set(store.hosts(paths))
    skipped = [h for h, c in signin.choices(paths).items() if c == "skip"]
    # left out by the alive check: dead, parked, broken certificate, 404,
    # malware/phishing (2026-12-12); their pages kept answering searches
    gone = [h for h, v in alive.load(paths).items() if v.get("state") in alive.GONE]
    bad = blocklist.load(paths)
    from workgraph.agents.study.siteindex.never import never

    # malware/phishing, and kinds never indexed: news, ethical hacking,
    # government, package repositories, service companies
    flagged = [h for h in have if blocklist.listed(h, bad) or never(h)]
    return sorted(
        {h for h in [*skipped, *gone, *flagged] if store.folder(paths, h).name in have}
    )


def sweep(paths: HubPaths, now: dt.datetime | None = None) -> dict[str, int]:
    """Drop the index of every skipped host that still has one."""
    return discard(paths, leftovers(paths), now)


# A company site must be missing from every run's site list this long before
# its index goes (2026-12-26): one run with a cut-down list (a test script that
# patched ``crawl.candidates``, a site waiting for review) once sent the indexes
# of 15 company sites (1,360+ pages, mistral.ai's /news posts) to the Trash.
COMPANY_GRACE_HOURS = 24.0


def missing_file(paths: HubPaths) -> Path:
    """host -> when it was first missing from the site list (``company_leftovers``)."""
    return store.root(paths) / "company-missing.json"


def _missing_long_enough(
    paths: HubPaths, drop: list[str], now: dt.datetime, grace_hours: float
) -> list[str]:
    """The hosts of ``drop`` missing for ``grace_hours``; the others are noted
    with the time first seen missing. A host back in the list is forgotten."""
    now = now.replace(tzinfo=None)
    seen = _state.read_json(missing_file(paths), default={})
    seen = seen if isinstance(seen, dict) else {}
    since: dict[str, dt.datetime] = {}
    for h in drop:
        try:
            since[h] = dt.datetime.fromisoformat(str(seen[h])).replace(tzinfo=None)
        except (KeyError, ValueError):
            since[h] = now
    ripe = [h for h in drop if now - since[h] >= dt.timedelta(hours=grace_hours)]
    left = {
        h: t.isoformat(timespec="seconds") for h, t in since.items() if h not in ripe
    }
    if left != seen:
        _state.write_json_atomic(missing_file(paths), left)
    return ripe


def company_leftovers(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    now: dt.datetime | None = None,
    grace_hours: float = COMPANY_GRACE_HOURS,
) -> dict[str, int]:
    """Drop the index of each product/AI company website that is no longer
    in ``sites`` (no engineering post of it is left to read) and has not been
    for ``grace_hours`` (0 = at once, as before 2026-12-26)."""
    from workgraph.agents.study.siteindex import company_posts as cposts

    keep = {store.folder(paths, s["host"]).name for s in sites}
    drop = [
        h for h in store.hosts(paths) if h not in keep and cposts.is_company_site(h)
    ]
    if grace_hours > 0:
        drop = _missing_long_enough(paths, drop, now or clock.local(), grace_hours)
    return discard(paths, drop, now)
