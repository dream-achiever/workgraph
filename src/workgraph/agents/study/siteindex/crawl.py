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
2. ``robots.txt`` is obeyed; one page at a time, at most one every ``pause``
   seconds counted from the request (``PAUSE_S``); a page read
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
import time
import urllib.error
import urllib.parse
from typing import TYPE_CHECKING, Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks as bookmarks
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.feeds import UA, Fetch
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.siteindex import bookmark_rank as bmrank
from workgraph.agents.study.siteindex import (
    companies,
    graph,
    guess,
    inflight,
    leetcode,
    lifecycle,
    outage,
    pdf,
    refresh,
    rescope,
    roadmapsh,
    store,
)
from workgraph.agents.study.siteindex import crawl_goal as goalcrawl
from workgraph.agents.study.siteindex import goal_index as gidx
from workgraph.agents.study.siteindex import interview_exp as interview
from workgraph.agents.study.siteindex.extract import Extract as Extract
from workgraph.agents.study.siteindex.extract import extract as extract
from workgraph.agents.study.siteindex.extract import norm_url
from workgraph.agents.study.siteindex.http import page as fetch
from workgraph.agents.study.siteindex.medium import Feeds as MediumFeeds
from workgraph.agents.study.siteindex.medium import requeue_shells as medium_shells
from workgraph.agents.study.siteindex.score import RELEVANT
from workgraph.agents.study.siteindex.seed import _CAMPUS as _CAMPUS
from workgraph.agents.study.siteindex.seed import _CAMPUS_NEWS as _CAMPUS_NEWS
from workgraph.agents.study.siteindex.seed import _OFFER_WORDS as _OFFER_WORDS
from workgraph.agents.study.siteindex.seed import _QUARTO as _QUARTO
from workgraph.agents.study.siteindex.seed import _REFRESH as _REFRESH
from workgraph.agents.study.siteindex.seed import _REFRESH_FIRST as _REFRESH_FIRST
from workgraph.agents.study.siteindex.seed import _SKIP_HOSTS_EXTRA as _SKIP_HOSTS_EXTRA
from workgraph.agents.study.siteindex.seed import API_READERS as API_READERS
from workgraph.agents.study.siteindex.seed import AVAILABLE as AVAILABLE
from workgraph.agents.study.siteindex.seed import BUDGET_BASE as BUDGET_BASE
from workgraph.agents.study.siteindex.seed import BUDGET_MAX as BUDGET_MAX
from workgraph.agents.study.siteindex.seed import (
    BUDGET_PER_BOOKMARK as BUDGET_PER_BOOKMARK,
)
from workgraph.agents.study.siteindex.seed import REST as REST
from workgraph.agents.study.siteindex.seed import SITEMAP_MAX as SITEMAP_MAX
from workgraph.agents.study.siteindex.seed import WAYBACK as WAYBACK
from workgraph.agents.study.siteindex.seed import WELL_KNOWN as WELL_KNOWN
from workgraph.agents.study.siteindex.seed import Log as Log
from workgraph.agents.study.siteindex.seed import NoArchiveCopy as NoArchiveCopy
from workgraph.agents.study.siteindex.seed import _api_read as _api_read
from workgraph.agents.study.siteindex.seed import _archive as _archive
from workgraph.agents.study.siteindex.seed import _capture as _capture
from workgraph.agents.study.siteindex.seed import _in_scope as _in_scope
from workgraph.agents.study.siteindex.seed import _prio as _prio
from workgraph.agents.study.siteindex.seed import _read as _read
from workgraph.agents.study.siteindex.seed import _skip_host as _skip_host
from workgraph.agents.study.siteindex.seed import _wayback as _wayback
from workgraph.agents.study.siteindex.seed import budget_for as budget_for
from workgraph.agents.study.siteindex.seed import campus_news as campus_news
from workgraph.agents.study.siteindex.seed import candidates as candidates
from workgraph.agents.study.siteindex.seed import forwarded as forwarded
from workgraph.agents.study.siteindex.seed import job_page as job_page
from workgraph.agents.study.siteindex.seed import list_urls as list_urls
from workgraph.agents.study.siteindex.seed import page_by_page as page_by_page
from workgraph.agents.study.siteindex.seed import refresh_target as refresh_target
from workgraph.agents.study.siteindex.seed import seed as seed

# what reading one page raises in normal life: a web error, or the readers'
# own outcome (ReadError: gone, moved, blocked, short). The crawl marks the
# page with it; it is not a swallowed bug (2026-12-23: "moved to" forwards
# were logged as swallowed errors).
PAGE_ERRORS: tuple[type[Exception], ...] = (*report.READ_ERRORS, ReadError)

if TYPE_CHECKING:
    from workgraph.agents.study.siteindex.frontier import Frontier
    from workgraph.agents.study.siteindex.goal import Goal
    from workgraph.agents.study.siteindex.http import Conditional

PAUSE_S = 1.0
REFRESH_DAYS = 30
MAX_DEPTH = 5
CRAWL_DELAY_MAX = 30.0
OUT_OF_TIME = "out of time for this run"


def blog_hosts(paths: HubPaths, sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The engineering blogs that replace company/career ``sites`` and are not
    bookmarked sites themselves: the alive check visits them too."""
    have = {s["host"] for s in sites}
    swapped = companies.apply(sites, companies.overrides(paths))[0]
    return [s for s in swapped if s["host"] not in have]


def drop_job_pages(con: Any, day: str) -> int:
    """Job pages read or queued before they were refused: out of search
    (``offscope``, the row stays so they are not read again) and out of the
    queue. Returns pages taken out of search."""
    from workgraph.agents.study.siteindex import company_posts as cposts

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


# A bookmarked page that failed this way is tried again: you may have signed
# in since, the site may have stopped blocking, or the study browser can now
# read it (siteindex_render). The first retry is the next day, then the wait
# doubles per failed retry (2, 4, ... up to RETRY_WAIT_MAX days), so a page
# that keeps failing is not fetched every day; it is never given up. "gone"
# (404/410) and "robots" stay; an empty site is seeded again (outage.reseed).
RETRY = frozenset(lifecycle.RETRIES["bookmark"].states)
RETRY_WAIT_MAX = lifecycle.RETRIES["bookmark"].waits[-1]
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


FORWARD_META = "forward_reread"  # day the short pages were read again once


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


BLOG_ROOTS_META = "blog_roots_reread"  # the listings read again for their posts


def requeue_blog_listings(con: Any, site: dict[str, Any], day: str) -> int:
    """A company blog's listing whose posts live outside its path
    (``company_blogs.post_roots``) is read again once, so the posts it lists
    are offered now that they are in scope: uber.com read its listing on
    2026-12-13 and none of its 765 posts. Again only when the roots change.
    Returns pages queued."""
    from workgraph.agents.study.siteindex import refresh
    from workgraph.agents.study.siteindex.company_blogs import post_roots

    roots = {
        norm_url(u): list(post_roots(u))
        for u in site.get("seeds") or []
        if post_roots(u)
    }
    if not roots or store.get_meta(con, BLOG_ROOTS_META, {}) == roots:
        return 0
    for u in roots:
        store.enqueue(con, u, 0, 3.0, refresh.VIA)
    store.set_meta(con, BLOG_ROOTS_META, roots)
    return len(roots)


# readers that ask the site's own data (API, GraphQL, raw files): their
# "short" means the page has nothing (a company with no LeetCode interview
# posts, a repository with a one-line README), not a failed read
EMPTY_READERS = frozenset(
    {"leetcode", "github", "stackexchange", "gfg-practice", "workat"}
)


def _reader_empty(url: str, site: dict[str, Any]) -> bool:
    from workgraph.agents.study.browser import bookmarks_readers as readers

    return not site.get("whole", True) and readers.reader_for(url) in EMPTY_READERS


def _answered(exc: BaseException) -> bool:
    """Did the server answer (an HTTP status, also inside a reader's
    ``ReadError``)? Then the Mac is online, whatever the status."""
    return isinstance(exc, urllib.error.HTTPError) or isinstance(
        exc.__cause__, urllib.error.HTTPError
    )


def _status(exc: BaseException) -> str:
    from workgraph.agents.study.browser.bookmarks_readers import reason_of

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
    from workgraph.agents.study.siteindex.http import cert_error

    if cert_error(exc):
        # the site answered with a certificate Python refuses: not offline,
        # and not retried daily (``outage.REREAD`` backs off instead)
        return "tls"
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 401:
        # the web server's own password box ("Under maintenance"): the site is
        # closed, there is no account to sign in with (damienkatz.net had 22
        # pages "behind a sign-in" and a daily sign-in try, 2026-12-26)
        asks = str(exc.headers.get("WWW-Authenticate") or "") if exc.headers else ""
        # Digest too: hackage.haskell.org's /maintain and /tags/edit pages
        if asks.strip().lower().startswith(("basic", "digest")):
            exc.close()
            return "gone"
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
    from workgraph.agents.study.siteindex import broken

    shapes: set[str] = set()  # families the site's server always fails
    if goals:
        from workgraph.agents.study.siteindex.frontier import Frontier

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
        inflight.restore(con)  # the page a stopped run was reading
        shapes.update(broken.kept(con, today))  # learned by the hourly healer
        if jobs := drop_job_pages(con, today.isoformat()):
            log(f"{host}: {jobs} job pages taken out of search")
        # post sections the site's sitemap shows (/news, /articles), then
        # out-of-scope pages the changed rule takes in back to the queue;
        # ``site`` is read by the scope checks above at call time
        site.update(rescope.with_roots(con, site))
        got["queued"] += rescope.run(con, site, today.isoformat(), log)
        if site.get("company_posts"):  # pages read before the site was cut
            from workgraph.agents.study.siteindex import company_posts as cposts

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
        # sitemaps get at most half the time: the rest reads pages
        half = time.monotonic() + max(0.0, deadline - time.monotonic()) / 2
        if not store.get_meta(con, "seeded"):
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
            if rest := store.get_meta(con, REST):
                store.set_meta(con, REST, [])
                got["queued"] += list_urls(con, site, rest, fr, half, log)
            # every site: company blogs once had guessed start pages too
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
            # company blog listings whose posts were out of scope until now
            got["queued"] += requeue_blog_listings(con, site, today.isoformat())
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
                    refresh.bookmark(con, u)  # an indexed one as a re-read (I2)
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
        looked = False
        while more() and time.monotonic() < deadline:
            if cap is not None and total >= cap:
                got["stopped"] = f"budget {cap} reached"
                break
            if fr is not None and (why := fr.stop(con)):
                got["stopped"] = why
                break
            batch = store.pop(con, 1)
            if not batch and not looked:  # a company site's dead /blog guess
                looked = True
                if n := rescope.find_sections(
                    con, site, get, today.isoformat(), log, deadline, fr
                ):
                    got["queued"] += n
                    continue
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
                store.mark(con, url, "robots", today.isoformat(), "robots")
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
            inflight.hold(con, q)  # never hold the write lock over a read
            asked = time.monotonic()  # the pause counts from the request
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
                    expected=PAGE_ERRORS,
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
                if why == "empty":  # read, and nothing there (a lone chart)
                    store.mark(con, url, "empty", today.isoformat(), "empty")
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
                            expected=PAGE_ERRORS,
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
                elif why == "short" and (
                    _reader_empty(url, site)
                    or (url not in bookmarked and guess.guessed(con, url, q["via"]))
                ):
                    # a guessed path with an empty answer: no page there; or
                    # the site's reader (LeetCode, GitHub ...) read the page
                    # and found nothing: empty, not a failure to retry
                    store.mark(con, url, "empty", today.isoformat(), "empty")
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
                store.mark(con, url, "empty", today.isoformat(), "empty")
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
                    report.exception("study-sites", "crawl", miss, expected=PAGE_ERRORS)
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
                from workgraph.agents.study.siteindex import (
                    practice as siteindex_practice,
                )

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
            # at most one page per ``pause`` seconds: the time the page took
            # to download counts, so a 1.5 s answer is not followed by a full
            # second of idle (2.8 s a page on simonwillison.net, 2026-12-23)
            if pause and (wait := pause - (time.monotonic() - asked)) > 0:
                time.sleep(wait)
        inflight.clear(con)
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
