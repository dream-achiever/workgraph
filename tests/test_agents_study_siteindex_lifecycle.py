# SPDX-License-Identifier: Apache-2.0
"""The website index's page lifecycle as one state machine (ADR-0111).

Two halves, no network:

- the table itself (``siteindex_lifecycle``): states, outcomes, allowed moves,
  retry schedules as data, and that every writer's move is in the table (an
  unknown one is reported and still made);
- recorded pages (``tests/fixtures/siteindex_pages``, real pages saved on
  2026-12-24 with personal data removed), one per site reader: plain, feed,
  archive, script-rendered, blocked, teaser, each read by the real crawl.
"""

from __future__ import annotations

import datetime as dt
import io
import re
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks_readers as readers
from workgraph.agents.study.core import promo
from workgraph.agents.study.siteindex import (
    broken,
    company_posts,
    crawl,
    guess,
    lifecycle,
    outage,
    pageaudit,
    query,
    refresh,
    render,
    seed,
    store,
)
from workgraph.agents.study.siteindex.extract import extract

DAY = dt.date(2026, 12, 24)
PAGES = Path(__file__).parent / "fixtures" / "siteindex_pages"
SIDX = Path(lifecycle.__file__).parent


def _fixture(name: str) -> bytes:
    return (PAGES / name).read_bytes()


def _http(url: str, code: int, body: bytes = b"") -> urllib.error.HTTPError:
    # no body for a plain 404: nothing left open when a caller drops it
    fp = io.BytesIO(body) if body else None
    return urllib.error.HTTPError(url, code, "x", {}, fp)  # type: ignore[arg-type]


class Web:
    """Recorded answers by address; anything else is a 404."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        self.calls.append(url)
        got = self.pages.get(url)
        if got is None and url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        if got is None:
            raise _http(url, 404)
        if isinstance(got, BaseException):
            raise got
        return bytes(got)


@pytest.fixture(autouse=True)
def _clean_unfit() -> Any:
    lifecycle.unfit.seen.clear()
    yield
    lifecycle.unfit.seen.clear()


# ------------------------------------------------------------- the table
def test_every_state_has_one_outcome_and_the_four_ends_exist() -> None:
    assert set(lifecycle.OUTCOME.values()) <= set(lifecycle.OUTCOMES)
    for end in ("indexed", "short", "blocked", "gone"):
        assert end in lifecycle.OUTCOME.values()
    assert lifecycle.OUTCOME["ok"] == "indexed"
    assert lifecycle.NEW not in lifecycle.STATES


def test_moves_name_only_known_states() -> None:
    for name, m in lifecycle.MOVES.items():
        assert m.src <= lifecycle.ANY, name
        assert m.dst <= lifecycle.STATES, name
        assert m.by, name


def test_every_status_a_writer_or_reader_produces_is_a_state() -> None:
    # crawl failures: the readers' reasons the crawl stores as a status
    stored = set(readers.REASONS) - {"off-goal", "goal-check"}
    assert stored <= lifecycle.STATES
    assert lifecycle.READ_FAILURES <= lifecycle.STATES
    assert {"tls", "empty", "robots", "duplicate", "offscope", "gaveup"} <= (
        lifecycle.STATES
    )
    # the status report's groups
    assert query.NOT_FAILED <= lifecycle.STATES
    assert set(query.OUTCOMES) <= lifecycle.STATES


def test_old_retry_constants_are_the_table_values() -> None:
    """Backward compatibility: the old names keep their values."""
    r = lifecycle.RETRIES
    assert outage.FAILED == ("short", "network", "tls", "signin") == r["failed"].states
    assert outage.FAILED_WAITS == (1, 7, 30)
    assert (outage.FAILED_TRIES, outage.FAILED_PER_RUN) == (4, 20)
    assert (outage.BLOCKED_EVERY, outage.BLOCKED_TRIES) == (7, 4)
    assert (outage.BLOCKED_GOAL_EVERY, outage.BLOCKED_PER_RUN) == (30, 40)
    assert outage.HEALING_PER_RUN == 200
    assert outage.REREAD == (
        "gone",
        "network",
        "blocked",
        "short",
        "signin",
        "premium",
        "tls",
    )
    assert outage.RESEED_MAX_DAYS == 32
    assert (
        frozenset({"blocked", "network", "short", "signin", "premium"}) == crawl.RETRY
    )
    assert crawl.RETRY_WAIT_MAX == 32
    assert (refresh.EVERY, refresh.PER_SITE) == (7, 40)


def test_retry_waits_follow_the_schedule() -> None:
    r = lifecycle.RETRIES
    assert [r["failed"].wait(n) for n in range(5)] == [1, 7, 30, 30, 30]
    assert [r["bookmark"].wait(n) for n in range(7)] == [1, 2, 4, 8, 16, 32, 32]
    assert [r["blocked"].wait(n) for n in range(3)] == [7, 7, 7]
    assert r["failed"].then == r["blocked"].then == "gaveup"
    assert r["bookmark"].tries is None  # a bookmark is never given up


def test_outcome_and_state_of_a_stored_status() -> None:
    assert lifecycle.state_of("ok") == "ok"
    assert lifecycle.outcome_of("signin") == "blocked"
    assert lifecycle.outcome_of("empty") == "settled"
    assert lifecycle.state_of("nonsense") is None
    assert lifecycle.state_of(None) is None


# ------------------------------------------------------- moves and gating
def _db(tmp_path: Path, host: str = "learn.example.org") -> tuple[HubPaths, str]:
    return HubPaths(tmp_path), host


def test_an_unknown_move_is_reported_and_still_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    monkeypatch.setattr(
        report, "swallow", lambda _f, what, *_a, **_k: said.append(what)
    )
    paths, host = _db(tmp_path)
    with store.connect(paths, host) as con:
        store.mark(con, "https://learn.example.org/a", "gone", "2026-12-24")
        # gone -> gaveup is no move of the table (give_up leaves failures only)
        assert lifecycle.move(con, "https://learn.example.org/a", "gaveup", "give_up")
        assert lifecycle.status(con, "https://learn.example.org/a") == "gaveup"
    assert lifecycle.unfit.seen == [
        ("https://learn.example.org/a", "gone", "gaveup", "give_up")
    ]
    assert said and "give_up" in said[0] and "gone -> gaveup" in said[0]


def test_an_allowed_move_is_silent(tmp_path: Path) -> None:
    paths, host = _db(tmp_path)
    u = "https://learn.example.org/b"
    with store.connect(paths, host) as con:
        store.mark(con, u, "blocked", "2026-12-01")
        lifecycle.move(con, u, "gone", "settle_blocked")
        assert lifecycle.status(con, u) == "gone"
    assert lifecycle.unfit.seen == []


def test_a_passing_failure_keeps_the_good_copy(tmp_path: Path) -> None:
    paths, host = _db(tmp_path)
    u = "https://learn.example.org/c"
    ex = extract(u, _fixture("plain.html").decode())
    with store.connect(paths, host) as con:
        store.save_page(con, ex.as_page() | {"status": "ok", "fetched": "2026-12-01"})
        for passing in ("network", "blocked"):
            store.mark(con, u, passing, "2026-12-24")
            assert lifecycle.status(con, u) == "ok"
        store.mark(con, u, "gone", "2026-12-24")  # a real 404 is not passing
        assert lifecycle.status(con, u) == "gone"
    assert lifecycle.unfit.seen == []


def test_a_missing_row_is_not_moved(tmp_path: Path) -> None:
    paths, host = _db(tmp_path)
    with store.connect(paths, host) as con:
        assert not lifecycle.move(con, "https://learn.example.org/x", "gone", "moved")


def test_every_settling_writer_makes_only_table_moves(tmp_path: Path) -> None:
    """Each stored-row writer (no fetch) run on one page of each state."""
    paths, host = _db(tmp_path)
    b = "https://learn.example.org"
    with store.connect(paths, host) as con:
        for st in sorted(lifecycle.STATES - {"ok"}):
            store.mark(con, f"{b}/p/{st}", st, "2026-10-01", "read_failed")
        lifecycle.unfit.seen.clear()  # setup marks of settled states
        ex = extract(f"{b}/ok", _fixture("plain.html").decode())
        store.save_page(con, ex.as_page() | {"status": "ok", "fetched": "2026-10-01"})
        store.save_page(
            con,
            extract(f"{b}/undefined", "<title>x</title>").as_page()
            | {"status": "ok", "fetched": "2026-10-01"},
        )
        outage.settle_blocked(con, b, ("/p/blocked",))
        outage.settle_bad_urls(con)
        outage.settle_offscope(con, lambda u: "/p/short" not in u)
        outage.retry_failed(con, DAY)
        outage.retry_blocked(con, DAY)
        guess.settle_failed(con, DAY.isoformat())
        company_posts.drop(con, f"{b}/ok", DAY.isoformat())
        broken.learn(con, DAY)
        counts = lifecycle.counts(con)
    assert lifecycle.unfit.seen == []
    assert all(k in lifecycle.STATES for k in counts)


def test_no_status_is_written_around_the_lifecycle() -> None:
    """Only the lifecycle and the store write ``pages.status``."""
    write = re.compile(r"SET\s+status\s*=|status\s*=\s*excluded|INTO pages\(", re.I)
    found = [
        f"{p.name}:{i}"
        for p in sorted(SIDX.glob("*.py"))
        if p.name not in ("lifecycle.py", "store.py")
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if write.search(line)
    ]
    assert found == []


# ------------------------------------------------ recorded pages, by reader
def _site(host: str, base: str, seeds: list[str]) -> dict[str, Any]:
    return {"host": host, "url": base + "/", "seeds": seeds, "bookmarks": 1}


def _seeded(paths: HubPaths, site: dict[str, Any], queue: tuple[str, ...] = ()) -> None:
    with store.connect(paths, site["host"]) as con:
        store.set_meta(con, "seeded", "2026-12-20")
        for u in queue:
            store.enqueue(con, u, 1, 1.0, "link")


def _row(paths: HubPaths, host: str, url: str) -> Any:
    with store.connect(paths, host, create=False) as con:
        return store.page(con, url)


def test_plain_reader_indexes_a_recorded_article(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    base = "https://martinfowler.com"
    url = f"{base}/bliki/CircuitBreaker.html"
    site = _site("martinfowler.com", base, [url])
    _seeded(paths, site)
    web = Web({url: _fixture("plain.html")})
    got = crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    row = _row(paths, "martinfowler.com", url)
    assert got["read"] == 1
    assert row["status"] == "ok" and lifecycle.outcome_of(row["status"]) == "indexed"
    assert row["title"] == "Circuit Breaker"
    assert "circuit breaker trips" in " ".join(row["text"].split())
    assert lifecycle.unfit.seen == []


def test_feed_reader_reads_a_blocked_medium_post_from_its_feed(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    base = "https://netflixtechblog.com"
    url = f"{base}/building-a-real-time-ads-entity-graph-68e747e53371"
    site = _site("netflixtechblog.com", base, [])
    _seeded(paths, site, (url,))
    web = Web(
        {
            url: _http(url, 403, _fixture("blocked.html")),
            f"{base}/feed": _fixture("feed.xml"),
        }
    )
    got = crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    row = _row(paths, "netflixtechblog.com", url)
    assert got["read"] == 1 and row["status"] == "ok"
    assert row["title"] == "Building a Real-Time Ads Entity Graph"
    assert "Federated GraphQL" in row["text"]
    assert lifecycle.unfit.seen == []


def test_archive_reader_reads_a_bookmark_that_shows_a_placeholder(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    base = "http://www.lecloud.net"
    url = f"{base}/post/7295452622/scalability-for-dummies-part-1-clones"
    site = _site("www.lecloud.net", base, [url])
    _seeded(paths, site)
    web = Web(
        {
            url: _fixture("archive_placeholder.html"),
            seed.AVAILABLE + url: _fixture("archive_available.json"),
            f"https://web.archive.org/web/20160102200410id_/{url}": _fixture(
                "archive_copy.html"
            ),
        }
    )
    got = crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    row = _row(paths, "www.lecloud.net", url)
    assert got["read"] == 1 and got["archived"] == 1
    assert row["status"] == "ok" and row["archived"] == 1
    assert row["title"] == "Scalability for Dummies - Part 1: Clones"
    assert lifecycle.unfit.seen == []


def test_archive_reader_without_a_copy_leaves_the_bookmark_short_and_retried(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    base = "http://www.lecloud.net"
    url = f"{base}/post/7295452622/scalability-for-dummies-part-1-clones"
    site = _site("www.lecloud.net", base, [url])
    _seeded(paths, site)
    web = Web({url: _fixture("archive_placeholder.html")})
    crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    assert _row(paths, "www.lecloud.net", url)["status"] == "short"
    with store.connect(paths, "www.lecloud.net") as con:
        sched = lifecycle.RETRIES["bookmark"]
        assert "short" in sched.states
        # 1, 2, 4 ... days: due again after the first wait, not before
        assert crawl._bookmark_retries(con, [url], DAY) == []
        nxt = DAY + dt.timedelta(days=sched.wait(0))
        assert crawl._bookmark_retries(con, [url], nxt) == [url]


def test_script_rendered_shell_is_short_and_retried_on_schedule(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    base = "https://excalidraw.com"
    url = f"{base}/"
    shell = _fixture("script_rendered.html")
    assert render.needs_render(shell)
    site = _site("excalidraw.com", base, [])
    _seeded(paths, site, (url,))
    crawl.crawl(paths, site, max_pages=1, get=Web({url: shell}), pause=0, today=DAY)
    assert _row(paths, "excalidraw.com", url)["status"] == "short"
    sched = lifecycle.RETRIES["failed"]
    with store.connect(paths, "excalidraw.com") as con:
        ok = extract(f"{base}/about", _fixture("plain.html").decode())
        store.save_page(con, ok.as_page() | {"status": "ok", "fetched": "2026-12-20"})
        day = DAY
        assert sched.tries == 4
        for n in range(sched.tries):  # 1, 7, 30, 30 days after each try
            wait = sched.wait(n)
            assert outage.retry_failed(con, day + dt.timedelta(days=wait - 1)) == 0
            day += dt.timedelta(days=wait)
            assert outage.retry_failed(con, day) == 1
            store.done(con, url)  # read again, still short
            con.execute(
                "UPDATE pages SET fetched=? WHERE url=?", (day.isoformat(), url)
            )
        # every try failed and no goal wants the page: given up, not queued
        assert outage.retry_failed(con, day + dt.timedelta(days=1)) == 0
        assert lifecycle.status(con, url) == sched.then
    assert lifecycle.unfit.seen == []


def test_blocked_reader_refuses_a_cloudflare_page_and_retries_weekly(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    base = "https://itnext.io"
    url = f"{base}/how-x-works-0123456789ab"
    page = _fixture("blocked.html")
    with pytest.raises(readers.ReadError) as err:
        render.refuse_block(url, extract(url, page.decode()).title)
    assert err.value.reason == "blocked"
    site = _site("itnext.io", base, [])
    _seeded(paths, site, (url,))
    web = Web({url: page, seed.AVAILABLE + url: b'{"archived_snapshots": {}}'})
    got = crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    row = _row(paths, "itnext.io", url)
    assert got["failed"] == 1
    assert row["status"] == "blocked" and not row["text"]
    sched = lifecycle.RETRIES["blocked"]
    with store.connect(paths, "itnext.io") as con:
        early = DAY + dt.timedelta(days=sched.waits[0] - 1)
        assert outage.retry_blocked(con, early) == 0
        assert outage.retry_blocked(con, DAY + dt.timedelta(days=sched.waits[0])) == 1
        q = con.execute("SELECT via FROM queue WHERE url=?", (url,)).fetchone()
        assert q["via"] == "retry"  # read from the archive when the block holds
    assert lifecycle.unfit.seen == []


def test_teaser_is_read_but_flagged_paid(tmp_path: Path) -> None:
    """A paywall teaser is stored ``ok`` (the lifecycle's ``indexed``); the
    goal scoring (``promo``) and the page audit keep it out of answers."""
    paths = HubPaths(tmp_path)
    base = "https://newsletter.pragmaticengineer.com"
    url = f"{base}/p/the-pulse-why-did-outlook-email-go"
    site = _site("newsletter.pragmaticengineer.com", base, [])
    _seeded(paths, site, (url,))
    web = Web({url: _fixture("teaser.html")})
    crawl.crawl(paths, site, max_pages=1, get=web, pause=0, today=DAY)
    row = _row(paths, "newsletter.pragmaticengineer.com", url)
    assert row["status"] == "ok"
    assert promo.why(url, row["title"], row["text"]) == (
        "paid content: only a teaser is public"
    )
    assert pageaudit.walled(row["text"])
    assert lifecycle.unfit.seen == []


def test_fixtures_hold_no_personal_data() -> None:
    """Recorded pages: no visitor IP (only the documentation range), no mail
    address, no session or tracking query."""
    ip = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    for p in sorted(PAGES.iterdir()):
        text = p.read_text()
        assert set(ip.findall(text)) <= {"192.0.2.1"}, p.name
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), p.name
        assert "utm_" not in text and "sessionid" not in text.lower(), p.name


def test_not_failed_pages_are_exactly_the_settled_indexed_and_gone_states() -> None:
    """ADR-0111 and ``study site status`` agree on which pages are failures:
    a state is "not failed" when its outcome is indexed, gone or settled, plus
    ``signin`` (shown in its own "wall" column). 2026-12-25: ``empty`` was
    outcome ``short`` in the lifecycle but "not failed" in query.py; no retry
    schedule ever reads an empty page again, so it is settled."""
    from workgraph.agents.study.siteindex.query import NOT_FAILED

    for state in lifecycle.STATES:
        ends = lifecycle.outcome_of(state) in ("indexed", "gone", "settled")
        assert (state in NOT_FAILED) == (ends or state == "signin"), state
    retried = {s for r in lifecycle.RETRIES.values() for s in r.states}
    assert "empty" not in retried
    assert lifecycle.outcome_of("empty") == "settled"
