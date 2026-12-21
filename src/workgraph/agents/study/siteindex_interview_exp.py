# SPDX-License-Identifier: Apache-2.0
"""Interview experiences from Glassdoor, AmbitionBox, LeetCode Discuss and
Blind (ADR-0077 §39).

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
tried (the archive copy when blocked). Blind (``teamblind.com``) serves
plain HTML: its Interview Experiences topic is read every day, and a post
only when its title names a target company and an interview step (onsite,
phone screen, final round, offer...); salaries, jobs and gossip never.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.study.siteindex_company_blogs import BLOGS, NOT_PRODUCT
from workgraph.agents.study.siteindex_publisher import AI_COMPANIES

AMBITIONBOX = "ambitionbox.com"
GLASSDOOR = ("glassdoor.com", "glassdoor.co.in")
LEETCODE = "leetcode.com"
BLIND = "teamblind.com"
BLIND_TOPIC = "https://www.teamblind.com/topics/Interview-Experiences"
# sites where only interview experiences are read
OWNED = frozenset({AMBITIONBOX, *GLASSDOOR, BLIND})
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
# the name a post title uses for a brand in the company list
ALIASES = {"meta": "facebook"}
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
_BLIND_POST = re.compile(r"^/post/([a-z0-9-]+)-[a-z0-9]{8}/?$", re.I)
# a step of an interview or offer in a Blind post title
_STEP = re.compile(
    r"(^|-)(interviews?|interviewing|onsite|on-site|phone-screen|screening"
    r"|final-round|round-\d|loop|offers?|system-design|coding-round"
    r"|hiring-manager|team-match(ing)?)(-|$)"
)
_GD = re.compile(r"^/Interview/([A-Za-z0-9-]+?)-Interview-(?:Questions|RVW)", re.I)
_LC_POST = re.compile(
    r"^/discuss/(?:post|interview-experience|interview-question)/(\d{3,})/([\w-]*)"
)
_LC_LIST = re.compile(r"^/discuss/topic/interview/([a-z0-9]+)/?$")


# companies of your job leads, for this process (``use_leads``); empty = before
_LEADS: frozenset[str] = frozenset()
LEAD_DAYS = 7  # lead files read, as the board (career.leads.board.EARLIER_DAYS)
# legal suffixes left out of a brand: "Okta, Inc." is okta
_SUFFIX = frozenset({"inc", "llc", "ltd", "limited", "corp", "corporation", "co",
                     "gmbh", "plc", "pvt", "private", "sa", "ag", "bv"})  # fmt: skip


def companies() -> frozenset[str]:
    """Product and AI companies whose interviews are worth reading, plus the
    companies of your job leads once ``use_leads`` ran in this process."""
    return frozenset(
        {b for b in BLOGS if b not in NOT_PRODUCT and b != "googleresearch"}
        | set(AI_COMPANIES)
        | _LEADS
    )


# staffing agencies, job boards and unnamed employers, not product companies
_AGENCY = frozenset(
    {"outsourced", "outsourcing", "staffing", "recruiting", "recruitment",
     "careers", "talent", "stealth", "hiring"}
)  # fmt: skip


def brand(company: str) -> str:
    """A lead's company as a brand slug ("Scale AI, Inc." -> "scale-ai"); ""
    when it is an everyday word or too short to name a company in a title."""
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if w not in _SUFFIX]
    slug = "-".join(words)
    if len(slug.replace("-", "")) < 4 or slug in AMBIGUOUS or _AGENCY & set(words):
        return ""
    from workgraph.agents.study.siteindex_service_cos import SERVICE

    # service companies are never indexed (siteindex_service_cos)
    return "" if slug in SERVICE or slug.replace("-", "") in SERVICE else slug


def lead_companies(paths: HubPaths) -> list[str]:
    """Brands of the companies on your job-leads board (new leads of the last
    ``LEAD_DAYS`` runs) and of the jobs you applied to; [] without leads."""
    try:
        lcfg = feature_hooks.load("career.leads.config")
        from workgraph.agents.hub import career_pipeline as pipeline
        from workgraph.agents.hub.career_store import read_obj

        folder = lcfg.leads_dir(paths)
        files = sorted(folder.glob("????-??-??.json"), reverse=True)[:LEAD_DAYS]
        names: list[str] = []
        for f in files:
            data = read_obj(f)
            new = set(data.get("new_ids") or [])
            names += [str(x.get("company") or "") for x in data.get("leads") or []
                      if x.get("id") in new]  # fmt: skip
        names += [str(j.get("company") or "") for j in pipeline.by_lead(paths).values()
                  if j.get("stage") != "lead"]  # fmt: skip
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        return []
    return [b for b in dict.fromkeys(brand(n) for n in names) if b]


def use_leads(paths: HubPaths) -> frozenset[str]:
    """Read your job leads' companies into ``companies`` for this process
    (the crawl calls it once per run); returns the brands added."""
    global _LEADS
    added = frozenset(lead_companies(paths)) - companies()
    _LEADS = _LEADS | added | frozenset(b.replace("-", "") for b in added)
    return added


def lead_pack(brands: frozenset[str] | set[str]) -> list[tuple[str, bool]]:
    """``pack`` for job-lead brands: their AmbitionBox page and LeetCode
    interview listing (one word brands only: titles name it as one word)."""
    out: list[tuple[str, bool]] = []
    for b in sorted(brands):
        out.append(
            (f"https://www.ambitionbox.com/interviews/{b}-interview-questions", False)
        )
        if "-" not in b:
            out.append((LISTING.format(company=b), False))
    return out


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


def _named(words: list[str]) -> bool:
    """A post title's words name a target company (not an everyday word)."""
    cos = companies()
    return any(ALIASES.get(w, w) in cos and w not in AMBIGUOUS for w in words)


def _blind(path: str) -> bool:
    if path.rstrip("/").lower() == urllib.parse.urlsplit(BLIND_TOPIC).path.lower():
        return True
    m = _BLIND_POST.match(path)
    if not m:
        return False
    slug = m.group(1).lower()
    return _named(slug.split("-")) and bool(_STEP.search(slug)) and not (
        _OFF_ROLE.search(slug))  # fmt: skip


def _leetcode(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    if m := _LC_LIST.match(p.path):
        return m.group(1) in companies()
    m = _LC_POST.match(p.path)
    if not m:
        return False
    words = [w for w in m.group(2).lower().split("-") if w]
    return _named(words) and not _OFF_ROLE.search("-".join(words))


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
    if host == BLIND:
        return _blind(path)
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
            if h.removeprefix("www.") == BLIND:  # new experiences daily
                seeds = list(dict.fromkeys([*(s.get("seeds") or []), BLIND_TOPIC]))
                s = s | {"seeds": seeds, "daily_urls": [BLIND_TOPIC]}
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
