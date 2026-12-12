# SPDX-License-Identifier: Apache-2.0
"""Interview experiences from Glassdoor, AmbitionBox and LeetCode Discuss
(ADR-0077 §39).

These sites are mostly job ads, salaries and reviews; what helps the study
goal is how engineers at product and AI companies were interviewed. Only
those pages are read:

- **company**: a product/AI company with an engineering blog
  (``siteindex_company_blogs.BLOGS``, not ``NOT_PRODUCT``) or an AI company
  (``siteindex_publisher.AI_COMPANIES``);
- **role**: an engineering role (software, backend, SDE, ML/AI, data,
  platform ...), never support, sales, HR, QA or front-end roles;
- **goal**: a page read that does not score for any goal is taken out of
  search (``drop_off_goal``), so only experiences that fit the goal stay.

AmbitionBox serves its company and role pages as plain HTML. LeetCode
Discuss is a script app: ``LISTING`` is a workgraph page that
``bookmarks_readers.leetcode`` answers from LeetCode's public API (latest
posts tagged ``interview`` that name the company). Glassdoor answers bots
with a check page, so only your bookmarked Glassdoor interview pages are
tried (the archive copy when blocked).
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from typing import Any

from workgraph.agents.study.siteindex_company_blogs import BLOGS, NOT_PRODUCT
from workgraph.agents.study.siteindex_publisher import AI_COMPANIES

AMBITIONBOX = "ambitionbox.com"
GLASSDOOR = ("glassdoor.com", "glassdoor.co.in")
LEETCODE = "leetcode.com"
# sites where only interview experiences are read
OWNED = frozenset({AMBITIONBOX, *GLASSDOOR})
LISTING = "https://leetcode.com/discuss/topic/interview/{company}/"
BUDGET = 600
# a brand's AmbitionBox company slug when it differs (checked live 2026-12-12)
AMBITIONBOX_SLUG = {
    "cockroachlabs": "cockroach-labs",
    "hotstar": "jiohotstar",
    "microsoft": "microsoft-corporation",
    "zomato": "eternal",
}
# brands with no AmbitionBox page (404 on 2026-12-12) or none of their own
NO_AMBITIONBOX = frozenset(
    {"anthropic", "booking", "grab", "heroku", "googleresearch", "line"}
)
# brand names that are everyday words in a LeetCode post title
AMBIGUOUS = frozenset(
    {"booking", "line", "square", "notion", "modal", "runway", "grab", "cred",
     "discord", "slack", "temporal", "writer", "sentry", "groww"}
)  # fmt: skip
_ENGINEERING = re.compile(
    r"(^|-)(software|sde\d*|swe|developer|engineer(ing)?|backend|back-end"
    r"|full-?stack|ml|machine-learning|ai|data-scientist|data-engineer|platform"
    r"|sre|site-reliability|devops|infrastructure|architect|applied-scientist"
    r"|research-scientist|research-engineer|mts|member-of-technical-staff"
    r"|programmer|technical)(-|$)"
)
_OFF_ROLE = re.compile(
    r"(^|-)(front-?end|ui|ux|qa|tester|test|testing|support|sales|hr|customer"
    r"|care|data-entry|operator|marketing|recruiter|recruitment|accountant"
    r"|finance|content|designer|seller|delivery|warehouse|fulfil+ment|picker"
    r"|executive|telecaller|business)(-|$)"
)
_AB = re.compile(r"^/interviews/([a-z0-9-]+)-interview-questions(?:/([a-z0-9-]+))?/?$")
_GD = re.compile(r"^/Interview/([A-Za-z0-9-]+?)-Interview-(?:Questions|RVW)", re.I)
_LC_POST = re.compile(
    r"^/discuss/(?:post|interview-experience|interview-question)/(\d{3,})/([\w-]*)"
)
_LC_LIST = re.compile(r"^/discuss/topic/interview/([a-z0-9]+)/?$")


def companies() -> frozenset[str]:
    """Product and AI companies whose interviews are worth reading."""
    return frozenset(
        {b for b in BLOGS if b not in NOT_PRODUCT and b != "googleresearch"}
        | set(AI_COMPANIES)
    )


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def owns(host: str) -> bool:
    """A site read only for its interview experiences."""
    return host.lower().removeprefix("www.") in OWNED


def _brand_in(words: list[str]) -> bool:
    slugs = {AMBITIONBOX_SLUG.get(b, b) for b in companies()}
    name = "-".join(words)
    return any(name == s or name.startswith(s + "-") for s in slugs) or any(
        w in companies() for w in words[:1]
    )


def _role_ok(role: str) -> bool:
    role = role.lower()
    return not _OFF_ROLE.search(role) and bool(_ENGINEERING.search(role))


def _ambitionbox(path: str) -> bool:
    m = _AB.match(path)
    if not m:
        return False
    company, role = m.group(1), m.group(2)
    if not _brand_in(company.split("-")):
        return False
    return role is None or _role_ok(role)  # the company page lists the roles


def _glassdoor(path: str) -> bool:
    m = _GD.match(path)
    if not m:
        return False
    words = m.group(1).lower().split("-")
    if not _brand_in(words):
        return False
    rest = "-".join(words[1:])
    return not rest or not _OFF_ROLE.search(rest)


def _leetcode(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    if m := _LC_LIST.match(p.path):
        return m.group(1) in companies()
    m = _LC_POST.match(p.path)
    if not m:
        return False
    words = [w for w in m.group(2).lower().split("-") if w]
    named = {w for w in words if w in companies() and w not in AMBIGUOUS}
    return bool(named) and not _OFF_ROLE.search("-".join(words))


def in_scope(url: str) -> bool:
    """An interview experience (or its company listing) at a target company
    for an engineering role, on a site this module reads."""
    host = _host(url)
    path = urllib.parse.urlsplit(url).path
    if host == AMBITIONBOX:
        return _ambitionbox(path)
    if host in GLASSDOOR:
        return _glassdoor(path)
    if host == LEETCODE:
        return _leetcode(url)
    return False


def pack() -> list[tuple[str, bool]]:
    """Seed pack: every target company's AmbitionBox page and LeetCode
    interview listing. Glassdoor needs an employer id and blocks bots: none."""
    out: list[tuple[str, bool]] = []
    for b in sorted(companies()):
        if b in BLOGS and b not in NO_AMBITIONBOX:
            slug = AMBITIONBOX_SLUG.get(b, b)
            out.append(
                (f"https://www.ambitionbox.com/interviews/{slug}-interview-questions",
                 False)
            )  # fmt: skip
        if b not in AMBIGUOUS:
            out.append((LISTING.format(company=b), False))
    return out


def apply(sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Interview sites read page by page, interview pages only; LeetCode's
    listings are read again every day (new experiences)."""
    out = []
    for s in sites:
        h = s["host"]
        if owns(h):
            s = s | {
                "whole": False,
                "interview": True,
                "budget": max(int(s.get("budget") or 0), BUDGET),
            }
        elif h == LEETCODE:
            daily = [u for u in s.get("seeds") or [] if _LC_LIST.match(
                urllib.parse.urlsplit(u).path)]  # fmt: skip
            if daily:
                s = s | {"daily_urls": daily, "interview": True}
        out.append(s)
    return out


def drop_off_goal(con: sqlite3.Connection, url: str, relevant: float, day: str) -> bool:
    """Take an interview page that fits no goal out of search (the row stays
    as ``offscope``, so it is not read again until it changes)."""
    if not in_scope(url):
        return False
    row = con.execute("SELECT content, hub FROM pages WHERE url=?", (url,)).fetchone()
    if row is None or max(row[0] or 0, row[1] or 0) >= relevant:
        return False
    from workgraph.agents.study import siteindex_company_posts as cposts

    cposts.drop(con, url, day)
    return True
