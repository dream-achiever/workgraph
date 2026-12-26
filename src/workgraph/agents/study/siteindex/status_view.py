# SPDX-License-Identifier: Apache-2.0
"""The status view: ``query.status`` rows as ``site status`` shows them.

A site the indexer no longer reads (moved to a new address, out of your
bookmarks and packs, sign-in choice ``skip``) keeps a queue that never
drains, so ``site status`` counts it as done: waiting 0, known = handled,
crawl 100% (blog.vllm.ai's 219 pages kept the AI blogs under 75%,
2026-12-23). Its pages stay searchable.

Before 2026-12-26 only the command did this (``cli_site_status``), so the
totals line in the brief and ``health status study-sites`` depended on
whether ``site status`` or the doctor (raw rows) had saved it last. Now
``site status``, the doctor's report line and the invariants totals all go
through :func:`apply`; the doctor's saved snapshot keeps the raw rows
(stuck-site detection reads them).
"""

from __future__ import annotations

import copy
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import metrics

NO_LONGER_READ = "no longer read"


def no_longer_read(paths: HubPaths, rows: list[dict[str, Any]]) -> set[str]:
    """Hosts of ``rows`` the indexer no longer reads. Empty when the
    indexer's list cannot be read or is empty (every site counts as before)."""
    from workgraph.agents.study.siteindex import crawl
    from workgraph.agents.study.siteindex import signin as si

    try:
        read = {str(s["host"]) for s in crawl.candidates(paths)}
        skip = {h for h, c in si.choices(paths).items() if c == "skip"}
    except Exception:  # status still shows every site as before
        report.exception("study-sites", "sites no longer read")
        return set()
    if not read:
        return set()
    return {r["host"] for r in rows if r["host"] not in read or r["host"] in skip}


def apply(rows: list[dict[str, Any]], gone: set[str] | frozenset[str]) -> None:
    """Count the ``gone`` rows as done, in place: their queue moves to
    ``dropped``, waiting 0, known = handled, progress 1.0. Works on status
    rows and on the doctor's snapshot rows (no ``done`` key: ``handled``)."""
    from workgraph.agents.study.siteindex import query

    for r in rows:
        if r["host"] not in gone:
            continue
        r["dropped"], r["queued"] = r.get("queued", 0), 0
        r["waiting"], r["waiting_reread"] = 0, 0
        r["known"] = r.get("done", r.get("handled", 0))
        r["progress"] = 1.0
        r["last"] = NO_LONGER_READ
        query.set_finish(r)


def view(paths: HubPaths, rows: list[dict[str, Any]]) -> set[str]:
    """``rows`` as ``site status`` shows them (in place); the hosts no
    longer read are returned."""
    gone = no_longer_read(paths, rows)
    apply(rows, gone)
    return gone


def snapshot_totals(
    snapshot: dict[str, dict[str, Any]], gone: set[str] | frozenset[str]
) -> dict[str, Any]:
    """``metrics.totals`` of the doctor's snapshot (host -> raw row, as in
    ``doctor/days/<day>.json``) with ``gone`` counted as done: the totals
    ``site status`` prints. The snapshot stays unchanged."""
    view_rows = [{**copy.deepcopy(r), "host": h} for h, r in snapshot.items()]
    apply(view_rows, gone)
    return metrics.totals(view_rows)
