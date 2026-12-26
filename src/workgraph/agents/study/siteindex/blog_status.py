# SPDX-License-Identifier: Apache-2.0
"""Progress of AI blogs and engineering blogs in `study site status`
(ADR-0077 §39).

The status table lists every site by pages read, so the blogs were lost
among hundreds of course and interview sites, and every Medium-hosted
company blog (``medium.com/airbnb-engineering`` ...) hid inside one
``medium.com`` row. This module sorts indexed sites into two groups and
splits Medium into its publications:

- ``ai``: a site from an AI seed pack (agentic AI, inference, AI engineer,
  AI era) or an AI company's own site.
- ``engineering``: a site from the engineering-blog packs, a known company
  engineering blog, or a host named like a blog (``blog.``, ``engineering.``).

Shared platforms (Medium, GitHub) are never a group member themselves: their
pages are other people's work.
"""

from __future__ import annotations

import functools
import urllib.parse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import query, store
from workgraph.agents.study.siteindex.company_blogs import BLOGS, NOT_PRODUCT
from workgraph.agents.study.siteindex.company_posts import (
    BLOG_PACKS,
    PLATFORMS,
    _ai_brand,
    is_blog_host,
)
from workgraph.agents.study.siteindex.query import NOT_FAILED
from workgraph.agents.study.siteindex.seedpacks import PACKS

AI_PACKS = frozenset({"agentic-ai", "inference", "ai-engineer", "ai-era"})
GROUPS = {"ai": "AI blogs", "engineering": "Engineering blogs"}
MEDIUM = "medium.com"


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


@functools.cache
def _pack_hosts(names: frozenset[str]) -> frozenset[str]:
    return frozenset(_host(u) for n in names for u, _ in PACKS.get(n, ()))


def group_of(host: str) -> str:
    """``"ai"``, ``"engineering"`` or ``""`` (not a blog)."""
    h = host.lower().removeprefix("www.")
    if h in PLATFORMS:
        return ""
    if h in _pack_hosts(AI_PACKS) or _ai_brand(h):
        return "ai"
    if h in _pack_hosts(BLOG_PACKS) or is_blog_host(h):
        return "engineering"
    return ""


def _medium_slugs() -> list[str]:
    """Medium publications the company list and the blog packs name."""
    urls = [u for b, (_, u) in BLOGS.items() if b not in NOT_PRODUCT]
    urls += [u for n in BLOG_PACKS | AI_PACKS for u, _ in PACKS.get(n, ())]
    out = []
    for u in urls:
        p = urllib.parse.urlsplit(u)
        segs = [s for s in p.path.split("/") if s]
        if _host(u) == MEDIUM and segs:
            out.append(segs[0].lower())
    return sorted(set(out))


def _slug(url: str) -> str:
    segs = [s for s in urllib.parse.urlsplit(url).path.split("/") if s]
    return segs[0].lower() if segs else ""


def publications(paths: HubPaths) -> list[dict[str, Any]]:
    """One row per Medium company blog: pages read, waiting, failed,
    progress. Empty when ``medium.com`` has no index yet."""
    slugs = _medium_slugs()
    if not slugs or MEDIUM not in store.hosts(paths):
        return []
    rows: dict[str, dict[str, Any]] = {
        s: {"host": f"{MEDIUM}/{s}", "ok": 0, "queued": 0, "failed": 0, "done": 0}
        for s in slugs
    }
    from workgraph.agents.study.siteindex import metrics

    with store.connect(paths, MEDIUM, create=False) as con:
        queue = dict(con.execute("SELECT url, coalesce(via, '') FROM queue"))
        # a page queued for its weekly re-read is handled (siteindex_metrics)
        queued = {u for u, via in queue.items() if via != metrics.REREAD_VIA}
        for u, via in queue.items():
            r = rows.get(_slug(u))
            if r is None:
                continue
            r["queued"] += 1
            key = "waiting_reread" if via == metrics.REREAD_VIA else "waiting"
            r[key] = int(r.get(key, 0)) + 1
        for u, status in con.execute("SELECT url, status FROM pages"):
            r = rows.get(_slug(u))
            if r is None:
                continue
            r["ok"] += int(status == "ok")
            r["tried"] = int(r.get("tried", 0)) + 1
            r["failed"] += int(status not in NOT_FAILED)
            r["done"] += int(u not in queued)
    for r in rows.values():
        wait = int(r.get("waiting", 0))
        r["waiting"], r["waiting_reread"] = wait, int(r.get("waiting_reread", 0))
        r["known"] = r["done"] + wait
        r["handled"] = r["done"]
        r["progress"] = (
            metrics.crawl_pct(r["done"], r["known"], wait) if r["known"] else 0.0
        )
        if r["known"]:  # a publication never seen is "not read yet", not empty
            query.set_finish(r)
    return sorted(rows.values(), key=lambda r: (-r["ok"], r["host"]))


def split(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Status rows of blog sites by group (rows keep their order)."""
    out: dict[str, list[dict[str, Any]]] = {g: [] for g in GROUPS}
    for r in rows:
        g = group_of(r["host"])
        if g:
            out[g].append(r)
    return out


def total(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One group's sites, pages, waiting, failed and overall progress."""
    from workgraph.agents.study.siteindex import metrics

    done = sum(int(r.get("done") or 0) for r in rows)
    known = sum(int(r.get("known") or 0) for r in rows)
    waiting = sum(int(r.get("waiting", r.get("queued", 0)) or 0) for r in rows)
    return {
        "sites": len(rows),
        "finished": sum(
            1 for r in rows if int(r.get("waiting", r.get("queued", 0)) or 0) == 0
        ),
        # finished with nothing indexed (``query.finish``): not done
        "nothing": sum(1 for r in rows if r.get("state") == "nothing found"),
        "ok": sum(r.get("ok", 0) for r in rows),
        "queued": sum(r.get("queued", 0) for r in rows),
        "waiting": waiting,
        "failed": sum(r.get("fixable", r.get("failed", 0)) for r in rows),
        "progress": metrics.crawl_pct(done, known, waiting) if known else 1.0,
    }
