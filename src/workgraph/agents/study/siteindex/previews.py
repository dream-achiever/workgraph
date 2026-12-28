# SPDX-License-Identifier: Apache-2.0
"""Goal pages the site never shows in full (2026-12-26, invariant I4).

The goal audit (``pageaudit``) reads a page again when only its paywall
preview or the site's error page was stored. After ``MAX_TRIES`` re-reads
that gave the same, the page was listed as "still wrong" but stayed indexed
as a goal page: paid previews and a "404 Page Not Found" answered searches
and the daily pack. Such a page now scores no content, so it leaves the index
like any page that fits no goal; its row and its tries are kept. A later read
that brings the whole page (you signed in, the link was repaired) is no
longer a preview, so the next scoring puts it back.

A long preview that ends with the site's "for paid subscribers" line needs no
re-read to be known (``paid_end``): ``promo.paid_why`` sees short teasers only,
so two of them (4,880 and 30,763 characters) became goal pages (2026-12-28).
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

WHY = "only a preview or an error page after every re-read"
WHY_PAID = "paid content: the text stops at a paid subscribers' wall"

_PAID_END = re.compile(
    r"\bthis (?:post|article|story) is for paid (?:subscribers|members)\b", re.I
)
END_CHARS = 400  # the line, its buttons and a "Previous / Next"


def paid_end(text: str) -> bool:
    """The text stops at a paid subscribers' wall, however long it is."""
    return bool(_PAID_END.search(text.rstrip()[-END_CHARS:]))


def unreadable(title: str, text: str) -> bool:
    """The stored copy is a paywall or sign-in preview, or an error page."""
    from workgraph.agents.study.siteindex import pageaudit

    return pageaudit.error_page(title, text) or pageaudit.walled(text)


def _tries(entry: Any) -> int:
    return int(entry.get("tries", 0) or 0) if isinstance(entry, dict) else 0


def given_up(con: sqlite3.Connection, url: str, title: str, text: str) -> bool:
    """``unreadable`` and read again ``pageaudit.MAX_TRIES`` times already."""
    from workgraph.agents.study.siteindex import pageaudit, store

    if not unreadable(title, text):  # cheap: most pages end here
        return False
    tried = store.get_meta(con, pageaudit.META) or {}
    return _tries(tried.get(url)) >= pageaudit.MAX_TRIES


def cap(con: sqlite3.Connection, row: dict[str, Any], scores: dict[str, Any]) -> None:
    """No content score for a page :func:`given_up` or cut at a paid wall
    (:func:`paid_end`); your own mark wins."""
    url, title = str(row.get("url") or ""), str(row.get("title") or "")
    text = str(row.get("text") or "")
    paid = paid_end(text)
    if not url or not (paid or given_up(con, url, title, text)):
        return
    for s in scores.values():
        if not any(w.startswith("marked") for w in s.why):
            s.content = 0.0
            s.why.append(WHY_PAID if paid else WHY)


def settle(
    con: sqlite3.Connection, old: dict[str, Any], new: dict[str, Any]
) -> list[str]:
    """After an audit: take the pages given up out of the goal pages now, and
    keep the tries of those taken out before (``new`` is what the audit
    saves; without them each would start again at 0). Returns the URLs taken
    out."""
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import pageaudit, score

    for url, e in old.items():
        if url not in new and _tries(e) >= pageaudit.MAX_TRIES and _out(con, url):
            new[url] = e
    out = []
    for url, e in new.items():
        if _tries(e) < pageaudit.MAX_TRIES:
            continue
        r = con.execute(
            "SELECT coalesce(title, ''), coalesce(text, '') FROM pages "
            "WHERE url=? AND status='ok' AND content>=?",
            (url, score.RELEVANT),
        ).fetchone()
        if r is None or not unreadable(r[0], r[1]) or _marked(con, url):
            continue
        con.execute("UPDATE page_goal SET content=0 WHERE url=?", (url,))
        con.execute(
            "UPDATE pages SET content=0, dormant=(coalesce(hub, 0)<?) WHERE url=?",
            (score.RELEVANT, url),
        )
        if gidx.settle(con, url) or _out(con, url):
            out.append(url)
    return out


def _out(con: sqlite3.Connection, url: str) -> bool:
    """Taken out before: read, no content score, still a preview."""
    r = con.execute(
        "SELECT coalesce(title, ''), coalesce(text, '') FROM pages "
        "WHERE url=? AND status='ok' AND coalesce(content, 0)<=0",
        (url,),
    ).fetchone()
    return r is not None and unreadable(r[0], r[1])


def _marked(con: sqlite3.Connection, url: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM page_goal WHERE url=? AND why LIKE '%\"marked%' LIMIT 1",
            (url,),
        ).fetchone()
    )
