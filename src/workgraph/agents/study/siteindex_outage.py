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
import sqlite3
from collections.abc import Callable
from typing import Any

from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import norm_url

STREAK = 3  # network failures in a row that mean "offline"
RESEED_MAX_DAYS = 32
# failed statuses worth one more try on an empty site ("robots" stays out)
REREAD = ("gone", "network", "blocked", "short", "signin", "premium")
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
            store.enqueue(con, q["url"], q["depth"], q["prio"], q["via"])
        n = len(self.rows)
        self.rows.clear()
        return n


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
