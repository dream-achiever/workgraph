# SPDX-License-Identifier: Apache-2.0
"""Page families a site's own server always fails (ADR-0077 §39).

An HTTP 5xx is stored as ``network`` and retried after 1, 7 and 30 days
(``siteindex_outage.retry_failed``). That is right for one page, but a site
can fail a whole family of addresses while the rest of it reads fine:
bugfree.ai answers 500 for every ``/practice/leetcode/lc_<n>`` and
``/practice/<area>/<problem>/solutions`` page, and each run found new
ones, so 35 pages a run (89 in all) were fetched only to fail (2026-12-17).

``learn`` names such a family by its *shape* (first path segment, number of
segments, last segment) when, on one site:

- at least ``MIN_PAGES`` pages of the shape failed with ``network``,
- on at least ``MIN_DAYS`` different days (one outage is not a family),
- no page of the shape was ever read, and
- the site read another page on one of those days (the server answered).

The shape is kept in the site's meta ``broken_shapes`` for ``KEEP_DAYS``;
its failed pages are given up (``gaveup``: a goal page still comes back
monthly, ``retry_failed``) and its queued pages leave the queue. While the
shape is kept, ``blocks`` stops the crawl from queueing new pages of it.
After ``KEEP_DAYS`` it is forgotten and learned again only if it still
fails, so a fixed server is read again. A blog's ``/blog/<slug>`` never
forms a family: each post has its own last segment.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
import urllib.parse
from collections import defaultdict
from typing import Any

from workgraph.agents.study import siteindex_store as store

META = "broken_shapes"
MIN_PAGES = 5
MIN_DAYS = 2
KEEP_DAYS = 30
_DIGITS = re.compile(r"\d+")


def shape(url: str) -> str:
    """``first/<n>/last`` of the address path, digit runs as ``#``
    (``/practice/leetcode/lc_359`` -> ``practice/3/lc_#``); '' for a page
    with under 3 segments (too broad to call a family)."""
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return ""
    parts = [_DIGITS.sub("#", p) for p in path.split("/") if p]
    if len(parts) < 3:
        return ""
    return f"{parts[0]}/{len(parts)}/{parts[-1]}"


def label(key: str) -> str:
    """``practice/5/solutions`` -> ``/practice/*/*/*/solutions``."""
    first, n, last = [*key.split("/"), "", "", ""][:3]
    try:
        mid = "/*" * max(0, int(n) - 2)
    except ValueError:
        mid = "/*"
    return f"/{first}{mid}/{last}"


def kept(con: sqlite3.Connection, today: dt.date) -> set[str]:
    """The site's broken shapes learned in the last ``KEEP_DAYS``."""
    return kept_from(store.get_meta(con, META) or {}, today)


def blocks(shapes: set[str], url: str) -> bool:
    """True when ``url`` belongs to a kept broken family."""
    return bool(shapes) and shape(url) in shapes


def learn(con: sqlite3.Connection, today: dt.date) -> dict[str, Any]:
    """Find new broken families on one site, give up their failed pages and
    drop their queued ones. Returns ``{"shapes": {shape: pages}, "gaveup":
    n, "dequeued": n}``."""
    fails: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for url, fetched in con.execute(
        "SELECT url, coalesce(fetched, '') FROM pages "
        "WHERE status='network' AND bookmarked=0"
    ):
        if key := shape(str(url)):
            fails[key].append((str(url), str(fetched)[:10]))
    out: dict[str, Any] = {"shapes": {}, "gaveup": 0, "dequeued": 0}
    if not fails:
        return out
    days_ok = {
        str(r[0])[:10]
        for r in con.execute(
            "SELECT DISTINCT substr(fetched, 1, 10) FROM pages "
            "WHERE status='ok' AND coalesce(fetched, '') != ''"
        )
    }
    ok_shapes = {
        shape(str(r[0])) for r in con.execute("SELECT url FROM pages WHERE status='ok'")
    }
    have = dict(store.get_meta(con, META) or {})
    old = kept(con, today)
    for key, rows in fails.items():
        days = {d for _, d in rows if d}
        if (
            key in ok_shapes
            or len(rows) < MIN_PAGES
            or len(days) < MIN_DAYS
            or not (days & days_ok)
        ):
            continue
        urls = [u for u, _ in rows]
        for i in range(0, len(urls), 500):
            part = urls[i : i + 500]
            marks = ",".join("?" * len(part))
            out["gaveup"] += con.execute(
                f"UPDATE pages SET status='gaveup' WHERE url IN ({marks})", part
            ).rowcount
        if key not in old:
            out["shapes"][key] = len(rows)
        have[key] = {"day": today.isoformat(), "pages": len(rows)}
    shapes = kept_from(have, today)
    if shapes:
        queued = [str(r[0]) for r in con.execute("SELECT url FROM queue")]
        gone = [u for u in queued if blocks(shapes, u)]
        for i in range(0, len(gone), 500):
            part = gone[i : i + 500]
            marks = ",".join("?" * len(part))
            out["dequeued"] += con.execute(
                f"DELETE FROM queue WHERE url IN ({marks})", part
            ).rowcount
    if have != (store.get_meta(con, META) or {}):
        store.set_meta(con, META, have)
    con.commit()
    return out


def kept_from(data: dict[str, Any], today: dt.date) -> set[str]:
    out = set()
    for key, info in data.items():
        try:
            day = dt.date.fromisoformat(str((info or {}).get("day", ""))[:10])
        except ValueError:
            continue
        if (today - day).days < KEEP_DAYS:
            out.add(str(key))
    return out
