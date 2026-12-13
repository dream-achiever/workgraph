# SPDX-License-Identifier: Apache-2.0
"""Company and career websites become the company's engineering blog
(ADR-0077 §39).

A bookmarked tech company's own website (``uber.com``, ``about.meta.com``)
or its career website (``flipkartcareers.com``, ``grab.careers``,
``campus-wipro.icims.com``) holds marketing and job ads, not study material.
The company's engineering blog does. ``apply`` swaps such a site for the
blog, merging with the blog when you bookmarked it too:

- a blog on its own host (``netflixtechblog.com``) is indexed as a whole site;
- a blog under a path (``uber.com/blog/engineering``, ``medium.com/x-tech``)
  is indexed page by page: only that path and the pages under it;
- a career website of a company without a known blog leaves the list.

Your own choices win: ``company-blogs.json`` in the site index folder maps a
host to a blog URL, or to ``""`` to keep the site as it is.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_company_blogs import BLOGS

# subdomains of a company site that are about the company, not its product
_CORPORATE = re.compile(
    r"^(about|investors?|ir|corporate|corp|newsroom|news|press|careers?|jobs|"
    r"campus|[a-z]*campus|recruit(ing|ment)?|hiring|life|lifeat[a-z]*)\."
)
# job platforms that host one company's career pages on a subdomain
_ATS = (
    "icims.com", "myworkdayjobs.com", "recruitee.com", "taleo.net",
    "hire.trakstar.com", "jobsoid.com", "openings.co", "jobijoba.io",
    "greenhouse.io", "lever.co", "successfactors.com", "avature.net",
    "brassring.com", "smartrecruiters.com", "workable.com", "ashbyhq.com",
    "zohorecruit.com", "zohorecruit.eu", "zohorecruit.in", "keka.com",
    "darwinbox.in", "freshteam.com", "skillate.com", "hirexp.com",
)  # fmt: skip
# the first label of a career website: careers-x, xcareers, careersatx,
# workingatx, xcampus, recruitment (not careerfoundry.com, a school)
_CAREER_LABEL = re.compile(
    r"^(careers?|jobs)(-|$)|.careers?$|^(careers?at|workingat|lifeat)"
    r"|-workingat|^campus-|^recruit(ing|ment)?$"
)
# a page about jobs on any site; ``h1b``: visa salary filings by city or
# employer (levels.fyi/h1b/..., h1bdata.info), job-market tables, not study
# material: their retries led the queue, met a bot check and stopped every
# levels.fyi run before its blog posts (2026-12-12)
_CAREER_PATH = re.compile(
    r"/(careers?|jobs?|job-openings|current-openings|open-positions|hiring"
    r"|university(-recruiting)?|internships?|interns|students?|graduates?"
    r"|virtualhiring|early-careers?|careers-at-[a-z-]+|h-?1b"
    # a job post or job board by any name (``/positions/123``, ``/vacancies``)
    r"|positions|vacanc(?:y|ies)|openings|job-?(?:posts?|postings?|listings?"
    r"|boards?|search|details?)|join-us|work-with-us)(/|$|\?|\.html?)",
    re.I,
)
# a blog's topic page about careers or hiring (``/tag/hiring``) lists
# articles, not job openings
_TOPIC = re.compile(r"/(tags?|tagged|category|categories|topics?)/[^/]+/?$", re.I)
_ATS_NOT_JOBS = ("www.", "blog.", "resources.", "help.", "support.", "docs.")


def is_career(host: str) -> bool:
    """A website that only lists one company's jobs (a job platform's own
    site, ``greenhouse.io`` or ``resources.workable.com``, is not one)."""
    h = host.lower().removeprefix("www.")
    if any(h.endswith("." + a) for a in _ATS):
        return not h.startswith(_ATS_NOT_JOBS)
    if h.endswith((".careers", ".jobs")):
        return True
    return bool(_CAREER_LABEL.search(h.split(".")[0]))


def is_career_page(url: str) -> bool:
    """A job opening, job post, job board or career section on any site."""
    path = urllib.parse.urlsplit(url).path
    return bool(_CAREER_PATH.search(path + "/")) and not _TOPIC.search(path)


def job_host(host: str) -> bool:
    """A company's career website or its job-platform board: every page on
    it is about jobs (``careers.google.com/teams/ai``,
    ``jobs.lever.co/acme/3f2a...``). Its blog subdomain is not one."""
    h = host.lower().split(":")[0].removeprefix("www.")
    return is_career(h) and not h.startswith(_ATS_NOT_JOBS)


def job_page(url: str) -> bool:
    """A job opening, job post or career page (any page of a career website,
    an interview page in a careers section too): never indexed or searched,
    even when you bookmarked it. An interview experience on Glassdoor,
    AmbitionBox or LeetCode is not one."""
    from workgraph.agents.study import siteindex_interview_exp as interview

    host = urllib.parse.urlsplit(url).netloc
    return (is_career_page(url) or job_host(host)) and not interview.in_scope(url)


def jobs_only(seeds: list[str]) -> bool:
    """You bookmarked only job pages of this site (its career section)."""
    return bool(seeds) and all(job_page(u) for u in seeds)


def brand_of(host: str) -> str:
    """The company in ``BLOGS`` a host belongs to ("" when none)."""
    h = host.lower().removeprefix("www.")
    for brand, (domains, _) in BLOGS.items():
        if any(h == d or h.endswith("." + d) for d in domains):
            return brand
    if is_career(h):
        for brand in BLOGS:
            if len(brand) >= 4 and brand in h:
                return brand
    return ""


def readable_blog(brand: str) -> str:
    """The brand's engineering blog URL; "" when it sits on a career website
    (``careersatdoordash.com/engineering-blog``): every page there is a job
    page, never read."""
    url = BLOGS[brand][1]
    return "" if job_host(urllib.parse.urlsplit(url).netloc) else url


def _is_company_site(host: str, brand: str) -> bool:
    """The company's own website or a corporate subdomain of it, not a
    product or docs subdomain (``developers.google.com`` stays)."""
    h = host.lower().removeprefix("www.")
    domains = BLOGS[brand][0]
    return h in domains or (
        bool(_CORPORATE.match(h)) and any(h.endswith("." + d) for d in domains)
    )


def overrides_path(paths: HubPaths) -> Any:
    return store.root(paths) / "company-blogs.json"


def overrides(paths: HubPaths) -> dict[str, str]:
    try:
        data = json.loads(overrides_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).lower().removeprefix("www."): str(v) for k, v in data.items()}


def blog_for(host: str, mine: dict[str, str] | None = None) -> str | None:
    """The blog URL that replaces ``host``; "" drops it (a career website
    with no known blog); None keeps it."""
    h = host.lower().removeprefix("www.")
    mine = mine or {}
    if h in mine:
        return mine[h] or None
    brand = brand_of(h)
    if brand and (is_career(h) or _is_company_site(h, brand)):
        return readable_blog(brand)
    if is_career(h):
        return ""
    return None


def _site_for(url: str, old: dict[str, Any]) -> dict[str, Any]:
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    whole = p.path.strip("/") == ""
    return old | {
        "host": host,
        "url": f"{p.scheme}://{p.netloc}/",
        "seeds": [] if whole else [url],
        "whole": whole,
        "budget": max(int(old.get("budget", 0)), 300),
        "blog_for": [old["host"]],
    }


def apply(
    sites: list[dict[str, Any]], mine: dict[str, str] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """(sites with company/career sites swapped for blogs, hosts dropped).
    The pages you bookmarked on a company site that are not about jobs stay
    (page by page); its home page and career pages give way to the blog."""
    pieces: list[dict[str, Any]] = []
    dropped: list[str] = []
    for s in sites:
        if s.get("packs") and not s.get("bookmarks"):
            pieces.append(s)  # a seed pack chose these pages for what they teach
            continue
        blog = blog_for(s["host"], mine)
        seeds = s.get("seeds") or []
        if blog is None and s["host"] not in (mine or {}) and jobs_only(seeds):
            blog = ""  # every page you bookmarked there is about jobs
        if blog is None:
            pieces.append(s)
            continue
        # a career site with a blog is replaced whole; elsewhere the pages you
        # bookmarked that are not about jobs stay (LinkedIn Learning, a blog
        # post on dayone.careers)
        whole_swap = bool(blog) and is_career(s["host"])
        keep = [] if whole_swap else [u for u in seeds if not job_page(u)]
        if keep:
            pieces.append(
                s | {"seeds": keep, "whole": False, "budget": len(keep) * 6 + 20,
                     "origin": s["host"]}
            )  # fmt: skip
        if blog:
            pieces.append(_site_for(blog, s) | {"origin": s["host"]})
        elif not keep:
            dropped.append(s["host"])
    by: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for s in pieces:
        h = s["host"]
        if h not in by:
            by[h] = dict(s)
            order.append(h)
            continue
        m = by[h]
        m["seeds"] = list(dict.fromkeys([*m["seeds"], *s["seeds"]]))
        m["budget"] = max(m.get("budget", 0), s.get("budget", 0))
        if s.get("blog_for"):
            got = [*m.get("blog_for", []), *s["blog_for"]]
            m["blog_for"] = list(dict.fromkeys(got))
            m["whole"] = m.get("whole", True) and s.get("whole", True)
        if s.get("origin") and s.get("origin") == m.get("origin"):
            continue  # two pieces of one bookmarked site: count it once
        m["bookmarks"] += s["bookmarks"]
        m["home"] = m["home"] or s["home"]
        m["priority"] = max(m["priority"], s["priority"])
        m["score"] = m.get("score", 0) + s.get("score", 0)
    out = [by[h] for h in order]
    for m in out:
        m.pop("origin", None)
    out.sort(key=lambda s: (-s.get("score", 0), s["host"]))
    return out, dropped
