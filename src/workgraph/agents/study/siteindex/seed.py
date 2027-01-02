# SPDX-License-Identifier: Apache-2.0
"""Which sites and pages the crawl reads next: candidates, per-site budgets, seeds
from sitemaps, site APIs and web archives, and refresh targets.

Split out of :mod:`workgraph.agents.study.siteindex_crawl` (ADR-0105), which
imports these names back, so its old names keep working."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.siteindex import bookmark_rank as bmrank
from workgraph.agents.study.siteindex import companies, pdf, store
from workgraph.agents.study.siteindex import interview_exp as interview
from workgraph.agents.study.siteindex.company_blogs import post_roots, under
from workgraph.agents.study.siteindex.extract import Extract, extract, norm_url

Log = Callable[[str], None]


SITEMAP_MAX = 5000


BUDGET_BASE = 300  # pages a whole site may hold


BUDGET_PER_BOOKMARK = 40


BUDGET_MAX = 3000


WAYBACK = "https://web.archive.org/web/2id_/"


# the closest readable copy (archive.org, not web.archive.org: lighter, and it
# kept answering while web.archive.org refused connections, 2026-12-13)
AVAILABLE = "https://archive.org/wayback/available?url="

if TYPE_CHECKING:
    from workgraph.agents.study.siteindex.frontier import Frontier

WELL_KNOWN = (
    "/courses",
    "/course",
    "/learn",
    "/tutorials",
    "/tutorial",
    "/guides",
    "/blog",
    "/articles",
    "/cheatsheet",
    "/cheatsheets",
    "/cheat-sheet",
    "/interview-questions",
    "/interview",
    "/roadmap",
    "/roadmaps",
    "/problems",
    "/practice",
    "/docs",
    "/notes",
    "/handbook",
    "/topics",
)


_OFFER_WORDS = bmrank.OFFER_WORDS  # study words in a URL or title


_SKIP_HOSTS_EXTRA = {"google.com", "bing.com", "duckduckgo.com", "linktr.ee"}


def _skip_host(host: str) -> bool:
    from workgraph.agents.study.learnsites.sites_bookmarks import INTERNAL

    if not host or "." not in host or host.split(".")[0] in INTERNAL:
        return True
    skip = (
        bookmarks.SOCIAL_HOSTS
        | bookmarks.JOB_HOSTS
        | bookmarks.DOWNLOAD_HOSTS
        | bookmarks.VIDEO_HOSTS
        | bookmarks.DOC_HOSTS
        | _SKIP_HOSTS_EXTRA
    )
    return bookmarks._is(host, skip) or host.startswith(("careers.", "jobs.", "mail."))


def page_by_page(host: str) -> bool:
    from workgraph.agents.study.browser.bookmarks_sites import NOT_WHOLE

    return bookmarks._is(host, NOT_WHOLE)


def budget_for(n: int) -> int:
    return min(BUDGET_MAX, BUDGET_BASE + BUDGET_PER_BOOKMARK * max(0, n))


def candidates(paths: HubPaths, alive: bool = True) -> list[dict[str, Any]]:
    """Every bookmarked website worth indexing, most valuable first. With
    ``alive``: without sites the last check found gone, moved ones renamed,
    and company/career websites swapped for their engineering blog."""
    by: dict[str, dict[str, Any]] = {}
    for url, row in bookmarks.items(paths):
        kind = row.get("type")
        if row.get("route") != "study" and kind != "home":
            continue
        host = str(row.get("host") or bookmarks.host_of(url))
        if _skip_host(host) and not interview.in_scope(url):
            continue  # a job site, unless the page is an interview experience
        p = urllib.parse.urlsplit(url)
        s = by.setdefault(
            host,
            {
                "host": host,
                "url": f"{p.scheme}://{p.netloc}/",
                "bookmarks": 0,
                "home": False,
                "priority": 0,
                "seeds": [],
                "marks": {},
                "whole": not page_by_page(host),
            },
        )
        s["bookmarks"] += 1
        s["priority"] = max(s["priority"], int(row.get("priority") or 0))
        if kind == "home":
            s["home"] = True
        else:
            s["seeds"].append(url)
            # read first when the title fits a goal (siteindex_bookmark_rank)
            s["marks"][url] = [str(row.get("title") or ""), str(row.get("round") or "")]
    out = list(by.values())
    for s in out:
        s["budget"] = (
            budget_for(s["bookmarks"]) if s["whole"] else len(s["seeds"]) * 6 + 20
        )
        s["score"] = s["bookmarks"] + 3 * s["home"] + 2 * s["priority"]
    out.sort(key=lambda s: (-s["score"], s["host"]))
    from workgraph.agents.study.siteindex import sources

    have = {s["host"]: s for s in out}  # approved discovered sites, seed packs
    for x in sources.extra_sites(paths):
        old = have.get(x["host"])
        if old is None:
            out.append(x)
            continue
        if x.get("packs"):  # a bookmarked site a seed pack also names
            old["packs"] = list(dict.fromkeys(old.get("packs", []) + x["packs"]))
        if not old["whole"] or x.get("packs"):
            # a bookmarked part of the site: add the seeds; a pack's page is
            # added even on a whole site (it is the page the pack is for, and
            # may sit deep below what a crawl reaches)
            old["seeds"] = list(dict.fromkeys(old["seeds"] + x["seeds"]))
    # your job leads' companies: how they interview (the leads board shows it)
    # joins the interview sites already planned; none is added on its own
    planned = {s["host"]: s for s in out}  # bookmarks and seed-pack sites
    for url, whole in interview.lead_pack(interview.use_leads(paths)):
        old = planned.get(sources._row(url, whole, "leads")["host"])
        if old is not None:
            old["seeds"] = list(dict.fromkeys([*old["seeds"], url]))
    every_day = sources.daily(paths)  # new pages daily: first in each run
    for s in out:
        s["daily"] = s["host"] in every_day
    if not alive:
        return out
    from workgraph.agents.study.siteindex import (
        alive as siteindex_alive,
    )
    from workgraph.agents.study.siteindex import (
        blocklist as siteindex_blocklist,
    )
    from workgraph.agents.study.siteindex import companies, company_posts
    from workgraph.agents.study.siteindex.never import never

    # a never-indexed host must not come back renamed: the alive check saw the
    # link shortener buff.ly "move" to buffer.com (and bit.ly to bitly.com,
    # i.imgur.com to imgur.com), so the never check below, made on the new
    # name, let a social-media SaaS into the index and the sign-in queue
    # (2026-12-26)
    out = [s for s in out if not never(s["host"])]
    out = siteindex_alive.apply(paths, out)  # dead sites out, moved ones renamed
    # company and career websites give way to the engineering blog; a blog
    # the alive check found gone is left out too (it is checked: blog_hosts)
    mine = companies.overrides(paths)
    swapped = companies.apply(out, mine)[0]
    # a blog URL built in for a company may sit on a host you recorded as
    # moved (``study site alive --move``): read it under the new host too
    swapped = siteindex_alive.apply(paths, swapped, pinned_only=True)
    # a product/AI company's own website: only its engineering posts
    swapped = company_posts.restrict(swapped, mine)[0]
    # discovered sites you cut to their post section (``study site triage``)
    from workgraph.agents.study.siteindex import triage

    swapped = triage.restrict(swapped, triage.kept_paths(paths))
    # Glassdoor, AmbitionBox, LeetCode Discuss: interview experiences only
    swapped = interview.apply(swapped)
    gone = {h for h, v in siteindex_alive.load(paths).items()
            if v.get("state") in siteindex_alive.GONE}  # fmt: skip
    bad = siteindex_blocklist.load(paths)  # malware/phishing, even unchecked
    return [
        s for s in swapped
        if s["host"] not in gone and not siteindex_blocklist.listed(s["host"], bad)
        and not never(s["host"])  # news, hacking, gov, repos, service cos
    ]  # fmt: skip


def _prio(url: str, text: str = "") -> float:
    path = urllib.parse.urlsplit(url).path
    return (
        1.0
        + (0.6 if _OFFER_WORDS.search(path + " " + text) else 0.0)
        - 0.05 * path.count("/")
    )


_CAMPUS = re.compile(r"(?:^|\.)(?:edu|ac\.[a-z]{2}|edu\.[a-z]{2})$")


_CAMPUS_NEWS = frozenset({"news", "hub_news", "events", "press", "calendar"})


def campus_news(url: str) -> bool:
    """A university site's news, press or events page (``/hub_news/...``):
    campus news, not study material (cs.jhu.edu: 40 failed pages on cycling,
    methane and septic shock, 2026-12-12)."""
    parts = urllib.parse.urlsplit(url)
    first = parts.path.strip("/").split("/", 1)[0].lower()
    host = parts.netloc.lower().split(":")[0]
    return first in _CAMPUS_NEWS and bool(_CAMPUS.search(host))


def doc_source(url: str) -> bool:
    """A Sphinx "show source" file (``/_sources/<page>.rst.txt``): the raw
    markup of a docs page the site also serves as HTML, an autodoc stub of a
    few lines for API pages. Read as a page it was too short, retried, and 8
    in a row stopped the whole site's run before its readable pages
    (a2a-protocol.org: 14 such pages, 0 pages read, 2026-12-24/25)."""
    return "/_sources/" in urllib.parse.urlsplit(url).path


_INSTALLER = re.compile(
    r"\.(?:deb|rpm|dmg|pkg|exe|msi|appimage|apk|iso|zip|7z|tar|tgz|gz|bz2|xz|jar|whl)$",
    re.I,
)


def download(url: str) -> bool:
    """An installer or archive file: never a page. Each was downloaded up to
    the size limit, then kept as a network failure (opencode.ai .deb and .rpm,
    2027-01-02)."""
    return bool(_INSTALLER.search(urllib.parse.urlsplit(url).path))


def job_page(url: str) -> bool:
    """A job opening, job post or career page (or any page of a career
    website): never indexed, even when you bookmarked it."""
    return companies.job_page(url)


def _in_scope(url: str, site: dict[str, Any]) -> bool:
    host = site["host"]
    h = bookmarks.host_of(url)
    if h != host and not h.endswith("." + host):
        # your bookmark on the host this site moved from (tech.ebayinc.com ->
        # innovation.ebayinc.com): read as a seed, then dropped on every run
        return not job_page(url) and url in {
            norm_url(s) for s in site.get("seeds") or []
        }
    if interview.owns(host):  # a job site: its interview experiences only
        return interview.in_scope(url) or url in {
            norm_url(s) for s in site.get("seeds") or []
        }
    if site.get("interview") and interview.in_scope(url):
        return True  # LeetCode: your pages, and interview posts besides
    if job_page(url):  # never, bookmarked or not (levels.fyi/internships/...)
        return False
    if campus_news(url) and url not in {norm_url(u) for u in site.get("seeds") or []}:
        return False  # a university's news and events: off-goal (cs.jhu.edu)
    if doc_source(url) and url not in {norm_url(u) for u in site.get("seeds") or []}:
        return False  # the raw source of a docs page read as HTML already
    if download(url) and url not in {norm_url(u) for u in site.get("seeds") or []}:
        return False  # an installer or archive file: no text to read
    if site.get("whole", True):
        return True
    path = urllib.parse.urlsplit(url).path
    # post sections the site's own sitemap and pages show (company_posts
    # .roots_in, set by the crawl); the section's listing page too
    if under(path.rstrip("/") + "/", tuple(site.get("post_roots") or ())):
        return True
    return any(
        path.startswith(urllib.parse.urlsplit(s).path.rstrip("/") + "/")
        or norm_url(s) == url
        # a company blog's listing whose posts live elsewhere on the site
        or under(path, post_roots(s))
        for s in site.get("seeds") or []
    )


REST = "sitemap_rest"  # sitemap URLs not listed yet: the run's time was up


def list_urls(
    con: Any,
    site: dict[str, Any],
    urls: list[str],
    fr: Frontier | None,
    deadline: float,
    log: Log,
) -> int:
    """List (or queue) sitemap ``urls`` until ``deadline`` (0: no limit); the
    rest waits in meta ``REST`` for the next run. Without the limit
    people.com's and docs.redhat.com's sitemaps held whole runs until the
    scheduler killed them at 900 s, saving nothing (2026-12-31)."""
    n = 0
    rest: list[str] = []
    for i, u in enumerate(urls):
        if deadline and time.monotonic() >= deadline:
            rest = urls[i:]
            log(f"site {site['host']}: {len(rest)} sitemap URLs wait for the next run")
            break
        u = norm_url(u)
        if fr is not None:
            n += int(fr.offer(con, u, "", "sitemap", 1))
        elif _in_scope(u, site):
            store.enqueue(con, u, 1, _prio(u) * 0.8, "sitemap")
            n += 1
    if rest:
        store.set_meta(con, REST, rest)
    return n


def seed(
    con: Any,
    site: dict[str, Any],
    get: Fetch,
    robots: Any,
    log: Log,
    deadline: float = 0.0,
    fr: Frontier | None = None,
    goal_unlimited: bool = False,
) -> int:
    """Queue the bookmarks, home, well-known pages and sitemap URLs. Sitemaps
    stop at ``SITEMAP_MAX`` URLs (the first 3 sitemaps) or ``deadline``
    (``time.monotonic()``); the pages read later add the links a cut-short
    sitemap left out. ``goal_unlimited`` (with ``fr``): every sitemap and
    every URL in it, each scored for the goals (only goal links queued)."""
    n = 0
    for u in site.get("seeds") or []:
        store.enqueue(con, norm_url(u), 0, 3.0, "bookmark")
        n += 1
    if not site.get("whole", True):
        return n
    base = site["url"]
    store.enqueue(con, norm_url(base), 0, 2.5, "home")
    for p in WELL_KNOWN:
        u = norm_url(urllib.parse.urljoin(base, p))
        if fr is not None:  # listed; read only when the goal wants it
            fr.offer(con, u, "", "well-known", 1)
        else:
            store.enqueue(con, u, 1, 1.8, "well-known")
    n += 1 + len(WELL_KNOWN)
    maps = robots[1] if robots else []
    every = goal_unlimited and fr is not None
    most = 0 if every else SITEMAP_MAX  # 0: no count limit
    found: dict[str, str] = {}
    for m in maps if every else maps[:3]:
        if deadline and time.monotonic() >= deadline:
            log(f"site {site['host']}: sitemaps cut short (time); pages add links")
            break
        try:
            found.update(
                sites.sitemap_urls(
                    get(m),
                    get,
                    limit=most - len(found) if most else 0,
                    deadline=deadline,
                )
            )
        except Exception as exc:
            report.exception("study-sites", "seed", exc, expected=report.READ_ERRORS)
            log(f"site {site['host']}: no sitemap at {m} ({type(exc).__name__})")
        if most and len(found) >= most:
            break
    urls = list(found) if not most else list(found)[:most]
    n += list_urls(con, site, urls, fr, deadline, log)
    store.set_meta(con, "sitemap", {u: found[u] for u in urls})
    return n


def _read(url: str, site: dict[str, Any], get: Fetch) -> tuple[Extract, bool]:
    """(extract, archived) of one page; raises on failure."""
    if not site.get("whole", True):
        from workgraph.agents.study.browser import bookmarks_readers as readers

        seen: dict[str, bytes] = {}

        def keep(u: str) -> bytes:
            seen[u] = get(u)
            return seen[u]

        try:
            got = readers.read(url, keep)
        except readers.ReadError as exc:
            # a page that only forwards (meta refresh to a book shop): moved,
            # like on a site read whole, not a "short" page retried for ever
            # (pages.cs.wisc.edu OSTEP buy links, 3 a run, 2026-12-21/25)
            if exc.reason == "short" and url in seen:
                raw = seen[url].decode("utf-8", errors="replace")
                forwarded(url, raw, extract(url, raw))
            raise
        ex = extract(url, got.raw) if got.raw else Extract(url=url)
        ex.title, ex.text = got.title or ex.title, got.text
        meta = got.meta or {}
        if meta.get("difficulty"):
            ex.difficulty = str(meta["difficulty"]).lower()
            ex.kind = "problem"
        for t in meta.get("tags") or []:
            ex.topics.append(str(t).lower())
        if ex.kind == "page" and readers.reader_for(url) == "github":
            ex.kind = "tutorial" if len(ex.text) > 4000 else "docs"
        return ex, False
    data = get(url)
    if pdf.is_pdf(data):  # a paper: its text, never the file's raw bytes
        return pdf.read(url, data), False
    raw = data.decode("utf-8", errors="replace")
    ex = extract(url, raw)
    from workgraph.agents.study.siteindex.render import refuse_block

    refuse_block(url, ex.title)  # a block page is not the page
    forwarded(url, raw, ex)
    chart(raw, ex)  # a lone chart: nothing to read, not a failure
    return ex, False


def forwarded(url: str, raw: str, ex: Extract) -> None:
    """Raise "gone" (moved, with ``target``) when the page only forwards the
    browser (``refresh_target``); the crawl queues a target on the site. Both
    reads call it: the goal crawl's ``read_cond`` lacked it, so forwards on
    goal sites stayed "short" failures retried for ever (blog.ploeh.dk 13,
    enterprisecraftsmanship.com 15, industrialempathy.com 8; 2026-12-20).
    A stub whose canonical is on another site has moved there too
    (henryr.github.io/cap-faq: "Now hosted here", 2026-12-29)."""
    if len(ex.text) >= 200:
        return
    from workgraph.agents.study.siteindex.dedup import elsewhere
    from workgraph.agents.study.siteindex.render import needs_render

    target = refresh_target(url, raw)
    if not target and not needs_render(raw):  # a script shell is not a stub
        target = elsewhere(raw, url)
    if target:
        from workgraph.agents.study.browser.bookmarks_readers import ReadError

        err = ReadError("gone", f"moved to {target}")
        err.target = target  # type: ignore[attr-defined]
        raise err


_SVG_TEXT = re.compile(r"<text\b", re.I)
CHART_LABELS = 3  # <text> labels that make an inline SVG a chart, not an icon


def chart(raw: str, ex: Extract) -> None:
    """Raise "empty" when the page is one chart and a heading: an inline SVG
    whose labels are its only words, too few to read as a page. Such a page
    is a figure the site's article links to (use-the-index-luke.com
    ``index-window-top-n.rank.html``: "RANK()" and a support matrix), not a
    failure to retry every run (7 a run, 2026-12-25)."""
    if (
        len(ex.text) < 200
        and not ex.outline
        and not ex.links
        and "<svg" in raw.lower()
        and len(_SVG_TEXT.findall(raw)) >= CHART_LABELS
    ):
        from workgraph.agents.study.browser.bookmarks_readers import ReadError

        raise ReadError("empty", "a chart page: its labels are its only text")


_REFRESH = re.compile(
    r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]*content=["']?\s*\d+\s*;"""
    r"""\s*(?:url\s*=\s*)?['"]?([^"'>\s]+)""",
    re.I,
)


# the same tag with content= before http-equiv= (industrialempathy.com, 11ty)
_REFRESH_FIRST = re.compile(
    r"""<meta[^>]+content=["']\s*\d+\s*;\s*(?:url\s*=\s*)?['"]?([^"'>\s]+)['"]?"""
    r"""[^>]*http-equiv=["']?refresh""",
    re.I,
)


# Quarto's alias pages forward in script: var redirects = {"":"../posts/x.html"}
_QUARTO = re.compile(r"""var\s+redirects\s*=\s*\{\s*["']{2}\s*:\s*["']([^"']+)["']""")


def refresh_target(url: str, raw: str) -> str:
    """Where a page that only forwards the browser (``<meta http-equiv=
    "refresh">`` in either attribute order, or a Quarto alias page) sends it,
    or "": blog.ploeh.dk/ref/... pages forward to a book shop and were 11
    "short" failures (2026-12-12); industrialempathy.com and fast.ai forward
    the same way (2026-12-15)."""
    head = raw[:20_000]
    m = _REFRESH.search(head) or _REFRESH_FIRST.search(head) or _QUARTO.search(head)
    if not m:
        return ""
    try:
        target = norm_url(urllib.parse.urljoin(url, m.group(1)))
    except ValueError:  # an address urllib refuses: not a forward
        return ""
    return "" if target == url else target


API_READERS = ("stackexchange",)  # sites with an official public read API


def _api_read(url: str, get: Fetch) -> Extract | None:
    """A page a bot block refused, read through its site's official public
    API (``API_READERS``; cs.stackexchange.com answered 403 to 18 question
    pages, 2026-12-12); None when the site has none or the API fails."""
    from workgraph.agents.study.browser import bookmarks_readers as readers

    if readers.reader_for(url) not in API_READERS:
        return None
    try:
        return _read(url, {"whole": False}, get)[0]
    except report.FETCH_ERRORS:  # a) the API refused or is down: no read
        return None
    except readers.ReadError:  # a) the post is deleted or too short
        return None
    except Exception:  # c) anything else: no read, recorded
        report.exception("study-sites", "read a page through its site API")
        return None


class NoArchiveCopy(ValueError):
    """The Internet Archive has no readable (HTTP 200) copy of the page."""


def _capture(url: str, get: Fetch) -> str | None:
    """The archive address of the closest readable (HTTP 200) copy of
    ``url``; "" when the archive has none; None when the lookup failed."""
    try:
        got = json.loads(get(AVAILABLE + urllib.parse.quote(url, safe=":/")))
        best = (got.get("archived_snapshots") or {}).get("closest") or {}
    except Exception as exc:
        report.exception("study-sites", "_capture", exc, expected=report.READ_ERRORS)
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        return None
    ts = str(best.get("timestamp") or "")
    if not best.get("available") or str(best.get("status")) != "200" or not ts:
        return ""
    return f"https://web.archive.org/web/{ts}id_/{url}"


def _wayback(url: str, get: Fetch) -> Extract:
    """``url`` from its closest readable Internet Archive copy. ``WAYBACK``
    (the oldest copy) is asked only when the lookup fails: for Medium posts
    the oldest copy is Medium's sign-in redirect (``/m/global-identity``),
    so archive reads of blocked Netflix, Instacart and ACM Queue articles
    failed although a readable copy existed (2026-12-13)."""
    at = _capture(url, get)
    if at == "":
        raise NoArchiveCopy("no archive copy")
    raw = get(at or WAYBACK + url).decode("utf-8", errors="replace")
    ex = extract(url, raw)
    if len(ex.text) < 400:
        raise ValueError("archive copy is empty")
    return ex


def _archive(url: str, get: Fetch) -> Extract:
    """``url`` from an archive: the Internet Archive first, then Common
    Crawl (``siteindex_commoncrawl``) when the Internet Archive has no
    readable copy or cannot be read. Many blocked goal articles (Medium-hosted
    engineering blogs, ACM, DZone) have no Internet Archive copy (2026-12-13).
    Raises the Internet Archive's error when neither archive has the page."""
    from workgraph.agents.study.siteindex import commoncrawl

    try:
        return _wayback(url, get)
    except Exception as miss:
        report.exception("study-sites", "_archive", miss, expected=report.READ_ERRORS)
        if isinstance(miss, urllib.error.HTTPError):
            miss.close()  # the archive's answer: never left open
        try:
            return commoncrawl.read(url, get)
        except Exception as cc_miss:
            report.exception(
                "study-sites", "_archive", cc_miss, expected=report.READ_ERRORS
            )
            if isinstance(cc_miss, urllib.error.HTTPError):
                cc_miss.close()
            raise miss from None
