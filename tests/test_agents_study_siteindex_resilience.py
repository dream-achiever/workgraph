# SPDX-License-Identifier: Apache-2.0
"""Site index resilience (2026-12-11): a burst of empty or blocked pages
stops the site and keeps the pages queued, a refused TLS certificate is its
own status (not "offline") and the study Chrome reads the page instead, and
a site unreachable for days rests instead of costing every run."""

from __future__ import annotations

import datetime as dt
import ssl
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import LONG, FakeWeb, _http, _page
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_http as http
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_render as render
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 11)
H = "https://burst.example.org"
SITEMAP = (
    b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/'
    b'sitemap/0.9"></urlset>'
)
EMPTY = b"<html><head><title>Post</title></head><body>wait</body></html>"


class Web(FakeWeb):
    """``FakeWeb`` whose missing pages raise a 404 with no open body."""

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        if url not in self.pages:
            self.calls.append((url, dict(private or {})))
            raise urllib.error.HTTPError(url, 404, "x", {}, None)  # type: ignore[arg-type]
        return super().__call__(url, private)


def _site(seeds: list[str]) -> dict[str, Any]:
    host = seeds[0].split("/")[2]
    return {
        "host": host,
        "url": f"https://{host}/",
        "seeds": seeds,
        "whole": True,
        "home": False,
        "bookmarks": 0,
    }


def _cert() -> urllib.error.URLError:
    return urllib.error.URLError(
        ssl.SSLCertVerificationError(
            1, "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer"
        )
    )


# ------------------------------------------------------------------ burst
def test_a_burst_of_empty_pages_stops_the_site_and_keeps_them_queued(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    urls = [f"{H}/post/{i}" for i in range(20)]
    web = Web(
        {f"{H}/robots.txt": b"User-agent: *\n", f"{H}/sitemap.xml": SITEMAP}
        | {u: EMPTY for u in urls}
    )
    got = crawl.crawl(paths, _site(urls), max_pages=50, get=web, pause=0, today=DAY)
    assert got["stopped"] == outage.BURST_STOPPED
    with store.connect(paths, "burst.example.org", create=False) as con:
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    # the 8 tried go back in the queue (like ``Outage``), the 12 never left it
    assert set(urls) <= queued
    assert sum(u.startswith(f"{H}/post/") for u, _ in web.calls) == outage.BURST


def test_a_few_empty_pages_between_good_ones_do_not_stop_the_site(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    urls = [f"{H}/post/{i}" for i in range(12)]
    pages: dict[str, Any] = {
        f"{H}/robots.txt": b"User-agent: *\n",
        f"{H}/sitemap.xml": SITEMAP,
    }
    for i, u in enumerate(urls):  # every 3rd page is real
        pages[u] = (
            _page(f"Raft {i}", f"<h1>Raft part {i}</h1><p>{LONG}</p>")
            if i % 3 == 2
            else EMPTY
        )
    got = crawl.crawl(
        paths, _site(urls), max_pages=50, get=Web(pages), pause=0, today=DAY
    )
    assert got["stopped"] != outage.BURST_STOPPED
    assert got["read"] == 4
    with store.connect(paths, "burst.example.org", create=False) as con:
        short = con.execute("SELECT COUNT(*) FROM pages WHERE status='short'")
        assert short.fetchone()[0] == 8


def test_blocked_pages_with_no_archive_copy_stop_as_a_burst(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    urls = [f"{H}/post/{i}" for i in range(outage.BURST)]
    web = Web(
        {f"{H}/robots.txt": b"User-agent: *\n", f"{H}/sitemap.xml": SITEMAP}
        | {u: _http(u, 403) for u in urls}
    )
    got = crawl.crawl(paths, _site(urls), max_pages=50, get=web, pause=0, today=DAY)
    assert got["stopped"] == outage.BURST_STOPPED
    with store.connect(paths, "burst.example.org", create=False) as con:
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    assert set(urls) <= queued


# -------------------------------------------------------------------- tls
def test_a_refused_certificate_is_tls_not_network() -> None:
    assert http.cert_error(_cert())
    assert crawl._status(_cert()) == "tls"
    assert not http.cert_error(urllib.error.URLError("nodename nor servname"))
    assert crawl._status(urllib.error.URLError("timed out")) == "network"
    assert "tls" in outage.REREAD and "tls" not in crawl.RETRY


def test_tls_failures_do_not_stop_the_run_as_offline(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    urls = [f"https://tls.example.org/p/{i}" for i in range(4)]
    web = Web(
        {
            "https://tls.example.org/robots.txt": b"User-agent: *\n",
            "https://tls.example.org/sitemap.xml": SITEMAP,
        }
        | {u: _cert() for u in urls}
    )
    got = crawl.crawl(paths, _site(urls), max_pages=10, get=web, pause=0, today=DAY)
    assert got["stopped"] != outage.STOPPED
    with store.connect(paths, "tls.example.org", create=False) as con:
        st = {
            r[0] for r in con.execute("SELECT status FROM pages WHERE url LIKE '%/p/%'")
        }
    assert st == {"tls"}


class _Rend(render.Renderer):
    def __init__(self) -> None:  # no Chrome: render() is stubbed
        self.extra: tuple[str, ...] = ()
        self.log = lambda m: None
        self.done: list[str] = []

    def ready(self) -> bool:
        return True

    def render(self, url: str) -> bytes:
        self.done.append(url)
        return b"<html>rendered</html>"


def test_the_browser_reads_a_page_whose_certificate_python_refuses() -> None:
    r = _Rend()

    def base(url: str) -> bytes:
        raise _cert()

    get = r.wrap({"host": "tls.example.org"}, base)
    assert get("https://tls.example.org/a") == b"<html>rendered</html>"
    assert r.done == ["https://tls.example.org/a"]


def test_other_download_errors_still_raise_through_the_renderer() -> None:
    r = _Rend()

    def base(url: str) -> bytes:
        raise urllib.error.URLError("timed out")

    with pytest.raises(urllib.error.URLError):
        r.wrap({"host": "x.example.org"}, base)("https://x.example.org/a")
    assert r.done == []


# ------------------------------------------------------------ unreachable
def test_a_site_unreachable_for_days_rests_and_comes_back(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    s = {"host": "dead.example.org"}
    with store.connect(paths, "dead.example.org"):
        pass
    for i in range(run.UNREACHABLE_REST):
        day = DAY + dt.timedelta(days=i)
        assert not run._resting(paths, s, day)
        run._mark_unreachable(paths, s, day)
        run._mark_unreachable(paths, s, day)  # twice the same day counts once
    last = DAY + dt.timedelta(days=run.UNREACHABLE_REST - 1)
    with store.connect(paths, "dead.example.org", create=False) as con:
        assert store.get_meta(con, "unreachable_days") == run.UNREACHABLE_REST
    assert run._resting(paths, s, last)  # 1 day of rest
    assert not run._resting(paths, s, last + dt.timedelta(days=1))
    run._mark_unreachable(paths, s, last + dt.timedelta(days=1))  # fails again
    assert run._resting(paths, s, last + dt.timedelta(days=2))  # now 2 days
    assert not run._resting(paths, s, last + dt.timedelta(days=3))
    run._reached(paths, s, {"read": 3})  # a page read: the run of failures ends
    assert not run._resting(paths, s, last + dt.timedelta(days=1))


def test_a_site_with_one_or_two_bad_days_never_rests(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    s = {"host": "flaky.example.org"}
    with store.connect(paths, "flaky.example.org"):
        pass
    run._mark_unreachable(paths, s, DAY)
    run._mark_unreachable(paths, s, DAY + dt.timedelta(days=1))
    assert not run._resting(paths, s, DAY + dt.timedelta(days=1))
    assert not run._resting(paths, {"host": "never.example.org"}, DAY)


# ------------------------------------------------------ blocked come back
def test_blocked_pages_are_queued_again_weekly_and_read_from_the_archive(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    art, tag = f"{H}/post/raft", f"{H}/tagged/raft"
    old = (DAY - dt.timedelta(days=outage.BLOCKED_EVERY)).isoformat()
    recent = (DAY - dt.timedelta(days=1)).isoformat()
    with store.connect(paths, "burst.example.org") as con:
        store.set_meta(con, "seeded", "2026-11-01")
        con.execute(
            "INSERT INTO pages(url, status, title, kind, section, fetched, depth) "
            "VALUES (?, 'ok', 'Home', 'page', '', ?, 0)",
            (f"{H}/", DAY.isoformat()),
        )
        for u, day in ((art, old), (tag, old), (f"{H}/post/new", recent)):
            con.execute(
                "INSERT INTO pages(url, status, fetched, depth) "
                "VALUES (?, 'blocked', ?, 1)",
                (u, day),
            )
        assert outage.retry_blocked(con, DAY) == 1  # not the listing, not recent
        assert outage.retry_blocked(con, DAY) == 0  # already queued
        con.execute("DELETE FROM queue")
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            art: _http(art, 403),
            f"{crawl.WAYBACK}{art}": _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>"),
        }
    )
    site = _site([f"{H}/"])
    got = crawl.crawl(paths, site, max_pages=10, get=web, pause=0, today=DAY)
    assert got["archived"] == 1
    with store.connect(paths, "burst.example.org", create=False) as con:
        row = store.page(con, art)
        assert row is not None and row["status"] == "ok" and row["archived"] == 1


def test_retry_blocked_takes_at_most_its_share_per_run(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "many.example.org") as con:
        for i in range(outage.BLOCKED_PER_RUN + 5):
            con.execute(
                "INSERT INTO pages(url, status, fetched, depth) "
                "VALUES (?, 'blocked', '2026-11-01', 1)",
                (f"https://many.example.org/p/{i}",),
            )
        assert outage.retry_blocked(con, DAY) == outage.BLOCKED_PER_RUN
        assert outage.retry_blocked(con, DAY) == 5


def test_an_empty_bookmarked_page_is_read_from_the_archive(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    mark = f"{H}/tagged/scalability"  # a seed is a bookmarked page
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            mark: EMPTY,  # "Redirecting..." placeholder
            f"{crawl.WAYBACK}{mark}": _page(
                "Scalability", f"<h1>Clones</h1><p>{LONG}</p>"
            ),
        }
    )
    got = crawl.crawl(paths, _site([mark]), max_pages=10, get=web, pause=0, today=DAY)
    assert got["archived"] == 1
    with store.connect(paths, "burst.example.org", create=False) as con:
        row = store.page(con, mark)
        assert row is not None and row["status"] == "ok" and row["archived"] == 1


# --------------------------------------------------------- retry failed pages


def _failed(con: Any, url: str, status: str, day: dt.date, bookmarked: int = 0) -> None:
    con.execute(
        "INSERT INTO pages(url, status, fetched, depth, bookmarked) "
        "VALUES (?, ?, ?, 1, ?)",
        (url, status, day.isoformat(), bookmarked),
    )


def _with_home(con: Any) -> None:
    con.execute(
        "INSERT INTO pages(url, status, title, kind, section, fetched, depth) "
        "VALUES (?, 'ok', 'Home', 'page', '', ?, 0)",
        (f"{H}/", DAY.isoformat()),
    )


def test_passing_failures_are_queued_again_and_gone_or_robots_stay(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    old = DAY - dt.timedelta(days=1)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        for st in ("short", "network", "tls", "signin", "gone", "robots", "premium"):
            _failed(con, f"{H}/p/{st}", st, old)
        _failed(con, f"{H}/p/mark", "short", old, bookmarked=1)  # tried daily already
        _failed(con, f"{H}/p/today", "network", DAY)  # failed today: waits a day
        assert outage.retry_failed(con, DAY) == 4
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert queued == {f"{H}/p/{s}" for s in ("short", "network", "tls", "signin")}
        assert outage.retry_failed(con, DAY) == 0  # already queued


def test_a_failed_page_backs_off_1_7_30_days_then_stops(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/p/flaky"
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        day = DAY
        _failed(con, url, "short", day)
        for wait in (*outage.FAILED_WAITS, outage.FAILED_WAITS[-1]):
            assert outage.retry_failed(con, day + dt.timedelta(days=wait - 1)) == 0
            day = day + dt.timedelta(days=wait)
            assert outage.retry_failed(con, day) == 1
            con.execute("DELETE FROM queue")
            store.mark(con, url, "short", day.isoformat())  # the try failed again
        assert outage.retry_failed(con, day + dt.timedelta(days=365)) == 0
        page = store.page(con, url)
        assert page is not None and page["status"] == "gaveup"  # not a failure


def _fail_every_try(con: Any, url: str, start: dt.date) -> dt.date:
    """Run the 1-7-30 back-off with every retry failing; the day after."""
    day = start
    for wait in (*outage.FAILED_WAITS, outage.FAILED_WAITS[-1]):
        day = day + dt.timedelta(days=wait)
        assert outage.retry_failed(con, day) == 1
        con.execute("DELETE FROM queue")
        store.mark(con, url, "short", day.isoformat())
    return day


def test_a_goal_page_is_retried_monthly_instead_of_given_up(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/p/wanted"
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, url, "short", DAY)
        con.execute("INSERT INTO inventory(url, est) VALUES (?, 0.8)", (url,))
        day = _fail_every_try(con, url, DAY)
        last = outage.FAILED_WAITS[-1]
        assert outage.retry_failed(con, day + dt.timedelta(days=last - 1)) == 0
        assert outage.retry_failed(con, day + dt.timedelta(days=last)) == 1
        page = store.page(con, url)
        assert page is not None and page["status"] == "short"  # never gaveup


def test_a_given_up_page_the_new_goal_wants_is_retried_monthly(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/p/later"
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, url, "short", DAY)
        day = _fail_every_try(con, url, DAY)
        outage.retry_failed(con, day + dt.timedelta(days=365))
        page = store.page(con, url)
        assert page is not None and page["status"] == "gaveup"  # off-goal: stops
        # a goal change scores its link as a goal page: back in, monthly
        con.execute("INSERT INTO inventory(url, est) VALUES (?, 0.8)", (url,))
        later = day + dt.timedelta(days=365 + outage.FAILED_WAITS[-1])
        assert outage.retry_failed(con, later) == 1


def test_a_queued_retry_keeps_its_try_count_until_it_is_read(tmp_path: Path) -> None:
    # the job runs every 10 minutes: retry_failed runs again while the page
    # still waits in the queue; its count must survive, else the back-off
    # never moves past the first wait and the page is never given up
    paths = HubPaths(tmp_path)
    url = f"{H}/p/flaky"
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, url, "short", DAY - dt.timedelta(days=1))
        assert outage.retry_failed(con, DAY) == 1
        outage.retry_failed(con, DAY)  # next run, the page still queued
        assert (store.get_meta(con, outage.FAILED_META) or {}).get(url) == 1


def test_a_page_that_recovers_starts_its_back_off_again(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/p/flaky"
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, url, "network", DAY - dt.timedelta(days=1))
        assert outage.retry_failed(con, DAY) == 1
        con.execute("DELETE FROM queue")
        con.execute("UPDATE pages SET status='ok' WHERE url=?", (url,))
        outage.retry_failed(con, DAY)
        assert url not in (store.get_meta(con, outage.FAILED_META) or {})


def test_retry_failed_takes_at_most_its_share_per_run(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        for i in range(outage.FAILED_PER_RUN + 3):
            _failed(con, f"{H}/p/{i}", "short", DAY - dt.timedelta(days=2))
        assert outage.retry_failed(con, DAY) == outage.FAILED_PER_RUN
        assert outage.retry_failed(con, DAY) == 3


def test_an_empty_site_is_left_to_reseed(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        _failed(con, f"{H}/p/a", "short", DAY - dt.timedelta(days=5))
        assert outage.retry_failed(con, DAY) == 0  # reseed's back-off owns it


def test_the_crawl_reads_a_once_empty_page_again(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    art = f"{H}/post/raft"
    with store.connect(paths, "burst.example.org") as con:
        store.set_meta(con, "seeded", "2026-11-01")
        _with_home(con)
        _failed(con, art, "short", DAY - dt.timedelta(days=1))
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            art: _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>"),
        }
    )
    crawl.crawl(paths, _site([f"{H}/"]), max_pages=10, get=web, pause=0, today=DAY)
    with store.connect(paths, "burst.example.org", create=False) as con:
        row = store.page(con, art)
        assert row is not None and row["status"] == "ok"


# ------------------------------------------------- a site that heals by retry


def _retried(con: Any, n_ok: int, n_bad: int) -> None:
    for i in range(n_ok + n_bad):
        con.execute(
            "INSERT INTO pages(url, status, fetched, depth, via) "
            "VALUES (?, ?, ?, 1, 'retry')",
            (f"{H}/r/{i}", "ok" if i < n_ok else "short", DAY.isoformat()),
        )


def test_a_site_whose_retries_read_queues_many_more(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = DAY - dt.timedelta(days=3)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        for i in range(outage.FAILED_PER_RUN + 30):
            _failed(con, f"{H}/f/{i}", "short", old)
        assert not outage.healing(con, DAY)
        assert outage.retry_failed(con, DAY) == outage.FAILED_PER_RUN
        con.execute("DELETE FROM queue")
        _retried(con, 4, 1)  # 4 of 5 retries read: the failures were passing
        assert outage.healing(con, DAY)
        # all 30 never-tried pages at once (over FAILED_PER_RUN); the first 20
        # wait their 7-day back-off
        assert outage.retry_failed(con, DAY) == 30


def test_a_site_whose_retries_keep_failing_stays_slow(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _retried(con, 1, 4)
        assert not outage.healing(con, DAY)
    with store.connect(HubPaths(tmp_path / "few"), "burst.example.org") as con:
        _retried(con, 2, 0)  # too few retries to judge
        assert not outage.healing(con, DAY)


def test_a_retried_page_keeps_its_goal_priority(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, f"{H}/p/wanted", "short", DAY - dt.timedelta(days=2))
        _failed(con, f"{H}/p/plain", "short", DAY - dt.timedelta(days=2))
        con.execute(
            "INSERT INTO inventory(url, est) VALUES (?, 1.4)", (f"{H}/p/wanted",)
        )
        assert outage.retry_failed(con, DAY) == 2
        prio = dict(con.execute("SELECT url, prio FROM queue").fetchall())
        # ahead of new links (goal 0.3-0.95), in goal order among retries
        assert prio[f"{H}/p/wanted"] == 1.4 + outage.RETRY_BONUS
        assert prio[f"{H}/p/plain"] == outage.RETRY_PRIO + outage.RETRY_BONUS


def test_blocked_pages_no_retry_can_read_are_settled_as_gone(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = dt.date(2026, 11, 1)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, f"{H}/course", "blocked", old)  # a guessed start page
        _failed(con, f"{H}/tagged/kafka", "blocked", old)  # a listing
        _failed(con, f"{H}/tagged/mine", "blocked", old, bookmarked=1)
        _failed(con, f"{H}/blog/real-post", "blocked", old)
        _failed(con, f"{H}/cheatsheet", "short", old)
        store.enqueue(con, f"{H}/tagged/kafka", 1, 0.5, "retry")
        assert outage.settle_blocked(con, f"{H}/", crawl.WELL_KNOWN) == 2
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
        assert st[f"{H}/course"] == "gone" and st[f"{H}/tagged/kafka"] == "gone"
        assert st[f"{H}/tagged/mine"] == "blocked"  # a bookmark: tried daily
        assert st[f"{H}/blog/real-post"] == "blocked"  # a real post: retried
        assert st[f"{H}/cheatsheet"] == "short"  # the study browser may read it
        assert con.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 0
        assert outage.retry_blocked(con, DAY) == 1
        assert outage.settle_blocked(con, f"{H}/", crawl.WELL_KNOWN) == 0


def test_retry_now_queues_every_failure_at_once(tmp_path: Path) -> None:
    """``study site retry``: no wait, no cap; gone, robots and blocked
    listings stay (2026-12-12: 2,663 failed pages across 110 sites)."""
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        for st in ("short", "network", "tls", "signin", "blocked", "gone", "robots"):
            _failed(con, f"{H}/p/{st}", st, DAY)  # failed today: still queued
        _failed(con, f"{H}/tagged/java", "blocked", DAY)  # a listing
        for i in range(outage.HEALING_PER_RUN + 5):
            _failed(con, f"{H}/many/{i}", "short", DAY)
        n = outage.retry_now(con)
        assert n == 5 + outage.HEALING_PER_RUN + 5
        queued = {r[0] for r in con.execute("SELECT url FROM queue WHERE via='retry'")}
        assert f"{H}/p/blocked" in queued and f"{H}/p/gone" not in queued
        assert f"{H}/p/robots" not in queued and f"{H}/tagged/java" not in queued
        assert outage.retry_now(con) == 0  # already queued


def test_a_retry_is_read_even_in_a_saturated_section() -> None:
    from workgraph.agents.study import siteindex_frontier as frontier

    assert "retry" in frontier.FIRST


def test_a_short_post_a_site_reader_kept_is_not_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader site (LeetCode) refuses empty pages itself; a 150-character
    interview question it kept was marked "short" by the crawl (52 pages)."""
    from workgraph.agents.study import bookmarks_readers as readers

    q = "Design a rate limiter for an API gateway. Follow-up: make it distributed. " * 2
    monkeypatch.setattr(
        readers,
        "_lc",
        lambda b: {"topic": {"title": "Uber | LLD", "post": {"content": q}}},
    )
    url = "https://leetcode.com/discuss/post/8642325/uber-lld/"
    site = {"host": "leetcode.com", "url": "https://leetcode.com/", "whole": False,
            "seeds": [url], "bookmarks": 1}  # fmt: skip
    paths = HubPaths(tmp_path)
    crawl.crawl(paths, site, max_pages=5, get=FakeWeb({}), pause=0, today=DAY)
    with store.connect(paths, "leetcode.com") as con:
        row = store.page(con, url)
    assert row is not None and row["status"] == "ok"


def test_job_listings_are_out_of_scope_even_bookmarked() -> None:
    site = {"host": "levels.fyi", "url": "https://www.levels.fyi/", "whole": True,
            "seeds": ["https://www.levels.fyi/jobs/mine"]}  # fmt: skip
    assert not crawl._in_scope("https://www.levels.fyi/internships/AvidXChang/", site)
    assert not crawl._in_scope("https://www.levels.fyi/careers/", site)
    # a job page you bookmarked is never indexed either
    assert not crawl._in_scope("https://www.levels.fyi/jobs/mine", site)
    assert crawl._in_scope("https://www.levels.fyi/blog/negotiation/", site)
    # H-1B salary filings are job-market tables too (they stopped every run)
    assert not crawl._in_scope("https://www.levels.fyi/h1b/software-engineer/", site)
    assert not crawl._in_scope("https://www.levels.fyi/h1b/", site)
    # a blog post about H-1B salaries is still a post
    post = "https://www.levels.fyi/blog/h1b-salaries-accurate.html"
    assert crawl._in_scope(post, site)


def test_failed_out_of_scope_pages_become_offscope_not_failures(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    site = {"host": "burst.example.org", "url": f"{H}/", "whole": True, "seeds": []}
    with store.connect(paths, "burst.example.org") as con:
        _failed(con, f"{H}/internships/acme", "short", DAY)
        _failed(con, f"{H}/blog/post", "short", DAY)
        con.execute(
            "INSERT INTO pages(url, status, fetched, depth) VALUES (?, 'ok', ?, 1)",
            (f"{H}/jobs/read-before", DAY.isoformat()),
        )
        store.enqueue(con, f"{H}/internships/other", 1, 1.0, "link")
        store.enqueue(con, f"{H}/blog/next", 1, 1.0, "link")
        n = outage.settle_offscope(con, lambda u: crawl._in_scope(u, site))
        assert n == 1
        status = dict(con.execute("SELECT url, status FROM pages").fetchall())
        assert status[f"{H}/internships/acme"] == "offscope"
        assert status[f"{H}/blog/post"] == "short"  # in scope: still retried
        assert status[f"{H}/jobs/read-before"] == "ok"  # a read page stays
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert queued == {f"{H}/blog/next"}


def test_job_posts_by_any_name_are_job_pages_but_topic_pages_are_not() -> None:
    from workgraph.agents.study import siteindex_companies as co

    for u in (
        "https://acme.dev/positions/123",
        "https://acme.dev/about/vacancies",
        "https://acme.dev/openings/backend",
        "https://acme.dev/job-postings/42",
        "https://acme.dev/join-us",
        "https://scale.com/careers/4597399005",
    ):
        assert crawl.job_page(u), u
    # a blog's topic page about hiring lists articles, not openings
    assert not co.is_career_page("https://www.scarletink.com/tag/hiring/")
    assert not co.is_career_page("https://gayle.com/blog/category/careers")
    assert not co.is_career_page("https://tech.instacart.com/tagged/hiring")
    # an interview experience is read, not a job page
    assert not crawl.job_page(
        "https://www.glassdoor.com/Interview/Google-Software-Engineer-Interview-Questions-EI_IE9079.0,6_KO7,24.htm"
    )


def test_drop_job_pages_takes_read_and_queued_job_pages_out(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "acme.dev") as con:
        for u in ("https://acme.dev/careers/swe-1", "https://acme.dev/blog/raft"):
            store.enqueue(con, u, 0, 1.0, "link")
            store.mark(con, u, "ok", "2026-12-13")
        store.enqueue(con, "https://acme.dev/jobs/2", 0, 1.0, "link")
        assert crawl.drop_job_pages(con, "2026-12-13") == 1
        assert store.page(con, "https://acme.dev/careers/swe-1")["status"] == "offscope"
        assert store.page(con, "https://acme.dev/blog/raft")["status"] == "ok"
        queued = {u for (u,) in con.execute("SELECT url FROM queue")}
        assert "https://acme.dev/jobs/2" not in queued


def test_every_page_of_a_career_website_is_a_job_page() -> None:
    for u in (
        "https://careers.google.com/teams/ai/",
        "https://jobs.lever.co/acme/3f2a9c1e-0000",
        "https://boards.greenhouse.io/acme",
        "https://acme.wd5.myworkdayjobs.com/en-US/External",
        "https://www.flipkartcareers.com/",
        "https://grab.careers/life-at-grab/",
    ):
        assert crawl.job_page(u), u
    # a career site's blog, a job platform's own site, a normal blog: read
    for u in (
        "https://blog.dayone.careers/amazon-interview-questions/",
        "https://resources.workable.com/hr-terms/what-is-raft",
        "https://www.greenhouse.io/blog/engineering",
        "https://netflixtechblog.com/raft-in-practice",
    ):
        assert not crawl.job_page(u), u


def test_job_pages_in_an_index_never_back_an_answer(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_ground as ground

    paths = HubPaths(tmp_path)
    text = "Consistent hashing spreads keys over nodes. " * 40
    for host, url in (
        ("careers.acme.dev", "https://careers.acme.dev/teams/consistent-hashing"),
        ("acme.dev", "https://acme.dev/jobs/consistent-hashing-engineer"),
        ("blog.acme.dev", "https://blog.acme.dev/consistent-hashing"),
    ):
        with store.connect(paths, host) as con:
            store.save_page(con, {"url": url, "title": "Consistent hashing",
                                  "headings": ["Consistent hashing"],
                                  "text": text, "status": "ok"})  # fmt: skip
    got = {p["url"] for p in ground.pages_for(paths, "Consistent hashing")}
    assert got == {"https://blog.acme.dev/consistent-hashing"}


def test_interview_pages_in_a_careers_section_stay_refused() -> None:
    for u in (
        "https://acme.dev/careers/interview-process",
        "https://careers.google.com/how-we-hire/interview/",
        "https://acme.dev/jobs/interviewing-at-acme",
        "https://jobs.lever.co/acme/3f2a9c1e-0000",
    ):
        assert crawl.job_page(u), u
    # interview experiences outside a careers section are read
    for u in (
        "https://medium.com/acme-eng/my-acme-interview-experience-3f2a",
        "https://www.ambitionbox.com/interviews/google-interview-questions",
        "https://leetcode.com/discuss/interview-experience/123456/google-l4",
        "https://blog.dayone.careers/amazon-interview-questions/",
    ):
        assert not crawl.job_page(u), u


def _blocked(con: Any, url: str, day: dt.date, bookmarked: int = 0) -> None:
    con.execute(
        "INSERT INTO pages(url, status, fetched, depth, bookmarked) "
        "VALUES (?, 'blocked', ?, 1, ?)",
        (url, day.isoformat(), bookmarked),
    )


def _weekly(con: Any, start: dt.date, weeks: int) -> dt.date:
    """Run ``retry_blocked`` once a week; each retry is blocked again."""
    day = start
    for _ in range(weeks):
        day += dt.timedelta(days=outage.BLOCKED_EVERY)
        outage.retry_blocked(con, day)
        con.execute(
            "UPDATE pages SET fetched=? WHERE url IN (SELECT url FROM queue)",
            (day.isoformat(),),
        )
        con.execute("DELETE FROM queue")
    return day


def test_a_blocked_page_no_goal_wants_is_given_up_after_its_weekly_tries(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/post/off-goal"
    with store.connect(paths, "burst.example.org") as con:
        _blocked(con, url, DAY)
        day = _weekly(con, DAY, outage.BLOCKED_TRIES)
        assert store.page(con, url)["status"] == "blocked"  # 4 tries, all blocked
        assert outage.retry_blocked(con, day + dt.timedelta(days=7)) == 0
        assert store.page(con, url)["status"] == "gaveup"  # not a failure now
        assert url not in (store.get_meta(con, outage.BLOCKED_META) or {})


def test_a_blocked_goal_page_is_tried_monthly_not_given_up(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/post/wanted"
    with store.connect(paths, "burst.example.org") as con:
        con.execute("INSERT INTO inventory(url, est) VALUES (?, 0.8)", (url,))
        _blocked(con, url, DAY)
        day = _weekly(con, DAY, outage.BLOCKED_TRIES)
        assert outage.retry_blocked(con, day + dt.timedelta(days=7)) == 0  # waits
        assert store.page(con, url)["status"] == "blocked"
        month = day + dt.timedelta(days=outage.BLOCKED_GOAL_EVERY)
        assert outage.retry_blocked(con, month) == 1


def test_a_blocked_bookmark_is_never_given_up(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/post/mine"
    with store.connect(paths, "burst.example.org") as con:
        _blocked(con, url, DAY, bookmarked=1)
        day = _weekly(con, DAY, outage.BLOCKED_TRIES + 2)
        assert store.page(con, url)["status"] == "blocked"
        assert outage.retry_blocked(con, day + dt.timedelta(days=7)) == 1


def test_a_page_read_again_starts_its_blocked_tries_from_zero(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = f"{H}/post/back"
    with store.connect(paths, "burst.example.org") as con:
        _blocked(con, url, DAY)
        day = _weekly(con, DAY, 2)
        con.execute("UPDATE pages SET status='ok' WHERE url=?", (url,))
        outage.retry_blocked(con, day + dt.timedelta(days=7))
        assert url not in (store.get_meta(con, outage.BLOCKED_META) or {})


def test_a_blog_read_post_by_post_settles_its_guessed_start_pages(
    tmp_path: Path,
) -> None:
    """blog.palantir.com (a company blog, not read whole) kept 12 blocked
    guessed pages (/practice, /handbook ...) as failures for ever."""
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        store.set_meta(con, "seeded", "2026-11-01")
        _with_home(con)
        _failed(con, f"{H}/practice", "blocked", dt.date(2026, 11, 1))
    # the site still refuses it, and the archive has no copy (404)
    refusal = _http(f"{H}/practice", 403)
    web = Web({f"{H}/robots.txt": b"User-agent: *\n", f"{H}/practice": refusal})
    site = _site([f"{H}/"]) | {"whole": False}
    crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    refusal.close()  # not read: settled before the crawl
    with store.connect(paths, "burst.example.org", create=False) as con:
        assert store.page(con, f"{H}/practice")["status"] == "gone"


def test_a_guessed_page_put_back_by_a_burst_leaves_the_queue_when_settled(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "burst.example.org") as con:
        _with_home(con)
        _failed(con, f"{H}/handbook", "blocked", DAY)
        store.enqueue(con, f"{H}/handbook", 1, 0.35, "well-known")  # put back
        assert outage.settle_blocked(con, f"{H}/", crawl.WELL_KNOWN) == 1
        assert con.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 0
