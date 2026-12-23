# SPDX-License-Identifier: Apache-2.0
"""Weekly re-read of indexed pages (2026-12-13, ``siteindex_refresh``).

Before, a page left the queue once read and never came back: edited
articles and listings with new posts stayed as first read. Now once a week
per site the start pages and goal pages are queued again; the crawl reads
them even inside the 30-day freshness window, and a failed re-read keeps
the good copy."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from test_agents_study_siteindex import LONG, _http, _page
from test_agents_study_siteindex_resilience import SITEMAP, Web, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 13)
HOST = "fresh.example.org"
H = f"https://{HOST}"
OLD = (DAY - dt.timedelta(days=8)).isoformat()
NEW = (DAY - dt.timedelta(days=2)).isoformat()


def _ok(
    con: object,
    url: str,
    fetched: str,
    content: float = 0.0,
    depth: int = 1,
    bookmarked: int = 0,
    archived: int = 0,
    text: str = "old text",
) -> None:
    con.execute(  # type: ignore[attr-defined]
        "INSERT INTO pages(url, status, title, kind, section, text, fetched, depth, "
        "bookmarked, archived, content, via) VALUES (?, 'ok', 'T', 'post', '', ?, ?, "
        "?, ?, ?, ?, 'sitemap')",
        (url, text, fetched, depth, bookmarked, archived, content),
    )


def _web(pages: dict[str, bytes]) -> Web:
    return Web(
        {f"{H}/robots.txt": b"User-agent: *\n", f"{H}/sitemap.xml": SITEMAP, **pages}
    )


# ------------------------------------------------------------------ choosing
def test_start_pages_first_then_goal_pages_best_first(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        _ok(con, f"{H}/", OLD, depth=0)  # home
        _ok(con, f"{H}/tag/raft", OLD)  # listing: new posts appear here
        _ok(con, f"{H}/mine", OLD, bookmarked=1)
        _ok(con, f"{H}/p/good", OLD, content=0.6)
        _ok(con, f"{H}/p/best", OLD, content=0.9)
        _ok(con, f"{H}/p/offgoal", OLD, content=0.2)  # off goal: never
        _ok(con, f"{H}/p/recent", NEW, content=0.9)  # read this week
        _ok(con, f"{H}/p/archive", OLD, content=0.9, archived=1)  # archive copy
        _ok(con, f"{H}/p/queued", OLD, content=0.9)
        store.enqueue(con, f"{H}/p/queued", 1, 1.0, "link")
        got = [u for u, _ in refresh.pick(con, DAY)]
    assert got[:3] == sorted(got[:3]) and set(got[:3]) == {
        f"{H}/",
        f"{H}/tag/raft",
        f"{H}/mine",
    }
    assert got[3:] == [f"{H}/p/best", f"{H}/p/good"]
    with store.connect(paths, HOST) as con:
        assert len(refresh.pick(con, DAY, limit=2)) == 2


def test_a_site_without_goal_scores_refreshes_its_oldest_pages(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        _ok(con, f"{H}/p/a", OLD)
        _ok(con, f"{H}/p/b", (DAY - dt.timedelta(days=20)).isoformat())
        assert [u for u, _ in refresh.pick(con, DAY)] == [f"{H}/p/b", f"{H}/p/a"]


def test_goal_pages_wait_behind_unread_pages_start_pages_do_not(
    tmp_path: Path,
) -> None:
    with store.connect(HubPaths(tmp_path), HOST) as con:
        _ok(con, f"{H}/p/a", OLD, content=0.8)
        _ok(con, f"{H}/tag/kafka/", OLD)
        _ok(con, f"{H}/p/marked", OLD, bookmarked=1)
        store.set_meta(con, refresh.META, {"last": OLD})
        assert refresh.queue(con, HOST, DAY) == 3
        store.enqueue(con, f"{H}/p/new", 2, 0.5, "link")
        order = [q["url"] for q in store.pop(con, 9)]
    assert order[2:] == [f"{H}/p/new", f"{H}/p/a"]
    assert set(order[:2]) == {f"{H}/tag/kafka/", f"{H}/p/marked"}


def test_re_reads_queued_by_an_older_version_move_back_once(tmp_path: Path) -> None:
    long = "word " * 200
    with store.connect(HubPaths(tmp_path), HOST) as con:
        for path, prio, kw in (
            ("/p/a", 1.9, {"text": long}),
            ("/p/b", 2.0, {"text": long}),
            ("/p/thin", 1.9, {}),
            ("/p/marked", 2.0, {"text": long, "bookmarked": 1}),
            ("/p/audit", 2.9, {"text": long}),
        ):
            _ok(con, H + path, OLD, **kw)  # type: ignore[arg-type]
            store.enqueue(con, H + path, 1, prio, refresh.VIA)
        assert refresh.settle_order(con) == 2
        assert refresh.settle_order(con) == 0
        prio = dict(con.execute("SELECT url, prio FROM queue").fetchall())
    assert prio == {
        f"{H}/p/a": refresh.LATER,
        f"{H}/p/b": refresh.LATER,
        f"{H}/p/thin": 1.9,
        f"{H}/p/marked": 2.0,
        f"{H}/p/audit": 2.9,
    }


def test_once_a_week_per_site_and_first_weeks_spread_over_the_days(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        _ok(con, f"{H}/p/a", OLD, content=0.8)
        store.set_meta(con, refresh.META, {"last": OLD})
        assert refresh.queue(con, HOST, DAY) == 1
        row = con.execute("SELECT via, prio FROM queue").fetchone()
        assert row[0] == refresh.VIA and row[1] == refresh.LATER
        con.execute("DELETE FROM queue")
        assert refresh.queue(con, HOST, DAY + dt.timedelta(days=6)) == 0
        assert refresh.due(con, HOST, DAY + dt.timedelta(days=7))
    # a site never refreshed is due on exactly one day of each week
    hosts = [f"site{i}.example.org" for i in range(50)]
    with store.connect(paths, "spread.example.org") as con:
        for h in hosts:
            days = [d for d in range(7) if refresh.due(con, h, DAY + dt.timedelta(d))]
            assert len(days) == 1


def test_a_refresh_is_read_even_in_a_saturated_section() -> None:
    assert refresh.VIA in frontier.FIRST


# ------------------------------------------------------------------ crawling
def _queued_site(tmp_path: Path, art: str) -> HubPaths:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "seeded", "2026-11-01")
        store.set_meta(con, refresh.META, {"last": OLD})
        _ok(con, f"{H}/", DAY.isoformat(), depth=0)
        _ok(con, art, OLD, content=0.8, text=f"old raft text {LONG}")
    return paths


def test_a_changed_page_is_read_again_inside_the_freshness_window(
    tmp_path: Path,
) -> None:
    art = f"{H}/post/raft"
    paths = _queued_site(tmp_path, art)
    assert (DAY - dt.date.fromisoformat(OLD)).days < crawl.REFRESH_DAYS
    web = _web({art: _page("Raft v2", f"<h1>Raft v2</h1><p>updated {LONG}</p>")})
    got = crawl.crawl(
        paths, _site([f"{H}/"]), max_pages=10, get=web, pause=0, today=DAY
    )
    assert got["refresh"] == 1 and got["read"] >= 1
    with store.connect(paths, HOST, create=False) as con:
        row = store.page(con, art)
        assert row is not None and row["status"] == "ok"
        assert row["fetched"][:10] == DAY.isoformat() and "updated" in row["text"]
        assert row["via"] == "sitemap"  # how it was found, not "refresh"
        assert (store.get_meta(con, refresh.META) or {})["last"] == DAY.isoformat()


def test_a_blocked_re_read_keeps_the_good_copy_and_skips_the_archive(
    tmp_path: Path,
) -> None:
    art = f"{H}/post/raft"
    paths = _queued_site(tmp_path, art)
    web = _web({art: _http(art, 403)})
    crawl.crawl(paths, _site([f"{H}/"]), max_pages=10, get=web, pause=0, today=DAY)
    assert not any(crawl.WAYBACK in u for u, _ in web.calls)
    with store.connect(paths, HOST, create=False) as con:
        row = store.page(con, art)
        assert row is not None and row["status"] == "ok" and row["archived"] == 0
        assert "old raft text" in row["text"] and row["fetched"] == OLD


def test_a_gone_or_empty_re_read_keeps_the_good_copy(tmp_path: Path) -> None:
    for i, body in enumerate((None, b"<html><title>x</title><body>hi</body></html>")):
        art = f"{H}/post/raft"
        paths = _queued_site(tmp_path / str(i), art)
        web = _web({} if body is None else {art: body})  # None: 404
        crawl.crawl(paths, _site([f"{H}/"]), max_pages=10, get=web, pause=0, today=DAY)
        with store.connect(paths, HOST, create=False) as con:
            row = store.page(con, art)
            assert row is not None and row["status"] == "ok"
            assert "old raft text" in row["text"]


# ------------------------------------------------------------ status, doctor
def test_pages_waiting_for_their_re_read_do_not_lower_progress(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        _ok(con, f"{H}/p/a", OLD, content=0.8)
        _ok(con, f"{H}/p/b", OLD, content=0.8)
        store.set_meta(con, refresh.META, {"last": OLD})
        refresh.queue(con, HOST, DAY)
    (row,) = query.status(paths)
    assert row["progress"] == 1.0 and row["refreshing"] == 2
    assert row["refreshed"] == DAY.isoformat()


def test_the_doctor_report_names_the_weekly_re_read() -> None:
    now = {
        "a": {"refreshed": DAY.isoformat(), "refreshing": 5},
        "b": {"refreshed": "", "refreshing": 0},
        "c": {"ok": 1},  # a snapshot from before the refresh existed
    }
    line = doctor._refresh_line(now, DAY.isoformat())
    assert "1 of 3 sites refreshed" in line and "re-read: 5" in line


def test_a_short_listing_re_read_lists_its_new_posts(tmp_path: Path) -> None:
    tag, post = f"{H}/tag/raft", f"{H}/post/raft-new"
    paths = HubPaths(tmp_path)
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "seeded", "2026-11-01")
        store.set_meta(con, refresh.META, {"last": OLD})
        _ok(con, f"{H}/", DAY.isoformat(), depth=0)
        _ok(con, tag, OLD)
    listing = _page("Raft", f'<h1>Raft</h1><a href="{post}">Raft, new post</a>')
    web = _web({tag: listing, post: _page("New", f"<h1>New</h1><p>{LONG}</p>")})
    crawl.crawl(paths, _site([f"{H}/"]), max_pages=10, get=web, pause=0, today=DAY)
    with store.connect(paths, HOST, create=False) as con:
        assert (store.page(con, tag) or {})["fetched"][:10] == DAY.isoformat()
        row = store.page(con, post)
        assert row is not None and row["status"] == "ok"
