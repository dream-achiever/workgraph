# SPDX-License-Identifier: Apache-2.0
"""Read the whole site, not only the page you bookmarked (ADR-0077 §38).

Forty bookmarks under ``workat.tech/problem-solving/`` say "this section is
worth my time", not "these forty pages and nothing else". ``plan`` turns your
bookmarks into sections: per site, every first path segment holding at least
``SECTION_MIN`` of your study bookmarks becomes a section to read in full
(``/problem-solving/``, ``/core-cs/``); a site whose bookmarks spread across
its root is read whole. ``apply`` makes each such site a learning site
(``sites.json``, ``source: bookmarks-sections``) with:

- ``paths``: the sections; a site you added yourself only gains sections,
  it never loses any;
- ``seeds``: the pages you bookmarked there, listed even when the site has
  no sitemap (``sites.listing``);
- ``budget``: pages per sync, growing with your bookmarks there
  (``BUDGET_BASE + PER_BOOKMARK * n``, at most ``BUDGET_MAX``). A site whose
  pages backed no answer for ``SHRINK_DAYS`` gets half its budget (never
  below ``BUDGET_MIN``): effort goes where it pays.

Sites read page by page through a site reader (LeetCode, GitHub, Medium,
YouTube, Google Docs) and job, download and social sites are never added.
"""

from __future__ import annotations

import datetime as dt
import re
import urllib.parse
from collections import Counter
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks
from workgraph.agents.study.config import read_obj, write_json
from workgraph.agents.study.feeds import Fetch, fetch
from workgraph.agents.study.learnsites import sites

Log = Callable[[str], None]
SOURCE = "bookmarks-sections"
MIN_BOOKMARKS = 5  # study bookmarks a site needs before it is read whole
SECTION_MIN = 2  # bookmarks under one first path segment that make it a section
BUDGET_BASE = 40
PER_BOOKMARK = 10
BUDGET_MAX = 400
BUDGET_MIN = 20
SHRINK_DAYS = 60
MAX_SEEDS = 200
# read page by page (bookmarks_readers), or not learning sites at all
NOT_WHOLE = (
    {
        "leetcode.com",
        "github.com",
        "gist.github.com",
        "medium.com",
        "stackoverflow.com",
        "quora.com",
        "reddit.com",
        "linkedin.com",
        "practice.geeksforgeeks.org",
        "dev.to",
        "hashnode.com",
        "substack.com",
        "wikipedia.org",
        "en.wikipedia.org",
        "archive.org",
        "web.archive.org",
        "amazon.com",
        "amazon.in",
        "udemy.com",
        "coursera.org",
        "scaler.com",
    }
    | bookmarks.VIDEO_HOSTS
    | bookmarks.DOC_HOSTS
)


# sections that are accounts, contests, hiring or certificates, not learning
_JUNK_SECTION = re.compile(
    r"^(?:profile|profiles|users?|u|me|account|settings|login|signup|recruit|"
    r"hiring|jobs?|careers?|challenges|contests?|competitions?|hackathons?|"
    r"leaderboard|certificates?|\w*_certificate|pricing|events?|community|offers?|"
    r"partners?|affiliates?|deals?|checkout|cart|"
    r"\d{4}|[a-z]{2}(?:-[A-Za-z]{2})?)$"
)


def registry_path(paths: HubPaths) -> Any:
    return bookmarks.folder(paths) / "sites.json"


def _registry(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(registry_path(paths))
    if not isinstance(data.get("hosts"), dict):
        data["hosts"] = {}
    return data


def budget_for(n: int) -> int:
    return min(BUDGET_MAX, BUDGET_BASE + PER_BOOKMARK * max(0, n))


def _whole_ok(host: str) -> bool:
    if not host or bookmarks._is(host, NOT_WHOLE):
        return False
    skip = bookmarks.DOWNLOAD_HOSTS | bookmarks.JOB_HOSTS | bookmarks.SOCIAL_HOSTS
    return not bookmarks._is(host, skip) and not host.startswith(("careers.", "jobs."))


def plan(paths: HubPaths) -> list[dict[str, Any]]:
    """Sites to read whole (or by section), most bookmarked first."""
    by_host: dict[str, list[str]] = {}
    scheme: dict[str, str] = {}
    for url, row in bookmarks.items(paths, "study"):
        host = str(row.get("host") or bookmarks.host_of(url))
        if not _whole_ok(host) or row.get("type") not in bookmarks.READ_TYPES:
            continue
        by_host.setdefault(host, []).append(url)
        p = urllib.parse.urlsplit(url)
        scheme.setdefault(host, f"{p.scheme}://{p.netloc}/")
    out: list[dict[str, Any]] = []
    for host, urls in by_host.items():
        if len(urls) < MIN_BOOKMARKS:
            continue
        firsts: Counter[str] = Counter()
        for u in urls:
            segs = [s for s in urllib.parse.urlsplit(u).path.split("/") if s]
            if len(segs) >= 2 and not _JUNK_SECTION.match(segs[0]):
                firsts[segs[0]] += 1  # a page inside a section, not a root slug
        inside = sum(firsts.values())
        sections = sorted(f"/{s}/" for s, n in firsts.items() if n >= SECTION_MIN)
        # mostly root-level slugs (a blog, GeeksforGeeks): read the whole site
        if inside < len(urls) / 2:
            sections = []
        out.append(
            {
                "host": host,
                "url": scheme[host],
                "paths": sections,
                "bookmarks": len(urls),
                "budget": budget_for(len(urls)),
                "seeds": sorted(urls)[:MAX_SEEDS],
            }
        )
    out.sort(key=lambda r: (-int(r["bookmarks"]), str(r["host"])))
    return out


def _used(paths: HubPaths) -> dict[str, dict[str, Any]]:
    from workgraph.agents.study.learnsites import sites_auto

    hosts: dict[str, dict[str, Any]] = sites_auto.load(paths)["hosts"]
    return hosts


def apply(
    paths: HubPaths, today: dt.date | None = None, log: Log = lambda m: None
) -> dict[str, list[str]]:
    """Add or update the sites ``plan`` names; what changed."""
    today = today or clock.today()
    reg = _registry(paths)
    rows = sites.load(paths)
    by_host = {sites.host_of(s["url"]): s for s in rows}
    used = _used(paths)
    gone = sites.removed(paths)  # you removed them: never add them back
    done: dict[str, list[str]] = {"added": [], "widened": [], "shrunk": []}
    for p in plan(paths):
        host = p["host"]
        if host in gone and host not in by_host:
            continue
        mine = reg["hosts"].setdefault(host, {"added": today.isoformat()})
        budget = p["budget"]
        if int(mine.get("budget_cap") or 0):
            budget = min(budget, int(mine["budget_cap"]))
        added = bookmarks_date(mine.get("added")) or today
        last_shrunk = bookmarks_date(mine.get("shrunk")) or added
        u = used.get(host, {})
        if (today - last_shrunk).days >= SHRINK_DAYS and not int(u.get("used") or 0):
            budget = max(BUDGET_MIN, budget // 2)
            mine.update(budget_cap=budget, shrunk=today.isoformat())
            done["shrunk"].append(host)
        mine.update(bookmarks=p["bookmarks"], sections=p["paths"], budget=budget)
        site = by_host.get(host)
        if site is None:
            site = {
                "url": p["url"],
                "paths": p["paths"],
                "tier": "expert",
                "kind": "sitemap",
                "source": SOURCE,
            }
            rows.append(site)
            by_host[host] = site
            done["added"].append(host)
        elif site.get("source") == SOURCE:
            site["paths"] = p["paths"]
        elif site["paths"] and site.get("kind", "sitemap") == "sitemap":
            # yours: only widened, by the sections you bookmarked
            new = [s for s in p["paths"] if s not in site["paths"]]
            if not p["paths"]:
                new = []  # root-level bookmarks never widen a site you limited
            if new:
                site["paths"] = [*site["paths"], *new]
                done["widened"].append(host)
        if site.get("kind", "sitemap") == "sitemap":
            site["budget"] = budget
            site["seeds"] = p["seeds"]
    sites.save(paths, rows)
    reg["applied"] = today.isoformat()
    write_json(registry_path(paths), reg)
    if done["added"] or done["widened"]:
        log(
            f"bookmarks: {len(done['added'])} site(s) read whole or by section, "
            f"{len(done['widened'])} widened"
        )
    return done


def bookmarks_date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


def hosts(paths: HubPaths) -> set[str]:
    """Sites read whole because of your bookmarks."""
    return set(_registry(paths)["hosts"])


def sync(
    paths: HubPaths,
    get: Fetch = fetch,
    log: Log = lambda m: None,
    max_sites: int = 0,
    max_seconds: float = 0,
    only_due: bool = False,
    only: str = "",
    today: dt.date | None = None,
) -> dict[str, dict[str, int]]:
    """Sync the sites read for your bookmarks, each with its own budget; the
    counts are kept for ``coverage``. ``today``: the pass's day (default now)."""
    want = {h for h in hosts(paths) if not only or only in h}
    out = sites.sync(
        paths,
        get,
        log,
        only_due=only_due,
        max_sites=max_sites,
        max_seconds=max_seconds,
        hosts=want,
        budgets=True,
        today=today,
    )
    reg = _registry(paths)
    day = (today or clock.today()).isoformat()
    for host, counts in out.items():
        reg["hosts"].setdefault(host, {})["last_sync"] = {"at": day, **counts}
    write_json(registry_path(paths), reg)
    return out


def last_sync(paths: HubPaths) -> dict[str, dict[str, Any]]:
    return {h: r.get("last_sync") or {} for h, r in _registry(paths)["hosts"].items()}
