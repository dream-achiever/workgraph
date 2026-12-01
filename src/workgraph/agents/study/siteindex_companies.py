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

# brand -> (its own domains, engineering blog URL). Checked live 2026-11-28;
# Medium and some company blogs answer bots with 403 but serve browsers.
BLOGS: dict[str, tuple[tuple[str, ...], str]] = {
    "airbnb": (("airbnb.com",), "https://medium.com/airbnb-engineering"),
    "agoda": (("agoda.com",), "https://medium.com/agoda-engineering"),
    "amazon": (
        ("amazon.com", "amazon.in", "amazon.jobs"),
        "https://www.amazon.science/blog",
    ),
    "atlassian": (("atlassian.com",), "https://www.atlassian.com/blog/development"),
    "booking": (("booking.com",), "https://blog.booking.com/"),
    "browserstack": (("browserstack.com",), "https://www.browserstack.com/blog/"),
    "cloudflare": (("cloudflare.com",), "https://blog.cloudflare.com/"),
    "coinbase": (
        ("coinbase.com",),
        "https://www.coinbase.com/blog/landing/engineering",
    ),
    "cred": (("cred.club",), "https://engineering.cred.club/"),
    "discord": (("discord.com",), "https://discord.com/category/engineering"),
    "doordash": (("doordash.com",), "https://careersatdoordash.com/engineering-blog/"),
    "dropbox": (("dropbox.com",), "https://dropbox.tech/"),
    "expedia": (
        ("expedia.com", "expediagroup.com"),
        "https://medium.com/expedia-group-tech",
    ),
    "facebook": (
        ("facebook.com", "meta.com", "metacareers.com"),
        "https://engineering.fb.com/",
    ),
    "figma": (("figma.com",), "https://www.figma.com/blog/engineering/"),
    "flipkart": (("flipkart.com",), "https://blog.flipkart.tech/"),
    "goldmansachs": (
        ("goldmansachs.com", "gs.com"),
        "https://www.goldmansachs.com/insights/technology",
    ),
    "google": (("google.com", "about.google"), "https://developers.googleblog.com/"),
    "grab": (("grab.com",), "https://engineering.grab.com/"),
    "grammarly": (("grammarly.com",), "https://www.grammarly.com/blog/engineering/"),
    "groww": (("groww.in",), "https://medium.com/groww-engineering"),
    "hotstar": (("hotstar.com",), "https://blog.hotstar.com/"),
    "ibm": (("ibm.com",), "https://research.ibm.com/blog"),
    "linkedin": (("linkedin.com",), "https://www.linkedin.com/blog/engineering"),
    "lyft": (("lyft.com",), "https://eng.lyft.com/"),
    "meesho": (("meesho.com",), "https://medium.com/meesho-tech"),
    "microsoft": (("microsoft.com",), "https://devblogs.microsoft.com/"),
    "myntra": (("myntra.com",), "https://medium.com/myntra-engineering"),
    "netflix": (("netflix.com",), "https://netflixtechblog.com/"),
    "nvidia": (("nvidia.com",), "https://developer.nvidia.com/blog"),
    "oracle": (("oracle.com",), "https://blogs.oracle.com/"),
    "paypal": (("paypal.com",), "https://medium.com/paypal-tech"),
    "phonepe": (("phonepe.com",), "https://tech.phonepe.com/"),
    "pinterest": (("pinterest.com",), "https://medium.com/pinterest-engineering"),
    "rakuten": (("rakuten.com", "rakuten.co.jp"), "https://engineering.rakuten.today/"),
    "razorpay": (("razorpay.com",), "https://engineering.razorpay.com/"),
    "salesforce": (("salesforce.com",), "https://engineering.salesforce.com/"),
    "shopify": (("shopify.com",), "https://shopify.engineering/"),
    "slack": (("slack.com",), "https://slack.engineering/"),
    "spotify": (
        ("spotify.com", "lifeatspotify.com"),
        "https://engineering.atspotify.com/",
    ),
    "stripe": (("stripe.com",), "https://stripe.com/blog/engineering"),
    "thoughtworks": (
        ("thoughtworks.com",),
        "https://www.thoughtworks.com/insights/blog",
    ),
    "twilio": (("twilio.com",), "https://www.twilio.com/en-us/blog/developers"),
    "uber": (("uber.com",), "https://www.uber.com/blog/engineering/"),
    "walmart": (("walmart.com",), "https://medium.com/walmartglobaltech"),
    "zerodha": (("zerodha.com",), "https://zerodha.tech/"),
    "zomato": (("zomato.com",), "https://blog.zomato.com/"),
}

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
# a page about jobs on any site
_CAREER_PATH = re.compile(
    r"/(careers?|jobs?|job-openings|current-openings|open-positions|hiring"
    r"|university(-recruiting)?|internships?|interns|students?|graduates?"
    r"|virtualhiring|early-careers?|careers-at-[a-z-]+)(/|$|\?|\.html?)",
    re.I,
)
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
    return bool(_CAREER_PATH.search(urllib.parse.urlsplit(url).path + "/"))


def jobs_only(seeds: list[str]) -> bool:
    """You bookmarked only job pages of this site (its career section)."""
    return bool(seeds) and all(is_career_page(u) for u in seeds)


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
        return BLOGS[brand][1]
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
        keep = [] if whole_swap else [u for u in seeds if not is_career_page(u)]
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
