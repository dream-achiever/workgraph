# SPDX-License-Identifier: Apache-2.0
"""A fair check of the website index, one website at a time (§39.4).

``site eval`` (``siteindex_gold``) checks the scorer against the pages you
marked. Those are the pages you happened to notice, so its precision says
little about a whole site: on 2026-12-13 it reported 1.0 on 23 marks while
a random sample of 40 stored pages showed about a third of the "on-goal"
ones were list pages, release notes or another language's variant.

The audit picks pages *at random* instead:

- ``pick`` chooses today's sites (least audited first, then the biggest)
  and ``PER_SITE`` random stored pages of each, the same picks all day
  (seeded by day and host), never a page already marked;
- you mark each one useful or not (``study site audit``); the mark is a
  goal mark with ``via="audit"``: ``site eval`` counts it and the page stays
  in or out as you said, but it teaches the goal no topic. Measuring must
  not change what is measured (ADR-0115);
- ``report`` scores every audited page again *without* its mark (as
  ``site eval`` does) and gives, per website, precision (of the pages the
  index calls on-goal, how many are) and recall (of the good pages, how
  many it finds), each with a 95% range (Wilson). A random sample makes the
  numbers fair for the whole site; the range says how far to trust them.

Read only on the index; writes ``siteindex/audit/<day>.json`` and marks.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import sqlite3
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import goal as gm
from workgraph.agents.study.siteindex import score, store
from workgraph.state import write_text_atomic

PER_SITE = 5  # random pages per site per day
SITES = 10  # sites per day
MIN_PAGES = 20  # a site with fewer stored pages is not audited
VIA = gm.AUDIT
Z = 1.96  # 95% range


def folder(paths: HubPaths) -> Path:
    return store.root(paths) / "audit"


def day_path(paths: HubPaths, day: dt.date) -> Path:
    return folder(paths) / f"{day.isoformat()}.json"


def marks(paths: HubPaths) -> dict[str, dict[str, Any]]:
    got = gm._read(gm.feedback_path(paths)).get("marks") or {}
    return {str(u): dict(r) for u, r in got.items() if isinstance(r, dict)}


def wilson(k: int, n: int) -> tuple[float, float] | None:
    """95% range of a share ``k/n`` (None without data)."""
    if n <= 0:
        return None
    p = k / n
    d = 1 + Z * Z / n
    mid = (p + Z * Z / (2 * n)) / d
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


def _blind(goals: list[gm.Goal]) -> list[gm.Goal]:
    from workgraph.agents.study.siteindex import gold

    return gold._blind(goals)


def _judge(
    con: sqlite3.Connection, goals: list[gm.Goal], url: str, sem: Any = None
) -> dict[str, Any] | None:
    """The page's best goal score now, as the index would give it without
    any mark (None: not a stored page)."""
    from workgraph.agents.study.siteindex import frontier

    row = frontier._row(con, url)
    if not row:
        return None
    b = score.best(frontier._scores(con, goals, row, sem))
    return {
        "url": url,
        "title": str(row.get("title") or "")[:160],
        "score": round(b.content, 3),
        "goal": b.goal,
        "why": list(b.why)[:6],
        "text": " ".join(str(row.get("text") or "").split())[:400],
    }


def _audited_by_host(paths: HubPaths) -> dict[str, int]:
    from workgraph.agents.study.siteindex.coverage import db_host

    out: dict[str, int] = {}
    for url, r in marks(paths).items():
        if r.get("via") == VIA:
            h = db_host(paths, url)
            if h:
                out[h] = out.get(h, 0) + 1
    return out


def _stored(con: sqlite3.Connection) -> list[str]:
    return [
        str(r[0])
        for r in con.execute("SELECT url FROM pages WHERE status='ok' ORDER BY url")
    ]


def pick(
    paths: HubPaths,
    goals: list[gm.Goal],
    day: dt.date,
    sites: int = SITES,
    per_site: int = PER_SITE,
    host: str = "",
    sem: Any = None,
) -> dict[str, Any]:
    """Today's audit: ``per_site`` random unmarked pages of ``sites`` sites
    (or of ``host`` only). Kept in ``audit/<day>.json``; asked again the
    same day it returns the same pages."""
    p = day_path(paths, day)
    if p.is_file() and not host:
        try:
            got = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(got, dict) and got.get("pages") is not None:
                return got
        except (OSError, ValueError):
            pass
    marked = set(marks(paths))
    done = _audited_by_host(paths)
    sizes: dict[str, list[str]] = {}
    for h in [host] if host else store.hosts(paths):
        try:
            with store.connect(paths, h, create=False) as con:
                urls = [u for u in _stored(con) if u not in marked]
        except (OSError, sqlite3.Error):
            continue
        if len(urls) >= (1 if host else MIN_PAGES):
            sizes[h] = urls
    order = sorted(sizes, key=lambda h: (done.get(h, 0), -len(sizes[h]), h))
    blind = _blind(goals)
    pages: list[dict[str, Any]] = []
    for h in order[: (1 if host else sites)]:
        rnd = random.Random(f"{day.isoformat()}:{h}")
        chosen = rnd.sample(sizes[h], min(per_site, len(sizes[h])))
        with store.connect(paths, h, create=False) as con:
            for u in chosen:
                j = _judge(con, blind, u, sem)
                if j:
                    pages.append({"host": h, **j})
    out = {"day": day.isoformat(), "pages": pages}
    if not host:
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, json.dumps(out, indent=1))
    return out


def pending(paths: HubPaths, audit: dict[str, Any]) -> list[dict[str, Any]]:
    """The audit's pages not marked yet."""
    have = marks(paths)
    return [x for x in audit.get("pages") or [] if x["url"] not in have]


def record(paths: HubPaths, page: dict[str, Any], useful: bool) -> None:
    gm.mark(
        paths,
        page["url"],
        "useful" if useful else "not-useful",
        "*",
        str(page.get("title") or ""),
        via=VIA,
    )


def _share(k: int, n: int) -> dict[str, Any]:
    r = wilson(k, n)
    return {
        "value": round(k / n, 3) if n else None,
        "low": round(r[0], 3) if r else None,
        "high": round(r[1], 3) if r else None,
        "n": n,
    }


def report(paths: HubPaths, goals: list[gm.Goal], sem: Any = None) -> dict[str, Any]:
    """Per-site precision and recall over every audited page, scored now
    without its mark, so a scoring change shows at once."""
    from workgraph.agents.study.siteindex.coverage import db_host

    blind = _blind(goals)
    by_host: dict[str, list[tuple[str, bool]]] = {}
    for url, r in sorted(marks(paths).items()):
        if r.get("via") != VIA or r.get("mark") not in ("useful", "not-useful"):
            continue
        h = db_host(paths, url)
        if h:
            by_host.setdefault(h, []).append((url, r["mark"] == "useful"))
    sites: list[dict[str, Any]] = []
    total = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    wrong: list[dict[str, Any]] = []
    for h, items in sorted(by_host.items()):
        c = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
        try:
            with store.connect(paths, h, create=False) as con:
                for url, good in items:
                    j = _judge(con, blind, url, sem)
                    if j is None:
                        continue
                    said = j["score"] >= score.RELEVANT
                    k = ("tp" if said else "fn") if good else ("fp" if said else "tn")
                    c[k] += 1
                    if k in ("fp", "fn"):
                        wrong.append(
                            {"host": h, "url": url, "useful": good, **_brief(j)}
                        )
        except (OSError, sqlite3.Error):
            continue
        for k in c:
            total[k] += c[k]
        sites.append(_row(h, c))
    sites.sort(
        key=lambda s: (s["precision"]["value"] is None, s["precision"]["value"] or 0)
    )
    return {
        "sites": sites,
        "all": _row("all", total),
        "wrong": wrong[:40],
        "goal_ver": gm.version(goals),
    }


def _brief(j: dict[str, Any]) -> dict[str, Any]:
    return {k: j[k] for k in ("title", "score", "goal", "why")}


def _row(host: str, c: dict[str, int]) -> dict[str, Any]:
    return {
        "host": host,
        "audited": sum(c.values()),
        **c,
        "precision": _share(c["tp"], c["tp"] + c["fp"]),
        "recall": _share(c["tp"], c["tp"] + c["fn"]),
    }


def fmt_share(s: dict[str, Any]) -> str:
    if s["value"] is None:
        return "-"
    return f"{s['value']:.0%} ({s['low']:.0%}-{s['high']:.0%}, n={s['n']})"
