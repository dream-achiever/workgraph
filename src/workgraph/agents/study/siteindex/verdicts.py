# SPDX-License-Identifier: Apache-2.0
"""One verdict for every website: does it fit the goal, and why (ADR-0077 §39).

``triage`` decides on a discovered site before it is read, by its links. This
rechecks *every* site (indexed, planned, approved but unread) on what is known
now: ``triage.decide`` first (your decisions, sites you kept, never-kinds and
review rules win), then the pages read, by their score after the last rescore:

* ``remove``: at least ``MIN_READ`` pages read and under ``POOR`` of them fit;
* ``keep only this section``: the goal pages sit in one section and the many
  pages read outside it do not fit;
* ``not read``: you or the job approved the site, but the crawl plan leaves it
  out (a company's website whose posts are read elsewhere, a dead or moved
  address): the reason is saved, nothing changes (``_unplanned``);
* ``keep``: everything else, with the numbers. Few pages read is never a
  reason to remove: of 18 sites with no good page in their first 20, 11 were
  good sites (2026-12-28).

``write`` saves verdict, reason, date and three titles per site
(``site-verdicts.json``); the site job does so once a day (``daily``). Nothing
is removed here: ``triage.apply`` does that for the hosts you name, and
``triage --undo DAY`` reverts it.
"""

from __future__ import annotations

import json
import math
import sqlite3
import urllib.parse
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store, triage
from workgraph.agents.study.siteindex.score import RELEVANT
from workgraph.state import read_json, write_text_atomic

NAME = "site-verdicts.json"
NAMES = {"keep": "keep", "path": "keep only this section", "drop": "remove"}
NOT_READ = "not read"  # approved, but no crawl plans it
MIN_READ = 30  # pages read before a poor share says something about the site
POOR = 0.03
SECTION_MIN = 5  # goal pages in the section
SECTION_SHARE = 0.95  # of the site's goal pages
OUTSIDE_POOR = 0.05  # goal share of the pages read outside it, at most
TITLES = 3

Page = tuple[str, str, float]  # url, title, score


def _number(x: Any) -> float:
    """A stored score; 0 for a damaged one: a single text value in one site's
    index stopped the verdicts of every site (2026-12-29)."""
    try:
        n = float(x or 0)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def _pages(paths: HubPaths, host: str) -> list[Page]:
    """The pages read, best first (read only)."""
    try:
        with store.connect(paths, host, create=False) as con:
            rows = con.execute(
                "SELECT url, title, content FROM pages WHERE status='ok' "
                "ORDER BY content DESC, url"
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []
    pages = [(str(r[0]), str(r[1] or ""), _number(r[2])) for r in rows]
    return sorted(pages, key=lambda p: (-p[2], p[0]))


def _section(url: str) -> str:
    segs = [x for x in urllib.parse.urlsplit(url).path.split("/") if x]
    return f"/{segs[0]}/" if len(segs) > 1 else "/"


def section_of(pages: list[Page]) -> str:
    """The one section worth keeping, or "" (the goal pages are spread, or the
    rest of the site is not clearly off the goal)."""
    good = Counter(_section(u) for u, _t, s in pages if s >= RELEVANT)
    if not good:
        return ""
    root, n = good.most_common(1)[0]
    if root == "/" or n < SECTION_MIN or n < SECTION_SHARE * sum(good.values()):
        return ""
    out = [s >= RELEVANT for u, _t, s in pages if _section(u) != root]
    return root if len(out) >= MIN_READ and sum(out) <= OUTSIDE_POOR * len(out) else ""


def judge(row: dict[str, Any], pages: list[Page], chosen: bool) -> dict[str, Any]:
    """``row`` (``triage.decide``) with the pages' say. ``chosen``: you or a
    seed pack picked the site, so its pages never remove it."""
    good = sum(1 for _u, _t, s in pages if s >= RELEVANT)
    if row["decision"] != "keep" or row["rule"] in ("kept", "manual"):
        return row
    if not pages:
        return row
    share = good / len(pages)
    seen = f"{good} of {len(pages)} pages read fit a goal"
    if len(pages) >= MIN_READ and share < POOR and not chosen:
        return row | {"decision": "drop", "rule": "pages", "why": seen}
    root = "" if chosen or row["rule"] == "scoped" else section_of(pages)
    if root:
        return row | {"decision": "path", "rule": "section", "roots": [root],
                      "why": f"{seen}, nearly all in {root}"}  # fmt: skip
    if len(pages) < MIN_READ and share < POOR:
        seen += ": too few read to judge the site"
    return row | {"rule": "pages", "why": seen}


def _own(info: dict[str, Any]) -> str:
    own = info.get("own") or {}
    if not own:
        return "not read yet: approved on the links to it"
    return (
        f"not read yet: {own.get('good', 0)} of {own.get('read', 0)} sampled pages fit"
    )


def _unplanned(host: str, state: dict[str, Any], blocked: bool) -> str:
    """Why no crawl plans an approved site."""
    from workgraph.agents.study.siteindex import alive, companies, company_posts, never

    if why := never.reason(host):
        return why
    if blocked:
        return "on the malware and phishing blocklist"
    seen = str(state.get("state") or "")
    if seen in alive.GONE or seen == "moved":
        return f"{seen}: {state.get('detail') or 'by the last alive check'}"
    if companies.is_career(host):
        return "a career website: never read"
    if company_posts.is_company_site(host):
        blog = companies.blog_for(host)
        return "a company's website: only its engineering posts are read" + (
            f" ({blog})" if blog else ", and no link points to one here"
        )
    return "the crawl plan leaves it out"


def build(paths: HubPaths) -> list[dict[str, Any]]:
    """One row per site, removals first; every row has a reason, the day and
    up to ``TITLES`` titles (pages, else link texts or your bookmarks)."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.siteindex import (
        alive,
        blocklist,
        crawl,
        signin,
        sources,
    )
    from workgraph.agents.study.siteindex import review as rv

    day = clock.local().strftime("%Y-%m-%d")
    data, kept = triage.load(paths), rv.kept(paths)
    folders = {store.folder(paths, h).name: h for h in store.hosts(paths)}
    skip = {h for h, c in signin.choices(paths).items() if c == "skip"}
    found = sources.load(paths)["discovered"]
    marks = rv.titles_by_host(bookmarks.items(paths))
    sites = [s for s in crawl.candidates(paths) if s["host"] not in skip]
    planned = {store.folder(paths, s["host"]).name for s in sites}
    sites += [
        {"host": h, "source": "unplanned"}
        for f, h in folders.items() if f not in planned and h not in skip
    ]  # fmt: skip
    out = []
    for s in sites:
        host = str(s["host"])
        info = found.get(host) or found.get(str(s.get("moved_from") or "")) or {}
        texts = marks.get(host, []) + [str(a) for a in info.get("anchors") or []]
        indexed = store.folder(paths, host).name in folders
        pages = _pages(paths, host) if indexed else []
        goal = [urllib.parse.urlsplit(u).path for u, _t, x in pages if x >= RELEVANT]
        row = triage.decide(s, texts, kept, data["manual"], goal or None)
        row = judge(row, pages, s.get("source") != "discovered")
        if not pages and row["rule"] in ("goal", "scoped"):
            row = row | {"why": _own(info) if info else "yours, not read yet"}
        own = [str(t) for t in (info.get("own") or {}).get("titles") or []]
        titles = [t or u for u, t, _x in pages] or own or [t for t in texts if t]
        out.append(
            row | {
                "verdict": NAMES[row["decision"]],
                "day": day,
                "indexed": indexed,
                "source": str(s.get("source") or "bookmarks"),
                "read": len(pages),
                "goal": len(goal),
                "titles": list(dict.fromkeys(titles))[:TITLES] or [host],
            }
        )  # fmt: skip
    have = {r["host"] for r in out} | {str(s.get("moved_from") or "") for s in sites}
    states, bad = alive.load(paths), blocklist.load(paths)
    for host, info in found.items():
        if info.get("status") != "approved" or host in have or host in skip:
            continue
        own = [str(t) for t in (info.get("own") or {}).get("titles") or []]
        texts = own + [str(a) for a in info.get("anchors") or [] if a]
        why = _unplanned(
            host, states.get(host) or {}, bool(blocklist.listed(host, bad))
        )
        out.append(
            {
                "host": host,
                "decision": "keep",  # never applied: there is nothing to change
                "why": why,
                "roots": [],
                "rule": "unplanned",
                "verdict": NOT_READ,
                "day": day,
                "indexed": False,
                "source": "discovered",
                "read": 0,
                "goal": 0,
                "titles": list(dict.fromkeys(texts))[:TITLES] or [host],
            }
        )
    order = {"drop": 0, "path": 1, "keep": 2}
    out.sort(key=lambda r: (order[r["decision"]], r["rule"], r["host"]))
    return out


def named(rows: Iterable[dict[str, Any]], hosts: Iterable[str]) -> list[dict[str, Any]]:
    """The rows of the hosts you named: only these may be applied."""
    want = {h.lower().removeprefix("www.") for h in hosts}
    return [r for r in rows if r["host"] in want]


def write(paths: HubPaths, rows: list[dict[str, Any]]) -> Path:
    p = store.root(paths) / NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    keys = ("verdict", "why", "rule", "day", "titles", "roots", "read", "goal",
            "indexed", "source")  # fmt: skip
    write_text_atomic(
        p, json.dumps({r["host"]: {k: r[k] for k in keys} for r in rows}, indent=1)
    )
    return p


def daily(paths: HubPaths, today: str, again: bool = False) -> int:
    """Save every verdict once a day, so a site that joined has one too;
    ``again``: also when today's are saved (a site just joined). The number
    of sites, 0 when nothing was due."""
    saved = {} if again else read_json(store.root(paths) / NAME, default={})
    seen = saved.values() if isinstance(saved, dict) else ()
    if any(isinstance(r, dict) and r.get("day") == today for r in seen):
        return 0
    rows = build(paths)
    write(paths, rows)
    return len(rows)


def render(rows: list[dict[str, Any]]) -> str:
    n = Counter(r["verdict"] for r in rows)
    names = [*NAMES.values(), *([NOT_READ] if n[NOT_READ] else [])]
    lines = [f"{len(rows)} sites: " + ", ".join(f"{v} {n[v]}" for v in names)]
    for r in rows:
        if r["decision"] == "keep":
            continue
        roots = f" {' '.join(r['roots'])}" if r["roots"] else ""
        lines.append(f"{r['verdict']}: {r['host']}{roots}  {r['why']}")
        lines += [f"    - {t[:90]}" for t in r["titles"]]
    return "\n".join(lines)
