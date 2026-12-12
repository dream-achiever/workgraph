# SPDX-License-Identifier: Apache-2.0
"""A product or AI company's website gives only its engineering posts
(ADR-0077 §39).

A company website (``arize.com``, ``baseten.co``, ``ai.meta.com``,
``aws.amazon.com``) is mostly product, pricing, docs and news. What helps
the study goal is what its engineers wrote: the blog, engineering and
research posts. ``restrict`` turns such a site into page by page: only your
bookmarked pages under a post section (``/blog``, ``/engineering``,
``/research`` ...), the pages a seed pack names, or ``/blog`` when nothing
else is left. ``goal_only`` makes the crawl queue a post only when it scores
for a goal, so a big company blog costs little.

Left as they are: engineering blog hosts (``engineering.fb.com``,
``netflixtechblog.com``), code hosts whose pages are other people's
(``github.com``), sites a seed pack names alone, and any host you map in
``company-blogs.json`` (``""`` keeps the whole site).
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from typing import Any

from workgraph.agents.study import siteindex_companies as companies
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_company_blogs import BLOGS, NOT_PRODUCT
from workgraph.agents.study.siteindex_publisher import AI_COMPANIES
from workgraph.agents.study.siteindex_seedpacks import PACKS

# AI companies whose own site is not a known blog brand yet
MORE_AI = frozenset(
    {
        "allenai", "arize", "artificialanalysis", "baseten", "fireworks",
        "lambdalabs", "lightning", "octoai", "ollama", "openrouter",
        "predibase", "unstructured", "vllm", "writer", "zilliz",
    }
)  # fmt: skip
# whose pages are other people's work, not the company's product
PLATFORMS = frozenset(
    {"github.com", "gist.github.com", "gitlab.com", "bitbucket.org", "medium.com"}
)
# a path segment that holds posts written by the company's engineers (not
# "learn"/"docs": product training; not "tech"/"articles": forums, marketing)
POST_SEGMENT = re.compile(
    r"^(blogs?|engineering(-blog)?|eng|tech-?blog|research|posts?"
    r"|codeascraft|builders-library)$",
    re.I,
)
_BLOG_LABEL = re.compile(r"(^|[.-])(blog|blogs|engineering|eng|tech|techblog)([.-]|$)")
MIN_BUDGET = 300
# seed packs that are engineering blogs: read for goal posts only
BLOG_PACKS = frozenset({"eng-blogs", "engineer-blogs"})


def _blog_hosts() -> frozenset[str]:
    return frozenset(
        urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
        for _, url in BLOGS.values()
    )


def _pack_urls() -> list[str]:
    return [_key(u) for rows in PACKS.values() for u, _ in rows]


def _key(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")


def is_blog_host(host: str) -> bool:
    h = host.lower().removeprefix("www.")
    return h in _blog_hosts() or bool(_BLOG_LABEL.search(h.rsplit(".", 1)[0]))


def _ai_brand(host: str) -> str:
    from workgraph.agents.study.siteindex_alive import base

    b = base(host)
    name, _, tld = b.partition(".")
    for word in (name, name + tld.replace(".", "")):
        if word in AI_COMPANIES or word in MORE_AI:
            return word
    return ""


def is_company_site(host: str) -> bool:
    """A product or AI company's own website (any subdomain but its blog)."""
    h = host.lower().removeprefix("www.")
    if h in PLATFORMS or is_blog_host(h):
        return False
    brand = companies.brand_of(h)
    if brand and brand not in NOT_PRODUCT:
        return True
    return bool(_ai_brand(h))


def is_post(url: str) -> bool:
    """A page under a post section (``/blog/...``, ``/en/engineering``)."""
    segs = [s for s in urllib.parse.urlsplit(url).path.split("/") if s]
    return any(POST_SEGMENT.match(s) for s in segs)


def _in_pack(url: str, packs: list[str]) -> bool:
    k = _key(url)
    return any(k == p or k.startswith(p + "/") for p in packs)


def restrict(
    sites: list[dict[str, Any]], mine: dict[str, str] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """(sites with company websites cut to their posts, hosts changed or
    dropped). A company site with no post left goes, unless it is an AI
    company's main site with no known blog: then ``/blog`` is tried."""
    from workgraph.agents.study.siteindex_alive import base

    mine = mine or {}
    packs = _pack_urls()
    out: list[dict[str, Any]] = []
    changed: list[str] = []
    for s in sites:
        h = s["host"]
        if h in mine:
            out.append(s)
            continue
        if not is_company_site(h):
            # an engineering blog (a company's or an engineer's own) that a
            # seed pack brings: only the posts that fit a goal are read
            blog = is_blog_host(h) or bool(set(s.get("packs") or ()) & BLOG_PACKS)
            out.append(s | {"goal_only": True} if blog and s.get("packs") else s)
            continue
        if s.get("packs") and not s.get("bookmarks") and not s.get("whole", True):
            out.append(s | {"goal_only": True})  # a pack chose these pages
            continue
        seeds = list(s.get("seeds") or [])
        keep = [u for u in seeds if is_post(u) or _in_pack(u, packs)]
        if not keep:
            bare = h.removeprefix("www.")
            if companies.brand_of(h) or bare != base(bare):
                changed.append(h)  # its blog is indexed already, or a subdomain
                continue
            keep = [f"https://{h}/blog"]
        new = s | {
            "seeds": keep,
            "whole": False,
            "goal_only": True,
            "budget": max(int(s.get("budget") or 0), MIN_BUDGET),
            "company_posts": True,
        }
        if new["seeds"] != seeds or s.get("whole", True):
            changed.append(h)
        out.append(new)
    return out, changed


def drop(con: sqlite3.Connection, url: str, day: str) -> None:
    """One page out of search: ``offscope``, no search text, no graph nodes,
    no goal scores (the row stays, so it is not read again for nothing)."""
    store.mark(con, url, "offscope", day)
    store.clear_derived(con, url)
    con.execute("DELETE FROM page_goal WHERE url=?", (url,))


def prune(con: sqlite3.Connection, in_scope: Any, day: str) -> int:
    """Take pages outside the post sections out of search: status
    ``offscope`` (the row stays, so they are not read again), no search
    text, no graph nodes, no goal scores, out of the queue. Returns how many."""
    urls = [
        r[0]
        for r in con.execute("SELECT url FROM pages WHERE status != 'offscope'")
        if not in_scope(r[0])
    ]
    for u in urls:
        drop(con, u, day)
    for (u,) in con.execute("SELECT url FROM queue").fetchall():
        if not in_scope(u):
            store.done(con, u)
    return len(urls)
