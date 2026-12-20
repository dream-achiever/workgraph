# SPDX-License-Identifier: Apache-2.0
"""Read a bookmarked website into its index, a slice at a time (ADR-0077 §39).

Which sites: every host you bookmarked a study page of, **or the home page
of** (a whole-site bookmark), except social, job, download, video and doc
hosts. A site in ``bookmarks_sites.NOT_WHOLE`` (GitHub, LeetCode, Medium...)
is huge or not a learning site as a whole: only your bookmarked pages and
the pages under them are read, through the site's own reader.

How (per site, continuing from the saved queue each run):

1. seeds, first run only: your bookmarked pages (highest), the home page,
   well-known sections (``/courses``, ``/blog``, ``/cheatsheet``,
   ``/interview-questions``, ``/roadmap``...), then the sitemap;
2. ``robots.txt`` is obeyed; one page at a time with a pause; a page read
   within ``REFRESH_DAYS`` whose sitemap date did not change is not fetched
   again;
3. your browser's sign-in for the site is sent to that site only when you
   are signed in (``siteindex_signin``); a page that only shows a sign-in
   wall is marked ``signin``, never kept as content;
4. a bookmarked page that is gone (404/410), empty (a placeholder) or whose
   host no longer exists, and any page behind a bot block (403/451 or a
   block page), is read from its Internet Archive copy (``archived``), else
   from its Common Crawl copy (``siteindex_commoncrawl``);
5. 429 (too many requests) stops the site for this run; GET only, never a
   form, a click or a "mark complete"; a ``Crawl-delay`` in robots.txt
   lengthens the pause (at most ``CRAWL_DELAY_MAX`` seconds).

With goals (``siteindex_goal.active``), a ``siteindex_frontier.Frontier``
replaces the fixed word list: links are listed and scored for the goal,
only relevant ones are read, sections stop when they saturate, duplicates
are kept once (``siteindex_dedup``), unchanged public pages answer a
conditional request (``siteindex_http``), and the site stops when every
relevant page it lists is read. Without goals the crawl is unchanged.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks, sites
from workgraph.agents.study import siteindex_bookmark_rank as bmrank
from workgraph.agents.study import siteindex_companies as companies
from workgraph.agents.study import siteindex_crawl_goal as goalcrawl
from workgraph.agents.study import siteindex_goal_index as gidx
from workgraph.agents.study import siteindex_graph as graph
from workgraph.agents.study import siteindex_guess as guess
from workgraph.agents.study import siteindex_interview_exp as interview
from workgraph.agents.study import siteindex_leetcode as leetcode
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_pdf as pdf
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_roadmapsh as roadmapsh
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.feeds import UA, Fetch
from workgraph.agents.study.siteindex_extract import Extract, extract, norm_url
from workgraph.agents.study.siteindex_http import page as fetch
from workgraph.agents.study.siteindex_medium import Feeds as MediumFeeds
from workgraph.agents.study.siteindex_medium import requeue_shells as medium_shells
from workgraph.agents.study.siteindex_score import RELEVANT

if TYPE_CHECKING:
    from workgraph.agents.study.siteindex_frontier import Frontier
    from workgraph.agents.study.siteindex_goal import Goal
    from workgraph.agents.study.siteindex_http import Conditional

Log = Callable[[str], None]
PAUSE_S = 1.0
REFRESH_DAYS = 30
MAX_DEPTH = 5
SITEMAP_MAX = 5000
BUDGET_BASE = 300  # pages a whole site may hold
BUDGET_PER_BOOKMARK = 40
BUDGET_MAX = 3000
CRAWL_DELAY_MAX = 30.0
OUT_OF_TIME = "out of time for this run"
WAYBACK = "https://web.archive.org/web/2id_/"
# the closest readable copy (archive.org, not web.archive.org: lighter, and it
# kept answering while web.archive.org refused connections, 2026-12-13)
AVAILABLE = "https://archive.org/wayback/available?url="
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
    from workgraph.agents.study.sites_bookmarks import INTERNAL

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
    from workgraph.agents.study.bookmarks_sites import NOT_WHOLE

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
    from workgraph.agents.study import siteindex_sources as sources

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
    from workgraph.agents.study import siteindex_alive, siteindex_blocklist
    from workgraph.agents.study import siteindex_companies as companies
    from workgraph.agents.study import siteindex_company_posts as company_posts

    out = siteindex_alive.apply(paths, out)  # dead sites out, moved ones renamed
    # company and career websites give way to the engineering blog; a blog
    # the alive check found gone is left out too (it is checked: blog_hosts)
    mine = companies.overrides(paths)
    swapped = companies.apply(out, mine)[0]
    # a product/AI company's own website: only its engineering posts
    swapped = company_posts.restrict(swapped, mine)[0]
    # Glassdoor, AmbitionBox, LeetCode Discuss: interview experiences only
    swapped = interview.apply(swapped)
    gone = {h for h, v in siteindex_alive.load(paths).items()
            if v.get("state") in siteindex_alive.GONE}  # fmt: skip
    bad = siteindex_blocklist.load(paths)  # malware/phishing, even unchecked
    from workgraph.agents.study.siteindex_never import never

    return [
        s for s in swapped
        if s["host"] not in gone and not siteindex_blocklist.listed(s["host"], bad)
        and not never(s["host"])  # news, hacking, gov, repos, service cos
    ]  # fmt: skip


def blog_hosts(paths: HubPaths, sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The engineering blogs that replace company/career ``sites`` and are not
    bookmarked sites themselves: the alive check visits them too."""
    from workgraph.agents.study import siteindex_companies as companies

    have = {s["host"] for s in sites}
    swapped = companies.apply(sites, companies.overrides(paths))[0]
    return [s for s in swapped if s["host"] not in have]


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


def job_page(url: str) -> bool:
    """A job opening, job post or career page (or any page of a career
    website): never indexed, even when you bookmarked it."""
    return companies.job_page(url)


def drop_job_pages(con: Any, day: str) -> int:
    """Job pages read or queued before they were refused: out of search
    (``offscope``, the row stays so they are not read again) and out of the
    queue. Returns pages taken out of search."""
    from workgraph.agents.study import siteindex_company_posts as cposts

    urls = [
        u
        for (u,) in con.execute("SELECT url FROM pages WHERE status != 'offscope'")
        if job_page(u)
    ]
    for u in urls:
        cposts.drop(con, u, day)
    for (u,) in con.execute("SELECT url FROM queue").fetchall():
        if job_page(u):
            store.done(con, u)
    return len(urls)


def _in_scope(url: str, site: dict[str, Any]) -> bool:
    host = site["host"]
    h = bookmarks.host_of(url)
    if h != host and not h.endswith("." + host):
        return False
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
    if site.get("whole", True):
        return True
    path = urllib.parse.urlsplit(url).path
    return any(
        path.startswith(urllib.parse.urlsplit(s).path.rstrip("/") + "/")
        or norm_url(s) == url
        for s in site.get("seeds") or []
    )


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
    for u in urls:
        u = norm_url(u)
        if fr is not None:
            n += int(fr.offer(con, u, "", "sitemap", 1))
        elif _in_scope(u, site):
            store.enqueue(con, u, 1, _prio(u) * 0.8, "sitemap")
            n += 1
    store.set_meta(con, "sitemap", {u: found[u] for u in urls})
    return n


# A bookmarked page that failed this way is tried again: you may have signed
# in since, the site may have stopped blocking, or the study browser can now
# read it (siteindex_render). The first retry is the next day, then the wait
# doubles per failed retry (2, 4, ... up to RETRY_WAIT_MAX days), so a page
# that keeps failing is not fetched every day; it is never given up. "gone"
# (404/410) and "robots" stay; an empty site is seeded again (outage.reseed).
RETRY = frozenset({"blocked", "network", "short", "signin", "premium"})
RETRY_WAIT_MAX = 32
RETRY_META = "retry_bookmark"  # {url: retries so far} of failing bookmarks


def _retry(old: Any, today: dt.date, tries: int = 0) -> bool:
    if old["status"] not in RETRY:
        return False
    try:
        last = dt.date.fromisoformat(str(old["fetched"] or "")[:10])
    except ValueError:
        return True
    wait: int = min(2**tries, RETRY_WAIT_MAX)
    return (today - last).days >= wait


def _bookmark_retries(con: Any, bookmarked: list[str], today: dt.date) -> list[str]:
    """Bookmarked pages to read again now; counts each failing page's
    retries (``RETRY_META``) and forgets a page that no longer fails; one
    still waiting in the queue keeps its count."""
    tries = {str(k): int(v) for k, v in (store.get_meta(con, RETRY_META) or {}).items()}
    due, left = [], {}
    for u in bookmarked:
        old = store.page(con, u)
        if old is None or old["status"] not in RETRY:
            if old is None:
                due.append(u)
            continue
        n = tries.get(u, 0)
        waiting = con.execute("SELECT 1 FROM queue WHERE url=?", (u,)).fetchone()
        if not waiting and _retry(old, today, n):
            due.append(u)
            n += 1
        left[u] = n
    if left != tries:
        store.set_meta(con, RETRY_META, left)
    return due


def _due(site: dict[str, Any], old: Any, today: dt.date, url: str = "") -> bool:
    """A start page of a daily site (or a daily listing such as LeetCode's
    interview posts) not read today: read it again, its new posts (today's
    interview experiences) get listed."""
    daily = site.get("daily") or (url and url in (site.get("daily_urls") or ()))
    if not daily or old is None:
        return False
    return str(old["fetched"] or "")[:10] < today.isoformat()


def _fresh(con: Any, url: str, today: dt.date) -> bool:
    old = store.page(con, url)
    if old is None or old["status"] != "ok" or not old["fetched"]:
        return False
    lastmod = (store.get_meta(con, "sitemap", {}) or {}).get(url, "")
    if lastmod and old["lastmod"] and lastmod[:10] > old["lastmod"][:10]:
        return False
    try:
        age = (today - dt.date.fromisoformat(old["fetched"][:10])).days
    except ValueError:
        return False
    return age < REFRESH_DAYS


def _read(url: str, site: dict[str, Any], get: Fetch) -> tuple[Extract, bool]:
    """(extract, archived) of one page; raises on failure."""
    if not site.get("whole", True):
        from workgraph.agents.study import bookmarks_readers as readers

        got = readers.read(url, get)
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
    from workgraph.agents.study.siteindex_render import refuse_block

    refuse_block(url, ex.title)  # a block page is not the page
    forwarded(url, raw, ex)
    return ex, False


def forwarded(url: str, raw: str, ex: Extract) -> None:
    """Raise "gone" (moved, with ``target``) when the page only forwards the
    browser (``refresh_target``); the crawl queues a target on the site. Both
    reads call it: the goal crawl's ``read_cond`` lacked it, so forwards on
    goal sites stayed "short" failures retried for ever (blog.ploeh.dk 13,
    enterprisecraftsmanship.com 15, industrialempathy.com 8; 2026-12-20)."""
    if len(ex.text) < 200 and (target := refresh_target(url, raw)):
        from workgraph.agents.study.bookmarks_readers import ReadError

        err = ReadError("gone", f"moved to {target}")
        err.target = target  # type: ignore[attr-defined]
        raise err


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
FORWARD_META = "forward_reread"  # day the short pages were read again once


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
    target = norm_url(urllib.parse.urljoin(url, m.group(1)))
    return "" if target == url else target


def requeue_forwards(con: Any, day: str) -> int:
    """Once per index: "short" pages are read again, so pages that only
    forward (stored before ``refresh_target`` knew them) end as moved, with
    their new address on the site queued. Returns pages queued."""
    if store.get_meta(con, FORWARD_META):
        return 0
    rows = con.execute(
        "SELECT url, depth FROM pages WHERE status='short' "
        "AND url NOT IN (SELECT url FROM queue)"
    ).fetchall()
    for u, depth in rows:
        store.enqueue(con, u, int(depth or 0), 2.5, "retry")
    store.set_meta(con, FORWARD_META, day)
    return len(rows)


# readers that ask the site's own data (API, GraphQL, raw files): their
# "short" means the page has nothing (a company with no LeetCode interview
# posts, a repository with a one-line README), not a failed read
EMPTY_READERS = frozenset(
    {"leetcode", "github", "stackexchange", "gfg-practice", "workat"}
)


def _reader_empty(url: str, site: dict[str, Any]) -> bool:
    from workgraph.agents.study import bookmarks_readers as readers

    return not site.get("whole", True) and readers.reader_for(url) in EMPTY_READERS


API_READERS = ("stackexchange",)  # sites with an official public read API


def _api_read(url: str, get: Fetch) -> Extract | None:
    """A page a bot block refused, read through its site's official public
    API (``API_READERS``; cs.stackexchange.com answered 403 to 18 question
    pages, 2026-12-12); None when the site has none or the API fails."""
    from workgraph.agents.study import bookmarks_readers as readers

    if readers.reader_for(url) not in API_READERS:
        return None
    try:
        return _read(url, {"whole": False}, get)[0]
    except report.FETCH_ERRORS:  # a) the API refused or is down: no read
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
    from workgraph.agents.study import siteindex_commoncrawl as commoncrawl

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


def _answered(exc: BaseException) -> bool:
    """Did the server answer (an HTTP status, also inside a reader's
    ``ReadError``)? Then the Mac is online, whatever the status."""
    return isinstance(exc, urllib.error.HTTPError) or isinstance(
        exc.__cause__, urllib.error.HTTPError
    )


def _status(exc: BaseException) -> str:
    from workgraph.agents.study.bookmarks_readers import reason_of

    if (
        isinstance(exc, urllib.error.URLError)
        and not isinstance(exc, urllib.error.HTTPError)
        and "nodename nor servname" in str(exc.reason)
    ):
        # DNS failed: usually this Mac is offline, not the host gone; dead
        # hosts are left out by the alive check (siteindex_alive)
        return "network"
    if isinstance(exc, ValueError) and "cannot resolve" in str(exc):
        return "network"
    from workgraph.agents.study.siteindex_http import cert_error

    if cert_error(exc):
        # the site answered with a certificate Python refuses: not offline,
        # and not retried daily (``outage.REREAD`` backs off instead)
        return "tls"
    return reason_of(exc)


def crawl(
    paths: HubPaths,
    site: dict[str, Any],
    max_pages: int = 40,
    minutes: float = 5.0,
    get: Fetch | None = None,
    signed: bool = False,
    log: Log = lambda m: None,
    pause: float = PAUSE_S,
    today: dt.date | None = None,
    goals: list[Goal] | None = None,
    cond: Conditional | None = None,
    boost: dict[str, float] | None = None,
    sem: Any = None,
    thin: list[dict[str, Any]] | None = None,
    goal_unlimited: bool = False,
) -> dict[str, Any]:
    """Read up to ``max_pages`` more pages of one site; the run's counts.
    ``goal_unlimited`` (with ``goals``): no count limit on goal pages:
    ``max_pages`` counts only off-goal pages read this run, no site page cap,
    and refresh and retries queue every goal page that is due; only
    ``minutes`` and the politeness pause bound them.
    ``goals``: crawl for them (``siteindex_frontier``); ``cond``: conditional
    GET for public pages read before (goal crawl only); ``boost``: goal ->
    priority factor (``siteindex_planner``); ``sem``: semantic scorer;
    ``thin``: topics under target, whose links go first (``siteindex_thin``)."""
    today = today or clock.today()
    get = get or fetch
    host = site["host"]
    deadline = time.monotonic() + minutes * 60
    got: dict[str, Any] = {
        "read": 0,
        "skipped": 0,
        "failed": 0,
        "archived": 0,
        "walls": 0,
        "queued": 0,
        "refresh": 0,
        "stopped": "",
    }
    # job pages you bookmarked are never read
    site = site | {"seeds": [u for u in site.get("seeds") or [] if not job_page(u)]}
    bookmarked = {norm_url(u) for u in site.get("seeds") or []}
    budget = int(site.get("budget") or budget_for(site.get("bookmarks", 1)))
    fr: Frontier | None = None
    # goal_only: pages that fit no goal are read but never indexed
    strict = bool(goals) and gidx.enabled(paths)
    from workgraph.agents.study import siteindex_broken as broken

    shapes: set[str] = set()  # families the site's server always fails
    if goals:
        from workgraph.agents.study.siteindex_frontier import Frontier

        fr = Frontier(
            goals,
            lambda u: _in_scope(u, site) and not broken.blocks(shapes, u),
            off_budget=budget // 4,
            max_depth=MAX_DEPTH,
            goal_unlimited=goal_unlimited,
            boost=boost,
            sem=sem,
            thin=thin,
            take_all=not site.get("goal_only")  # company posts: goal ones only
            and not strict  # goal_only: no site is read whole regardless
            and (
                not site.get("whole", True)
                or str(site.get("source") or "").startswith("pack:")
            ),
        )
    with store.connect(paths, host) as con:
        shapes.update(broken.kept(con, today))  # learned by the hourly healer
        if jobs := drop_job_pages(con, today.isoformat()):
            log(f"{host}: {jobs} job pages taken out of search")
        if site.get("company_posts"):  # pages read before the site was cut
            from workgraph.agents.study import siteindex_company_posts as cposts

            cut = cposts.prune(con, lambda u: _in_scope(u, site), today.isoformat())
            if cut:
                log(f"{host}: {cut} product/marketing pages taken out of search")
        robots = sites._robots(site["url"], get) if site.get("whole", True) else None
        if robots and pause:  # the site's own Crawl-delay, within reason
            delay = robots[0].crawl_delay(UA)
            if delay:
                pause = max(pause, min(float(delay), CRAWL_DELAY_MAX))
        if fr is not None:
            fr.start(con, log)
            if site.get("whole", True):  # new posts since the feed's last read
                got["queued"] += goalcrawl.poll_feed(con, fr, get, today, log)
        if not store.get_meta(con, "seeded"):
            # sitemaps get at most half the time: the rest reads pages
            half = time.monotonic() + max(0.0, deadline - time.monotonic()) / 2
            got["queued"] = seed(
                con,
                site,
                get,
                robots,
                log,
                deadline=half,
                fr=fr,
                goal_unlimited=goal_unlimited,
            )
            store.set_meta(con, "seeded", today.isoformat())
            store.set_meta(
                con, "site", {k: site[k] for k in ("url", "bookmarks", "whole")}
            )
        else:  # pages added since (a new bookmark, a company's blog path)
            got["queued"] += outage.reseed(con, site, today, log)
            # every site: a company blog read post by post once had its
            # guessed start pages too (blog.palantir.com /practice, 12 pages)
            outage.settle_blocked(con, site["url"], WELL_KNOWN)
            outage.settle_offscope(con, lambda u: _in_scope(u, site))
            outage.settle_bad_urls(con)
            # Medium front pages stored as the app's empty shell: via the feed
            got["queued"] += medium_shells(con, today.isoformat())
            # roadmap.sh roadmaps stored without their topics: via their JSON
            got["queued"] += roadmapsh.requeue_shells(con, today.isoformat())
            # PDF papers stored as the file's raw bytes: read as text now
            got["queued"] += pdf.requeue_raw(con, today.isoformat())
            # LeetCode solution posts read as the problem, escaped emoji
            got["queued"] += leetcode.requeue_misread(con, today.isoformat())
            # pages that only forward, stored as "short" before it was known
            got["queued"] += requeue_forwards(con, today.isoformat())
            unl = goal_unlimited and fr is not None
            got["queued"] += outage.retry_blocked(con, today, unl)
            got["queued"] += outage.retry_failed(con, today, unl)
            # once a week: start pages and goal pages read again (new posts,
            # edited articles); a failed re-read keeps the good copy
            got["refresh"] = refresh.queue(con, host, today, unl)
            got["queued"] += got["refresh"]
            again = set(_bookmark_retries(con, list(bookmarked), today))
            for u in bookmarked:
                if u in again or _due(site, store.page(con, u), today, u):
                    store.enqueue(con, u, 0, 3.0, "bookmark")
        # the bookmarks that fit the goals best are read first, not URL order
        bmrank.rank(con, goals or [], bmrank.info_of(site))
        total = con.execute("SELECT COUNT(*) FROM pages WHERE status='ok'").fetchone()[
            0
        ]
        # with goals, the off-goal budget stops a site; the cap only a runaway
        # (none for goal pages when unlimited: off-goal pages stay bounded)
        unlimited = goal_unlimited and fr is not None
        cap = None if unlimited else BUDGET_MAX if fr is not None else budget
        fgot = fr.got if fr is not None else {}

        def more() -> bool:
            """Pages left in this run's count: off-goal ones only when
            unlimited (goal pages have no count limit)."""
            if unlimited:
                return int(fgot.get("off_goal", 0)) < max_pages
            return bool(got["read"] < max_pages)

        offline = outage.Outage()
        burst = outage.Burst()
        medium = MediumFeeds(get)  # Medium blogs' public feeds, once per run
        while more() and time.monotonic() < deadline:
            if cap is not None and total >= cap:
                got["stopped"] = f"budget {cap} reached"
                break
            if fr is not None and (why := fr.stop(con)):
                got["stopped"] = why
                break
            batch = store.pop(con, 1)
            if not batch:
                got["stopped"] = (
                    "queue empty"
                    if fr is None
                    else "every relevant page listed is read"
                )
                break
            q = batch[0]
            url = q["url"]
            store.done(con, url)
            if fr is not None and fr.admit(con, q):
                got["skipped"] += 1
                continue
            if robots and not robots[0].can_fetch(UA, url):
                store.mark(con, url, "robots", today.isoformat())
                got["skipped"] += 1
                continue
            lastmod = (store.get_meta(con, "sitemap", {}) or {}).get(url, "")
            due = (
                url in bookmarked and _due(site, store.page(con, url), today, url)
            ) or q["via"] == refresh.VIA
            if not due and (
                fr.fresh(con, url, today, lastmod)
                if fr is not None
                else _fresh(con, url, today)
            ):
                got["skipped"] += 1
                continue
            archived = False
            etag = modified = ""
            try:
                if fr is not None and cond is not None and site.get("whole", True):
                    got_ex, etag, modified = goalcrawl.read_cond(con, url, cond)
                    if got_ex is None:  # 304: the kept copy is current
                        con.execute(
                            "UPDATE pages SET fetched=? WHERE url=?",
                            (today.isoformat(), url),
                        )
                        old = store.page(con, url)
                        fr.revisit(
                            con,
                            url,
                            False,
                            bool(old and (old["content"] or 0) >= RELEVANT),
                        )
                        fr.got["unchanged"] += 1
                        got["skipped"] += 1
                        continue
                    ex = got_ex
                else:
                    ex, archived = _read(url, site, get)
            except Exception as exc:
                report.exception(
                    "study-sites",
                    "crawl",
                    exc,
                    handled=report.Handled.ISOLATE,
                    expected=report.READ_ERRORS,
                )
                why = _status(exc)
                target = str(getattr(exc, "target", "") or "")
                if target and _in_scope(target, site) and not store.page(con, target):
                    # a page that forwards: its new address on this site
                    store.enqueue(con, target, q["depth"], q["prio"], "moved")
                if why == "blocked" and "429" in str(exc):
                    store.enqueue(con, url, q["depth"], q["prio"], q["via"])
                    got["stopped"] = "the site asked to slow down (429)"
                    break
                if why != "network" and refresh.keeps_copy(q, store.page(con, url)):
                    # a weekly re-read the site refused (block, 404, sign-in):
                    # the copy read before stays, no archive copy over it
                    if isinstance(exc, urllib.error.HTTPError):
                        exc.close()
                    got["skipped"] += 1
                    offline.clear()
                    continue
                # a page behind a bot block on a Medium-hosted blog
                # (Cloudflare 403s: netflixtechblog.com): its public feed
                fed = medium.read(url) if why == "blocked" else None
                if fed is None and why == "blocked":
                    fed = _api_read(url, get)  # Stack Exchange: its public API
                    if fed is not None and isinstance(exc, urllib.error.HTTPError):
                        exc.close()  # the refusal's body: never left open
                if fed is not None:
                    ex = fed
                # a bookmark that is gone, or any page behind a bot block,
                # from the archive
                elif (why == "gone" and url in bookmarked) or why == "blocked":
                    try:
                        ex, archived = _archive(url, get), True
                    except Exception as miss:
                        report.exception(
                            "study-sites",
                            "crawl",
                            miss,
                            handled=report.Handled.ISOLATE,
                            expected=report.READ_ERRORS,
                        )
                        if isinstance(miss, urllib.error.HTTPError):
                            miss.close()  # the archive's answer: never left open
                        store.mark(con, url, why, today.isoformat())
                        got["failed"] += 1
                        offline.clear()  # the server answered: online
                        if why == "blocked" and burst.hit(q):
                            got["failed"] -= burst.requeue(con)
                            got["stopped"] = outage.BURST_STOPPED
                            break
                        continue
                elif why == "short" and _reader_empty(url, site):
                    # the site's reader (LeetCode, GitHub ...) read the page
                    # and found nothing: empty, not a failure to retry
                    store.mark(con, url, "empty", today.isoformat())
                    got["skipped"] += 1
                    continue
                else:
                    store.mark(con, url, why, today.isoformat())
                    got["failed"] += 1
                    # a server error (HTTP 5xx) is an answer: the Mac is
                    # online. Counted as offline, 3 broken pages in a row
                    # (bugfree.ai, systemdesignschool.io) stopped every run
                    # of the site before its readable pages (2026-12-12)
                    if why != "network" or _answered(exc):
                        offline.clear()
                    elif offline.hit(q):
                        got["failed"] -= offline.requeue(con)
                        got["stopped"] = outage.STOPPED
                        break
                    continue
            offline.clear()
            # a Medium front page answers with the app's empty shell: no post
            # links, so nothing was queued; its feed lists the latest posts
            # (Medium); a roadmap.sh roadmap draws its topics with JavaScript,
            # its public JSON lists them (2026-12-13)
            fed = None if archived else medium.instead_of_shell(url, ex)
            if fed is None and not archived:
                fed = roadmapsh.instead_of_shell(url, ex, get)
            if fed is not None:
                ex = fed
            if (
                not archived
                and url not in bookmarked
                and guess.shell(ex)
                and guess.guessed(con, url, q["via"])
            ):  # a guessed path answered with the site's shell: no page
                store.mark(con, url, "empty", today.isoformat())
                gidx.hide(con, url)
                got["skipped"] += 1
                continue
            if (
                ex.wall or (len(ex.text) < 200 and not ex.outline and not ex.links)
            ) and refresh.keeps_copy(q, store.page(con, url)):
                # the re-read shows a wall or nothing: keep the good copy
                got["skipped"] += 1
                continue
            if ex.wall:
                store.mark(con, url, "signin", today.isoformat())
                got["walls"] += 1
                continue
            if (
                len(ex.text) < 200
                and not ex.outline
                and not ex.links
                and url in bookmarked
                and not archived
            ):  # a bookmark that now shows a placeholder (lecloud.net
                # "Redirecting..."): its archive copy, like a gone one
                try:
                    ex, archived = _archive(url, get), True
                except Exception as miss:  # no copy: it stays "short"
                    report.exception(
                        "study-sites", "crawl", miss, expected=report.READ_ERRORS
                    )
                    if isinstance(miss, urllib.error.HTTPError):
                        miss.close()
            if (
                len(ex.text) < 200
                and not ex.outline
                and not ex.links
                # a site reader (LeetCode, GitHub ...) already refused an empty
                # page; a one-line interview question it kept is a page
                and site.get("whole", True)
            ):
                store.mark(con, url, "short", today.isoformat())
                got["failed"] += 1
                if burst.hit(q):
                    got["failed"] -= burst.requeue(con)
                    got["stopped"] = outage.BURST_STOPPED
                    break
                continue
            burst.clear()
            if (
                fr is not None
                and url not in bookmarked
                and goalcrawl.duplicate(con, fr, q, ex, today)
            ):
                got["skipped"] += 1
                continue
            prev = store.page(con, url)
            graph.ingest(
                con,
                ex,
                {
                    "fetched": today.isoformat(),
                    "lastmod": lastmod or today.isoformat(),
                    "signed": signed,
                    "depth": q["depth"],
                    "via": (
                        ((prev["via"] or "") if prev is not None else "")
                        if q["via"] == refresh.VIA
                        else q["via"]
                    ),
                    "archived": archived,
                    "bookmarked": url in bookmarked,
                },
            )
            if ex.done and signed:  # finished on the site: your progress
                from workgraph.agents.study import siteindex_practice

                got["done"] = got.get("done", 0) + siteindex_practice.mark_done_many(
                    paths, ex.done, today
                )
            got["read"] += 1
            got["archived"] += int(archived)
            total += 1
            if fr is not None:
                goalcrawl.after_read(con, fr, q, ex, prev, etag, modified, get, log)
                if strict and gidx.settle(con, url):
                    got["off_goal"] = got.get("off_goal", 0) + 1
                if site.get("interview") and url not in (site.get("marks") or {}):
                    # an interview experience that fits no goal: out of search
                    interview.drop_off_goal(con, url, RELEVANT, today.isoformat())
            elif q["depth"] < MAX_DEPTH and not archived:
                kids = {u for u, _ in ex.outline}
                for u, t in ex.links:
                    if _in_scope(u, site) and store.page(con, u) is None:
                        p = (
                            _prio(u, t)
                            + (0.7 if u in kids else 0)
                            + (0.5 if u == ex.next_url else 0)
                            - 0.1 * q["depth"]
                        )
                        store.enqueue(con, u, q["depth"] + 1, p, "link")
            con.commit()
            if pause:
                time.sleep(pause)
        if strict:  # a new goal: pages that fit no longer out, fitting ones in
            moved = gidx.sync(con)
            if moved["hidden"] or moved["back"]:
                log(
                    f"{host}: {moved['hidden']} pages that fit no goal taken out "
                    f"of the index, {moved['back']} that fit again put back"
                )
        graph.finalize(paths, con, host)
        if not got["stopped"] and more() and time.monotonic() >= deadline:
            got["stopped"] = OUT_OF_TIME  # the next run reads it (siteindex_run)
        if fr is not None:
            got["goal"] = fr.summary(con)
            got["border"] = list(fr.border)
            store.set_meta(con, "goal_run", {"day": today.isoformat(), **got["goal"]})
        store.set_meta(
            con,
            "last_run",
            {
                "day": today.isoformat(),
                **{k: v for k, v in got.items() if k != "border"},
            },
        )
    log(
        f"site {host}: read {got['read']}, skipped {got['skipped']}, failed "
        f"{got['failed']}, sign-in walls {got['walls']}, archived {got['archived']}"
        + (f", from Medium feed {medium.read_ok}" if medium.read_ok else "")
        + (f" ({got['stopped']})" if got["stopped"] else "")
        + (
            f"; goal: {got['goal']['relevant_pages']} relevant pages, "
            f"{got['goal']['relevant_unread']} relevant still unread"
            if "goal" in got
            else ""
        )
    )
    return got
