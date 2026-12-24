"""Keep a passing outage from emptying a site in the website index.

A DNS failure or a dropped connection means the Mac is offline (or DNS
hiccuped), not that the website is gone: ``siteindex_alive`` decides dead
hosts over two rounds. Two guards, used by ``siteindex_crawl.crawl``:

- ``Outage``: ``STREAK`` network failures in a row stop the run and put those
  pages back in the queue, so one offline minute does not mark a whole site.
- ``reseed``: a site with no readable page and nothing queued gets its failed
  pages queued again, waiting 1, 2, 4 ... ``RESEED_MAX_DAYS`` days between tries.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from collections.abc import Callable
from typing import Any

from workgraph.agents.study.siteindex import lifecycle, store
from workgraph.agents.study.siteindex.extract import norm_url

STREAK = 3  # network failures in a row that mean "offline"
# empty or blocked pages in a row that mean "the site is refusing us now":
# dropbox.tech sent 133 near-empty answers in one run on 2026-12-09 and every
# article left the queue as "short" for good (2026-12-11)
BURST = 8
BURST_STOPPED = "empty or blocked pages in a row: put back for the next run"
RESEED_MAX_DAYS = lifecycle.RETRIES["reseed"].waits[-1]
# failed statuses worth one more try on an empty site ("robots" stays out)
REREAD = lifecycle.RETRIES["reseed"].states
# one site's network errors, not yet a verdict on the internet: the run probes
# it next and logs "unreachable" (this site) or "the internet is down"
STOPPED = "network errors in a row: pages put back in the queue for the next run"


class Outage:
    """Counts network failures in a row during one crawl."""

    def __init__(self, streak: int = STREAK) -> None:
        self.streak = streak
        self.rows: list[sqlite3.Row] = []

    def hit(self, q: sqlite3.Row) -> bool:
        """Record a network failure; True when the run should stop."""
        self.rows.append(q)
        return len(self.rows) >= self.streak

    def clear(self) -> None:
        self.rows.clear()

    def requeue(self, con: sqlite3.Connection) -> int:
        for q in self.rows:
            prio = q["prio"]
            if q["via"] == "retry":  # put back: no longer ahead of new links
                prio = min(prio, RETRY_PRIO)
            store.enqueue(con, q["url"], q["depth"], prio, q["via"])
        n = len(self.rows)
        self.rows.clear()
        return n


BLOCKED_PER_RUN = lifecycle.RETRIES[
    "blocked"
].per_run  # blocked pages of a site queued again per run
BLOCKED_EVERY = lifecycle.RETRIES["blocked"].waits[
    0
]  # days between tries of one blocked page
# After ``BLOCKED_TRIES`` weekly tries (feed, API and archive all missed every
# time) a page the goal does not want is given up (``gaveup``, not a
# failure); a goal page is tried monthly. Before 2026-12-13 a blocked page
# was retried weekly for ever and counted as a failure for ever (374 pages).
BLOCKED_TRIES: int = lifecycle.RETRIES["blocked"].tries or 0
BLOCKED_GOAL_EVERY = lifecycle.RETRIES["blocked"].goal_every
BLOCKED_META = "retry_blocked"  # {url: weekly tries so far}
# listings of a blocked site: their archive copies are empty (Medium /tagged/)
_LISTING = re.compile(
    r"/(?:tags?|tagged|topics?|category|categories|archive|search)(?:/|$)"
)


# A site whose recent retries mostly read again failed in passing (levels.fyi
# 1,427 pages on one bad day, dropbox.tech 121): at 20 a run its pages took
# months to come back (2026-12-12). Such a site queues ``HEALING_PER_RUN``.
HEALING_DAYS = 7
HEALING_MIN = 3  # retries read in that window before the share counts
HEALING_SHARE = 0.6
HEALING_PER_RUN = lifecycle.HEALING_PER_RUN
RETRY_PRIO = 0.5  # a retried page the goal inventory does not list
# A page that failed in passing goes before the new links of its site (their
# goal priority is 0.3-0.95), still after bookmarks (3.0) and home (2.5): at
# its plain goal priority it waited behind every new link and never came back
# (neetcode.io: 55 retries queued, 0 read in a run, 2026-12-12). Bot-blocked
# pages keep their plain priority, so a blocked blog still reads new posts.
RETRY_BONUS = 1.0


def healing(con: sqlite3.Connection, today: dt.date) -> bool:
    """Did most of this site's retries of the last ``HEALING_DAYS`` read?"""
    since = (today - dt.timedelta(days=HEALING_DAYS)).isoformat()
    ok, n = con.execute(
        "SELECT SUM(status='ok'), COUNT(*) FROM pages WHERE via='retry' AND fetched>=?",
        (since,),
    ).fetchone()
    return int(n or 0) >= HEALING_MIN and int(ok or 0) / int(n) >= HEALING_SHARE


def _prio(con: sqlite3.Connection, url: str) -> float:
    """A retried page keeps the goal priority its link was given, so a page
    the goal wants is not read after every new link (``RETRY_PRIO`` else)."""
    try:
        r = con.execute("SELECT est FROM inventory WHERE url=?", (url,)).fetchone()
    except sqlite3.OperationalError:  # an index from before the inventory
        return RETRY_PRIO
    return max(RETRY_PRIO, float(r[0])) if r and r[0] is not None else RETRY_PRIO


def settle_blocked(con: sqlite3.Connection, base: str, probes: tuple[str, ...]) -> int:
    """Mark ``gone`` the blocked pages no retry can read, so they stop
    counting as failures for ever (2026-12-12: 220 guessed pages, 982
    listings): a guessed start page (``/course``, ``/cheatsheet`` ...) that
    mostly never existed (tech.instacart.com/course has no archive copy), and
    a listing (``/tagged/...``), never retried because its archive copy is
    empty; the site's feed and sitemap still list its posts. A bookmark stays
    (it is tried daily). Returns pages marked."""
    from urllib.parse import urljoin

    guessed = {norm_url(urljoin(base, p)) for p in probes}
    urls = [
        u
        for (u,) in con.execute(
            "SELECT url FROM pages WHERE status='blocked' AND bookmarked=0"
        ).fetchall()
        if u in guessed or _LISTING.search(u.split("?")[0])
    ]
    for u in urls:
        lifecycle.move(con, u, "gone", "settle_blocked")
        # any queue row: a guessed page put back by a blocked burst keeps its
        # ``well-known`` via, so it was read (and blocked) again every run and
        # used up the burst before any real post (blog.palantir.com, 2026-12-13)
        con.execute("DELETE FROM queue WHERE url=?", (u,))
    return len(urls)


def settle_bad_urls(con: sqlite3.Connection) -> int:
    """Failed or queued pages saved under an address ``norm_url`` now writes
    differently (a backslash from a script: infoq.com ``.../\\\\\\``, 2026-12-12)
    or that is a script's empty value (``/undefined``) or a doubled path
    (``_JUNK``): the failed page is marked ``duplicate`` (not a failure), its
    proper address queued when it is new; a page read under a junk address is
    a ``duplicate`` out of search. Returns pages and queue rows repaired."""
    marks = ",".join("?" * (len(FAILED) + 1))
    n = 0
    rows = con.execute(
        f"SELECT url, depth FROM pages WHERE status IN ({marks}) AND bookmarked=0",
        (*FAILED, "blocked"),
    ).fetchall()
    for url, depth in rows:
        fixed = norm_url(url)
        junk = bool(_JUNK.search(url.split("?")[0]))
        if fixed == url and not junk:
            continue
        lifecycle.move(con, url, "duplicate", "settle_bad_url")
        store.done(con, url)
        if not junk and store.page(con, fixed) is None:
            store.enqueue(con, fixed, int(depth or 1), RETRY_PRIO, "retry")
        n += 1
    # a page read under a junk address: a copy of another page, out of search
    for (url,) in con.execute(
        "SELECT url FROM pages WHERE status='ok' AND bookmarked=0"
    ).fetchall():
        if _JUNK.search(url.split("?")[0]):
            lifecycle.move(con, url, "duplicate", "settle_bad_url")
            con.execute("DELETE FROM fts WHERE url=?", (url,))
            store.clear_derived(con, url)
            n += 1
    queued = con.execute("SELECT url, depth, prio, via FROM queue").fetchall()
    for url, depth, prio, via in queued:
        fixed = norm_url(url)
        junk = bool(_JUNK.search(url.split("?")[0]))
        if fixed == url and not junk:
            continue
        store.done(con, url)
        if not junk and store.page(con, fixed) is None:
            store.enqueue(con, fixed, int(depth or 1), float(prio or 0), str(via))
        n += 1
    return n


# a script's empty value in a link path (bugfree.ai /course/undefined), or a
# run of 2+ path segments written twice: a relative link resolved without the
# page's <base href> (6figr.com /in/salary/in/salary/..., 2026-12-20); one
# repeated segment (/docs/docs/) can be a real address and stays
# a script's empty value, a doubled path, or a typo'd link joined as a path
# ("/blog/(https:/levels.fyi/standard)", 2026-12-23: never a page)
_JUNK = re.compile(
    r"/(?:undefined|null|NaN)(?:/|$)|(/[^/]+/[^/]+)\1(?:/|$)|.https?:/(?!/)"
)


def settle_offscope(con: sqlite3.Connection, in_scope: Callable[[str], bool]) -> int:
    """Mark ``offscope`` (not a failure, never retried) the failed pages the
    crawl no longer reads (a job listing: levels.fyi had 1,261 failed
    internship pages, 2026-12-12); such links leave the queue too. A page
    that was read stays as it is. Returns failed pages marked."""
    marks = ",".join("?" * (len(FAILED) + 1))
    urls = [
        u
        for (u,) in con.execute(
            f"SELECT url FROM pages WHERE status IN ({marks}) AND bookmarked=0",
            (*FAILED, "blocked"),
        ).fetchall()
        if not in_scope(u)
    ]
    for u in urls:
        lifecycle.move(con, u, "offscope", "settle_offscope")
        con.execute("DELETE FROM queue WHERE url=?", (u,))
    for (u,) in con.execute("SELECT url FROM queue").fetchall():
        if not in_scope(u):  # a link queued before it went out of scope
            store.done(con, u)
    return len(urls)


def retry_blocked(
    con: sqlite3.Connection, today: dt.date, goal_unlimited: bool = False
) -> int:
    """Queue again up to ``BLOCKED_PER_RUN`` pages a bot block refused at
    least ``BLOCKED_EVERY`` days ago (not listings); the crawl reads them
    from the Internet Archive when the block holds. Before, a blocked page
    left the queue for good: whole Medium-hosted engineering blogs
    (tech.instacart.com 376 pages, blog.flipkart.tech 370) were lost after
    one blocked run (2026-12-11). A site whose retries read (``healing``)
    queues ``HEALING_PER_RUN``. After ``BLOCKED_TRIES`` weekly tries a page
    the goal does not want becomes ``gaveup``; a goal page (and a bookmark)
    keeps being tried, goal pages every ``BLOCKED_GOAL_EVERY`` days.
    ``goal_unlimited``: goal pages are not counted against the cap (every
    one that is due is queued). Returns pages queued."""
    since = (today - dt.timedelta(days=BLOCKED_EVERY)).isoformat()
    rows = con.execute(
        "SELECT url, depth, bookmarked, fetched FROM pages WHERE status='blocked' "
        "AND fetched <= ? AND url NOT IN (SELECT url FROM queue) "
        "ORDER BY fetched, url",
        (since,),
    ).fetchall()
    # a page that is no longer blocked starts again from its first try; one
    # still waiting in the queue keeps its count (as in ``retry_failed``)
    still = {r[0] for r in con.execute("SELECT url FROM pages WHERE status='blocked'")}
    tries = {
        str(k): int(v)
        for k, v in (store.get_meta(con, BLOCKED_META) or {}).items()
        if str(k) in still
    }
    cap = HEALING_PER_RUN if rows and healing(con, today) else BLOCKED_PER_RUN
    n = 0
    for url, depth, bookmarked, fetched in rows:
        if n >= cap and not (goal_unlimited and goal_page(con, url)):
            continue
        if _LISTING.search(url.split("?")[0]):
            continue
        done = tries.get(url, 0)
        if done >= BLOCKED_TRIES and not bookmarked:
            if not goal_page(con, url):
                # blocked every week for a month, and the goal does not want
                # it: stop (it comes back monthly once a later goal wants it)
                lifecycle.move(con, url, "gaveup", "give_up")
                tries.pop(url, None)
                continue
            last = _day(fetched)
            if last is not None and (today - last).days < BLOCKED_GOAL_EVERY:
                continue  # a goal page: monthly after its weekly tries
        store.enqueue(con, url, int(depth or 1), _prio(con, url), "retry")
        tries[url] = done + 1
        n += 1
    store.set_meta(con, BLOCKED_META, tries)
    return n


# Passing failures of an ordinary page (not a bookmark, which is tried daily;
# not "gone"/"robots", which stay): before 2026-12-12 such a page on a site
# with good pages was never tried again (1,530 "short", 585 "network" and 92
# "signin" pages across 321 sites). Each page waits 1, 7, then 30 days after
# its last try, at most ``FAILED_TRIES`` times; ``FAILED_PER_RUN`` per run so
# new pages still lead.
FAILED = lifecycle.RETRIES["failed"].states
FAILED_WAITS = lifecycle.RETRIES["failed"].waits
FAILED_TRIES: int = lifecycle.RETRIES["failed"].tries or 0
FAILED_PER_RUN = lifecycle.RETRIES["failed"].per_run
FAILED_META = "retry_failed"  # {url: tries so far}


def goal_page(con: sqlite3.Connection, url: str) -> bool:
    """Does the latest goal want ``url``? Its link's goal estimate (scored
    again on every goal change, ``siteindex_frontier.rescore``) is at the bar
    that keeps a link in the queue."""
    from workgraph.agents.study.siteindex.score import QUEUE_MIN

    try:
        r = con.execute("SELECT est FROM inventory WHERE url=?", (url,)).fetchone()
    except sqlite3.OperationalError:  # an index from before the inventory
        return False
    return bool(r and r[0] is not None and float(r[0]) >= QUEUE_MIN)


def retry_failed(
    con: sqlite3.Connection, today: dt.date, goal_unlimited: bool = False
) -> int:
    """Queue again up to ``FAILED_PER_RUN`` pages that failed in passing
    (``FAILED``) on a site that has a readable page, backing off per page
    (``FAILED_WAITS``); ``HEALING_PER_RUN`` when the site's retries read
    (``healing``). After ``FAILED_TRIES`` a goal page (``goal_page``) is
    tried again every ``FAILED_WAITS[-1]`` days; any other page is given up
    (``gaveup``), and comes back monthly once a later goal wants it. An empty
    site is left to ``reseed``. ``goal_unlimited``: goal pages are not
    counted against the cap. Returns pages queued."""
    from workgraph.agents.study.siteindex.score import QUEUE_MIN

    if not con.execute("SELECT 1 FROM pages WHERE status='ok' LIMIT 1").fetchone():
        return 0
    marks = ",".join("?" * len(FAILED))
    goal_sql = "SELECT url FROM inventory WHERE est>=?"
    rows = con.execute(
        f"SELECT url, depth, fetched, status FROM pages WHERE (status IN ({marks}) "
        f"OR (status='gaveup' AND url IN ({goal_sql}))) "
        "AND bookmarked=0 AND url NOT IN (SELECT url FROM queue) "
        "ORDER BY fetched, url",
        (*FAILED, QUEUE_MIN),
    ).fetchall()
    tries: dict[str, int] = {
        str(k): int(v) for k, v in (store.get_meta(con, FAILED_META) or {}).items()
    }
    # a page that is no longer failing starts again from its first wait; a
    # page still waiting in the queue for its retry keeps its count (before
    # 2026-12-13 the 10-minute job reset it, so no page ever passed try 1)
    still = {
        r[0]
        for r in con.execute(
            f"SELECT url FROM pages WHERE (status IN ({marks}) OR status='gaveup') "
            "AND bookmarked=0",
            FAILED,
        )
    }
    tries = {u: n for u, n in tries.items() if u in still}
    cap = HEALING_PER_RUN if rows and healing(con, today) else FAILED_PER_RUN
    n = 0
    for url, depth, fetched, status in rows:
        if n >= cap and not (goal_unlimited and goal_page(con, url)):
            continue
        done = max(tries.get(url, 0), FAILED_TRIES if status == "gaveup" else 0)
        last = _day(fetched)
        if done >= FAILED_TRIES and not goal_page(con, url):
            # every try failed over 38 days and the goal does not want it: stop
            lifecycle.move(con, url, "gaveup", "give_up")
            continue
        if last is None:
            continue
        if (today - last).days < FAILED_WAITS[min(done, len(FAILED_WAITS) - 1)]:
            continue
        store.enqueue(con, url, int(depth or 1), _prio(con, url) + RETRY_BONUS, "retry")
        tries[url] = done + 1
        n += 1
    store.set_meta(con, FAILED_META, tries)
    return n


def retry_now(con: sqlite3.Connection) -> int:
    """Queue every failed page again now (``study site retry``): passing
    failures (``FAILED``) and bot blocks (not listings), with no wait or
    per-run cap; the next crawl reads them through the same fallbacks
    (study browser, the site's feed, the Internet Archive). Returns pages
    queued."""
    marks = ",".join("?" * (len(FAILED) + 1))
    rows = con.execute(
        f"SELECT url, depth, status FROM pages WHERE status IN ({marks}) "
        "AND url NOT IN (SELECT url FROM queue) ORDER BY fetched, url",
        (*FAILED, "blocked"),
    ).fetchall()
    n = 0
    for url, depth, status in rows:
        if _LISTING.search(url.split("?")[0]):
            continue  # a blocked listing has no archive copy (settle_blocked)
        bonus = RETRY_BONUS if status in FAILED else 0.0
        store.enqueue(con, url, int(depth or 1), _prio(con, url) + bonus, "retry")
        n += 1
    return n


class Burst(Outage):
    """Counts empty (``short``) or blocked pages in a row during one crawl:
    at ``BURST`` the site stops for this run and those pages go back in the
    queue (the site was refusing us, the pages are not empty)."""

    def __init__(self, streak: int = BURST) -> None:
        super().__init__(streak)


def _day(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def reseed(
    con: sqlite3.Connection,
    site: dict[str, Any],
    today: dt.date,
    log: Callable[[str], None] = lambda m: None,
) -> int:
    """Queue again the failed pages of a seeded site that has no readable page
    and an empty queue (back-off between tries); returns pages queued."""
    seeded = _day(store.get_meta(con, "seeded"))
    if seeded is None:
        return 0
    if con.execute("SELECT 1 FROM pages WHERE status='ok' LIMIT 1").fetchone():
        return 0
    if con.execute("SELECT 1 FROM queue LIMIT 1").fetchone():
        return 0
    last = store.get_meta(con, "reseed") or {}
    tries = int(last.get("n") or 0)
    since = _day(last.get("day")) or seeded
    if (today - since).days < min(2**tries, RESEED_MAX_DAYS):
        return 0
    marks = "?" * len(REREAD)
    rows = con.execute(
        f"SELECT url FROM pages WHERE status IN ({','.join(marks)})", REREAD
    ).fetchall()
    home = norm_url(site["url"]) if site.get("url") else ""
    seeds = {norm_url(u) for u in site.get("seeds") or []}
    for (url,) in rows:
        if url in seeds:
            store.enqueue(con, url, 0, 3.0, "bookmark")
        elif url == home:
            store.enqueue(con, url, 0, 2.5, "home")
        else:
            store.enqueue(con, url, 1, 1.8, "well-known")
    if home and not any(r[0] == home for r in rows):
        store.enqueue(con, home, 0, 2.5, "home")
    store.set_meta(con, "reseed", {"day": today.isoformat(), "n": tries + 1})
    queued = len(rows) + int(bool(home) and not any(r[0] == home for r in rows))
    log(
        f"site {site.get('host', '')}: nothing readable yet, "
        f"{queued} pages queued again (try {tries + 1})"
    )
    return queued


WAIT_EVERY_S = 15.0  # how often a run checks whether the internet is back
PROBE_TIMEOUT_S = 5.0
# public, always-on hosts: any one answering means the internet works
PROBE_HOSTS = (("one.one.one.one", 443), ("dns.google", 443), ("www.apple.com", 443))


def internet_up(hosts: tuple[tuple[str, int], ...] = PROBE_HOSTS) -> bool:
    """Does this Mac reach the internet (DNS and a TCP connection to any of
    ``hosts``)? A single site being down does not count."""
    import socket

    for host, port in hosts:
        try:
            with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S):
                return True
        except OSError:
            continue
    return False


def wait_online(
    deadline: float,
    probe: Callable[[], bool] = internet_up,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> bool:
    """Wait until the internet is back or ``deadline`` (``time.monotonic()``);
    True when it is back."""
    import time

    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    while clock() < deadline:
        if probe():
            return True
        sleep(min(WAIT_EVERY_S, max(0.0, deadline - clock())))
    return probe()


SETTLE_S = 60.0  # a Mac that just woke or changed network can take this long


def internet_up_settled(
    wait_s: float = SETTLE_S,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> bool:
    """``internet_up``, but a "no" is asked again for up to ``wait_s``.

    Scheduled runs start the moment the Mac wakes or the network changes, when
    DNS may not answer for a few seconds: one instant "no" made the bookmark
    reader stop as "offline" while the same run read pages a minute later
    (2026-12-09 15:37:36 offline, 15:38:55 online)."""
    import time

    clock = clock or time.monotonic
    return internet_up() or wait_online(clock() + wait_s, internet_up, sleep, clock)
