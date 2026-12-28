# SPDX-License-Identifier: Apache-2.0
"""Review discovered websites before they are read (ADR-0077 §39).

A discovered source is a host other indexed pages link to. The automatic
goal check judges it on the link text alone, so news (404media.co), affiliate
hops (coursera.pxf.io), bug trackers and vendor sites got in, each read as a
whole site. ``review`` gives every discovered site one decision with a
reason, before anything is crawled:

* ``drop``: a kind never indexed (``never.kind``), a not-helpful review rule
  (``review.classify`` on its titles and link texts), only ads or sales
  pages link to it, or your own decision;
* ``path``: keep only the post section(s) every link to it points into
  (``/blog/``, ``/engineering/``), or the roots you chose; the rest of the
  site is product and marketing. An indexed site is cut only when at most
  ``OUTSIDE_MAX`` of its goal pages sit outside the section;
* ``keep``: everything else, as the goal check approved it.

``apply`` makes the decisions real: drops become ``skip`` choices (indexed
pages move to the Trash with ``siteindex_discard``, the site is listed as left
out), never-kinds are swept now, path roots go to ``triage.json`` and
``restrict`` cuts the site to them in ``crawl.candidates`` (pages outside are
taken out of search by the crawl's ``company_posts.prune``). ``undo DAY``
reverts a day's apply. Hosts and per-site decisions live in ``triage.json``
(your data), never in this file.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.state import read_json, write_text_atomic

NAME = "triage.json"
REPORT = "triage.md"
DECISIONS = ("keep", "drop", "path")
# an address of a paid ad, not a page someone recommended
AD_MEDIUM = frozenset(
    {"cpc", "ppc", "paid", "paidsocial", "display", "banner", "sponsored",
     "sponsorship", "affiliate", "affiliates"}
)  # fmt: skip


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / NAME


def load(paths: HubPaths) -> dict[str, Any]:
    """``{"manual": {host: {decision, why, roots}}, "paths": {host: [root]},
    "applied": {day: {"skip": [...], "paths": [...]}}}``."""
    try:
        data = read_json(path_of(paths), default={})
    except OSError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ("manual", "paths", "applied"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def kept_paths(paths: HubPaths) -> dict[str, tuple[str, ...]]:
    """host -> the roots it is cut to (applied ``path`` decisions)."""
    return {
        str(h): tuple(str(r) for r in v)
        for h, v in load(paths)["paths"].items()
        if isinstance(v, list) and v
    }


def _root(r: str) -> str:
    return "/" + r.strip("/") + "/"


def restrict(
    sites: list[dict[str, Any]], roots_by_host: dict[str, tuple[str, ...]]
) -> list[dict[str, Any]]:
    """Sites cut to their kept roots: page by page, seeds under a root plus
    each root, goal posts only, pages outside taken out of search by the
    crawl (``company_posts`` + ``post_roots``). Other sites unchanged."""
    from workgraph.agents.study.siteindex.company_blogs import under
    from workgraph.agents.study.siteindex.company_posts import MIN_BUDGET

    if not roots_by_host:
        return sites
    out = []
    for s in sites:
        roots = tuple(_root(r) for r in roots_by_host.get(s["host"], ()))
        if not roots:
            out.append(s)
            continue
        url = urllib.parse.urlsplit(str(s.get("url") or f"https://{s['host']}/"))
        base = f"{url.scheme or 'https'}://{url.netloc or s['host']}"
        seeds = [
            u for u in s.get("seeds") or []
            if under(urllib.parse.urlsplit(u).path.rstrip("/") + "/", roots)
        ]  # fmt: skip
        out.append(
            s | {
                "seeds": list(dict.fromkeys([*seeds, *(base + r for r in roots)])),
                "whole": False,
                "goal_only": True,
                "company_posts": True,
                "post_roots": roots,
                "triaged": True,
                "budget": max(int(s.get("budget") or 0), MIN_BUDGET),
            }
        )  # fmt: skip
    return out


def _is_ad(url: str) -> bool:
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    vals = {v.lower() for k in ("utm_medium", "utm_source") for v in q.get(k, [])}
    return bool(vals & AD_MEDIUM)


def ads_only(seeds: list[str]) -> bool:
    """Every link to the site is a paid ad or a sales page, one an ad at
    least (``?utm_medium=cpc``, ``/pricing``)."""
    from workgraph.agents.study.core.promo import url_why

    return (
        bool(seeds)
        and any(map(_is_ad, seeds))
        and all(_is_ad(u) or url_why(u) for u in seeds)
    )


_FILE = re.compile(r"\.(?!html?$|php$|aspx?$)[a-z0-9]{2,4}$", re.I)
OUTSIDE_MAX = 0.1  # share of an indexed site's goal pages outside its section


def post_roots_of(seeds: list[str]) -> tuple[str, ...]:
    """The post sections the links point into: the path up to and with the
    first post segment (``/blogs/``, ``/en/engineering/``). Sorted."""
    from workgraph.agents.study.siteindex.company_posts import POST_SEGMENT

    out = set()
    for u in seeds:
        segs = [x for x in urllib.parse.urlsplit(u).path.split("/") if x]
        if segs and _FILE.search(segs[-1]):
            continue  # an image or file, not a post (pmem.io/images/posts/x.png)
        for i, x in enumerate(segs[:-1]):  # a post below it, not the section
            if POST_SEGMENT.match(x):
                out.add("/" + "".join(f"{y}/" for y in segs[: i + 1]))
                break
    return tuple(sorted(out))


def _all_under(seeds: list[str], roots: tuple[str, ...]) -> bool:
    """Every link but the home page and files points into ``roots``."""
    from workgraph.agents.study.siteindex.company_blogs import under

    paths = [urllib.parse.urlsplit(u).path for u in seeds]
    paths = [p for p in paths if p.strip("/") and not _FILE.search(p.rstrip("/"))]
    return bool(paths) and all(under(p.rstrip("/") + "/", roots) for p in paths)


def _fits(goal_paths: list[str] | None, roots: tuple[str, ...]) -> bool:
    """No index yet, or at most ``OUTSIDE_MAX`` of its goal pages outside."""
    from workgraph.agents.study.siteindex.company_blogs import under

    if not goal_paths:
        return True
    out = sum(1 for p in goal_paths if not under(p.rstrip("/") + "/", roots))
    return out <= OUTSIDE_MAX * len(goal_paths)


def decide(
    site: dict[str, Any],
    titles: list[str],
    kept: set[str] | frozenset[str] = frozenset(),
    manual: dict[str, Any] | None = None,
    goal_paths: list[str] | None = None,
) -> dict[str, Any]:
    """``{"host", "decision", "why", "roots", "rule"}`` for one site. Order:
    your decision, a site you kept, never-kinds, review rules, ads only,
    company already cut to posts, post section links, keep. ``goal_paths``:
    the paths of an indexed site's goal pages (None: not indexed)."""
    from workgraph.agents.study.siteindex import company_posts, never, review

    host = str(site["host"])
    row = {"host": host, "decision": "keep", "why": "", "roots": [], "rule": ""}
    mine = (manual or {}).get(host)
    if isinstance(mine, dict) and mine.get("decision") in DECISIONS:
        return row | {
            "decision": mine["decision"],
            "why": str(mine.get("why") or "your decision"),
            "roots": [_root(r) for r in mine.get("roots") or []],
            "rule": "manual",
        }
    if host in kept:
        return row | {"why": "you kept it (review-kept.json)", "rule": "kept"}
    if k := never.kind(host):
        return row | {"decision": "drop", "why": never.WHY[k], "rule": f"never:{k}"}
    seeds = [str(u) for u in site.get("seeds") or []]
    key = review.classify(site, titles)
    if key and key not in review.REVIEW_ONLY:
        heads = dict(review.headings())
        return row | {
            "decision": "drop",
            "why": heads.get(key, key),
            "rule": f"review:{key}",
        }
    if ads_only(seeds):
        return row | {"decision": "drop", "rule": "ads",
                      "why": "only ads or sales pages link here"}  # fmt: skip
    if site.get("company_posts") or site.get("blog_for") or site.get("whole") is False:
        return row | {"why": "already read page by page (company posts, chosen pages)",
                      "rule": "scoped"}  # fmt: skip
    roots = () if company_posts.is_blog_host(host) else post_roots_of(seeds)
    if roots and _all_under(seeds, roots) and _fits(goal_paths, roots):
        return row | {"decision": "path", "roots": list(roots), "rule": "posts",
                      "why": "every link points into this post section; the rest "
                      "of the site is left unread"}  # fmt: skip
    return row | {"why": "approved by the goal check on its links", "rule": "goal"}


def review_sites(paths: HubPaths) -> list[dict[str, Any]]:
    """One decision per discovered candidate, with ``indexed`` (it has an
    index) and the link texts it was approved on. Sorted: drop, path, keep."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.siteindex import crawl, signin, sources
    from workgraph.agents.study.siteindex import review as rv

    data = load(paths)
    have = set(store.hosts(paths))
    skip = {h for h, c in signin.choices(paths).items() if c == "skip"}
    found = sources.load(paths)["discovered"]
    by_host = rv.titles_by_host(bookmarks.items(paths))
    kept = rv.kept(paths)
    out = []
    for s in crawl.candidates(paths):
        if s.get("source") != "discovered" or s["host"] in skip:
            continue
        info = found.get(s["host"]) or found.get(str(s.get("moved_from") or "")) or {}
        anchors = [str(a) for a in info.get("anchors") or []]
        indexed = store.folder(paths, s["host"]).name in have
        goal = _goal_paths(paths, s["host"]) if indexed else None
        row = decide(
            s, by_host.get(s["host"], []) + anchors, kept, data["manual"], goal
        )
        row["indexed"] = indexed
        row["anchors"] = anchors[:2]
        row["seeds"] = list(s.get("seeds") or [])[:2]
        out.append(row)
    out += _never_rows(paths, found, have, {r["host"] for r in out})
    order = {"drop": 0, "path": 1, "keep": 2}
    out.sort(key=lambda r: (order[r["decision"]], r["rule"], r["host"]))
    return out


def _goal_paths(paths: HubPaths, host: str) -> list[str]:
    """Paths of the site's searchable goal pages (read only)."""
    import sqlite3

    from workgraph.agents.study.siteindex.score import RELEVANT

    try:
        with store.connect(paths, host, create=False) as con:
            rows = con.execute(
                "SELECT url FROM pages WHERE status='ok' AND content>=? AND dormant=0",
                (RELEVANT,),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []
    return [urllib.parse.urlsplit(r[0]).path for r in rows]


def _never_rows(
    paths: HubPaths, found: dict[str, Any], have: set[str], seen: set[str]
) -> list[dict[str, Any]]:
    """Approved discovered sites and indexes a ``never`` kind leaves out
    (no longer candidates): listed so the review shows every drop."""
    from workgraph.agents.study.siteindex import never

    hosts = {h for h, r in found.items() if (r or {}).get("status") == "approved"}
    out = []
    for h in sorted((hosts | have) - seen):
        if k := never.kind(h):
            out.append({"host": h, "decision": "drop", "why": never.WHY[k],
                        "roots": [], "rule": f"never:{k}", "indexed": h in have,
                        "anchors": list((found.get(h) or {}).get("anchors") or [])[:2],
                        "seeds": []})  # fmt: skip
    return out


def render(rows: list[dict[str, Any]], now: dt.datetime | None = None) -> str:
    stamp = (now or clock.local()).strftime("%Y-%m-%d %H:%M")
    n = {d: sum(1 for r in rows if r["decision"] == d) for d in DECISIONS}
    fresh = sum(1 for r in rows if not r["indexed"])
    lines = [
        f"# Discovered websites reviewed before reading ({stamp})",
        f"# {len(rows)} sites ({fresh} not started): drop {n['drop']}, "
        f"keep path only {n['path']}, keep {n['keep']}.",
        "# Apply: workgraph agents study site triage --apply",
        "# Change one: --drop HOST WHY | --path HOST ROOT | --keep HOST; "
        "undo an apply: --undo DAY",
        "",
    ]
    for d, head in (("drop", "Drop"), ("path", "Keep path only"), ("keep", "Keep")):
        part = [r for r in rows if r["decision"] == d]
        if not part:
            continue
        lines.append(f"## {head} ({len(part)})")
        for r in part:
            where = "indexed" if r["indexed"] else "not started"
            roots = f" {' '.join(r['roots'])}" if r["roots"] else ""
            lines.append(
                f"{r['host']:<40} {where:<11}{roots}  {r['why']} [{r['rule']}]"
            )
        lines.append("")
    return "\n".join(lines)


def write(
    paths: HubPaths, rows: list[dict[str, Any]], now: dt.datetime | None = None
) -> Path:
    p = store.root(paths) / REPORT
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, render(rows, now))
    return p


def set_manual(
    paths: HubPaths,
    host: str,
    decision: str,
    why: str = "",
    roots: list[str] | None = None,
) -> None:
    """Your decision for one host (wins over every rule); ``""`` removes it."""
    data = load(paths)
    host = host.lower().removeprefix("www.")
    if not decision:
        data["manual"].pop(host, None)
    else:
        if decision not in DECISIONS:
            raise ValueError(f"decision is one of {', '.join(DECISIONS)}")
        data["manual"][host] = {"decision": decision, "why": why,
                                "roots": [_root(r) for r in roots or []]}  # fmt: skip
    _save(paths, data)


def apply(
    paths: HubPaths,
    rows: list[dict[str, Any]],
    now: dt.datetime | None = None,
    sweep: bool = True,
) -> dict[str, Any]:
    """Drops -> ``skip`` (indexed pages to the Trash, listed as left out),
    never-kinds swept now, path roots saved for ``restrict``. Logged by day
    for ``undo``. ``sweep`` false: only the given rows change.
    Returns {"skip", "swept", "paths", "dropped_pages"}.
    """
    from workgraph.agents.study.siteindex import discard, signin

    day = (now or clock.local()).strftime("%Y-%m-%d")
    data = load(paths)
    skip = [r["host"] for r in rows
            if r["decision"] == "drop"
            and not r["rule"].startswith("never:")]  # fmt: skip
    new_paths = {
        r["host"]: r["roots"] for r in rows if r["decision"] == "path" and r["roots"]
    }
    log = data["applied"].setdefault(day, {"skip": [], "paths": {}})
    log["skip"] = sorted(set(log.get("skip") or []) | set(skip))
    old_paths = log.get("paths") if isinstance(log.get("paths"), dict) else {}
    for h, roots in new_paths.items():
        old_paths.setdefault(h, data["paths"].get(h))  # what it was before today
        data["paths"][h] = roots
    log["paths"] = old_paths
    _save(paths, data)
    gone = signin.choose_many(paths, skip, "skip") if skip else {}
    # never-kinds (news, trackers, redirects ...)
    swept = discard.sweep(paths) if sweep else {}
    return {"skip": skip, "swept": sorted(swept), "paths": new_paths,
            "dropped_pages": sum(gone.values()) + sum(swept.values())}  # fmt: skip


def undo(paths: HubPaths, day: str) -> dict[str, Any]:
    """Revert one day's apply: skips undone (the sites are read again; their
    old index is in the Trash), path roots back to what they were."""
    from workgraph.agents.study.siteindex import signin

    data = load(paths)
    log = data["applied"].pop(day, None)
    if not isinstance(log, dict):
        return {"skip": [], "paths": []}
    hosts = [h for h in log.get("skip") or [] if signin.choices(paths).get(h) == "skip"]
    if hosts:
        signin.choose_many(paths, hosts, "")
    for h, before in (log.get("paths") or {}).items():
        if before:
            data["paths"][h] = before
        else:
            data["paths"].pop(h, None)
    _save(paths, data)
    return {"skip": hosts, "paths": sorted(log.get("paths") or {})}
