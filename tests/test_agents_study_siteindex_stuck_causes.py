# SPDX-License-Identifier: Apache-2.0
"""Causes behind sites the site doctor listed as "needs a code fix" (2026-12-25).

Measured on the real index, 19 sites were stuck. Each cause here is general:

* a Sphinx "show source" file (``/_sources/<page>.rst.txt``, a2a-protocol.org)
  read as a page was too short, and 8 in a row stopped the whole site's run;
* a page that only forwards (meta refresh) on a site read page by page
  (pages.cs.wisc.edu OSTEP buy links) was "short", not moved;
* GoDaddy's parking page is a script hop to ``/lander`` (algorithmsandme.com),
  which the alive check read as a live site;
* a page that is one chart (an inline SVG and a heading, use-the-index-luke
  .com) is nothing to read, not a failure to retry;
* the doctor now says why a stuck site does not heal (retries waiting for the
  site's next run, a bot block, your sign-in choice, the alive check) and
  keeps "needs a code fix" for the rest.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from test_agents_study_siteindex import LONG, _page
from test_agents_study_siteindex_resilience import SITEMAP, Web, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.siteindex import alive, doctor, outage, seed
from workgraph.agents.study.siteindex.extract import extract

DAY = dt.date(2026, 12, 25)
H = "https://docs.example.org"
DOC = f"{H}/latest/sdk/api/a2a.client.html"
SRC = f"{H}/latest/sdk/api/_sources/a2a.client.transports.grpc.rst.txt"
STUB = b"a2a.client.transports.grpc module\n=====\n\n.. automodule:: x\n"


# ------------------------------------------------------- Sphinx source files
def test_a_sphinx_source_file_is_out_of_scope() -> None:
    site = _site([DOC])
    assert seed.doc_source(SRC)
    assert not seed._in_scope(SRC, site)
    assert seed._in_scope(DOC, site)  # the docs page itself stays


def test_a_bookmarked_source_file_stays_in_scope() -> None:
    assert seed._in_scope(SRC, _site([SRC]))


def test_stored_short_source_files_settle_out_of_scope(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            DOC: _page("Client", f"<h1>Client</h1><p>{LONG}</p>"),
            SRC: STUB,
        }
    )
    site = _site([DOC])
    crawl.crawl(paths, site, max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "docs.example.org", create=False) as con:
        store.mark(con, SRC, "short", DAY.isoformat())  # stored before the rule
        store.enqueue(con, SRC, 1, 1.0, "retry")
    crawl.crawl(paths, site, max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "docs.example.org", create=False) as con:
        row = store.page(con, SRC)
        assert row is not None and row["status"] == "offscope"
        assert not con.execute("SELECT 1 FROM queue WHERE url=?", (SRC,)).fetchone()
    assert not any(u == SRC for u, _ in web.calls[-3:])  # not read again


# ----------------------------------------------- forwards, page-by-page sites
FWD = "https://pages.example.edu/~prof/BOOK/book-electronic.html"
SHOP = "https://shop.example.com/l/exGpf"
REFRESH = (
    b'<html>\n<head>\n<meta http-equiv="REFRESH" content="0;URL='
    + SHOP.encode()
    + b'">\n</head>\n</html>\n'
)


def test_a_forward_on_a_site_read_page_by_page_is_moved_not_short() -> None:
    with pytest.raises(ReadError) as got:
        seed._read(FWD, {"whole": False}, lambda u: REFRESH)
    assert got.value.reason == "gone"
    assert getattr(got.value, "target", "") == SHOP


def test_a_short_page_with_no_forward_stays_short_page_by_page() -> None:
    body = b"<html><body><p>Hi</p></body></html>"
    with pytest.raises(ReadError) as got:
        seed._read(FWD, {"whole": False}, lambda u: body)
    assert got.value.reason == "short"


# ---------------------------------------------------------- parked domains
LANDER = (
    b"<!DOCTYPE html><html><head><script>window.onload=function(){"
    b'window.location.href="/lander"}</script></head></html>'
)


def test_godaddys_lander_hop_is_a_parked_domain() -> None:
    def open_(url: str, timeout: float) -> tuple[int, str, bytes]:
        return 200, url, LANDER

    got = alive.probe("algos.example.com", "https://algos.example.com/", 5, open_)
    assert got.state == "parked"


def test_a_site_that_says_lander_in_its_text_is_not_parked() -> None:
    body = _page("Landing pages", f"<p>How a lander page converts. {LONG}</p>")

    def open_(url: str, timeout: float) -> tuple[int, str, bytes]:
        return 200, url, body

    got = alive.probe("blog.example.com", "https://blog.example.com/", 5, open_)
    assert got.state == "ok"


# ------------------------------------------------------------- chart pages
CHART_URL = f"{H}/sql/window-functions/index-window-top-n.rank.html"
CHART = (
    b"<!DOCTYPE HTML><html><head></head><body><h1><code>RANK()</code></h1>"
    b'<svg viewBox="0 0 500 179"><text>MariaDB</text><text>MySQL</text>'
    b"<text>Oracle DB</text><text>PostgreSQL</text><text>SQL Server</text>"
    b"</svg></body></html>"
)


def test_a_lone_chart_raises_empty() -> None:
    raw = CHART.decode()
    with pytest.raises(ReadError) as got:
        seed.chart(raw, extract(CHART_URL, raw))
    assert got.value.reason == "empty"


def test_an_article_with_a_chart_is_read() -> None:
    raw = (
        _page("Top-N", f"<p>{LONG}</p>")
        .decode()
        .replace(
            "</main>", "<svg><text>a</text><text>b</text><text>c</text></svg></main>"
        )
    )
    seed.chart(raw, extract(CHART_URL, raw))  # no raise: prose besides


def test_a_short_page_without_a_chart_is_not_empty() -> None:
    raw = "<html><body><h1>Soon</h1><svg><path d='M0'/></svg></body></html>"
    seed.chart(raw, extract(CHART_URL, raw))  # an icon: stays a short failure


def test_the_crawl_settles_a_chart_page_as_empty(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    web = Web(
        {
            f"{H}/robots.txt": b"User-agent: *\n",
            f"{H}/sitemap.xml": SITEMAP,
            CHART_URL: CHART,
        }
    )
    crawl.crawl(paths, _site([CHART_URL]), max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "docs.example.org", create=False) as con:
        row = store.page(con, CHART_URL)
        assert row is not None and row["status"] == "empty"
        assert not con.execute("SELECT 1 FROM pages WHERE status='short'").fetchone()
        assert outage.retry_failed(con, DAY + dt.timedelta(days=40)) == 0


# ------------------------------------------------------- doctor's reasons
def _row(**kw: object) -> dict[str, object]:
    base = {"causes": {"short": 3}, "retrying": 0, "last": "2026-12-25"}
    return base | {"ok": 1, "healed": 0, "fixable": 3} | kw


def test_an_unexplained_stuck_site_still_needs_a_code_fix() -> None:
    assert doctor.why_stuck(_row(), "2026-12-25") == doctor.NEEDS_FIX


def test_retries_waiting_for_the_sites_next_run_are_named() -> None:
    row = _row(causes={"blocked": 8}, retrying=8, last="2026-12-11")
    why = doctor.why_stuck(row, "2026-12-25")
    assert "wait for the site's next run (last run 2026-12-11)" in why


def test_a_bot_blocked_site_is_not_a_code_fix() -> None:
    row = _row(causes={"blocked": 23}, retrying=5)
    assert "bot check" in doctor.why_stuck(row, "2026-12-25")
    row = _row(causes={"blocked": 3, "short": 3})  # half: not a bot block
    assert doctor.why_stuck(row, "2026-12-25") == doctor.NEEDS_FIX


def test_sign_in_choice_and_alive_verdict_are_named() -> None:
    assert "sign-in" in doctor.why_stuck(_row(), "2026-12-25", choice="signin")
    why = doctor.why_stuck(_row(), "2026-12-25", alive_state="parked")
    assert "parked" in why


def test_old_snapshots_without_a_last_run_keep_the_old_line() -> None:
    row = {"causes": {"short": 2}, "retrying": 2}
    assert doctor.why_stuck(row, "2026-12-25") == doctor.NEEDS_FIX


def test_a_site_no_longer_read_is_named_first() -> None:
    row = _row(causes={"blocked": 8}, retrying=8, last="2026-12-11")
    why = doctor.why_stuck(row, "2026-12-25", read=False)
    assert why.startswith("no longer read")


def test_the_report_names_each_stuck_sites_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    day = "2026-12-25"
    rows = {
        "old.example.io": _row(
            causes={"blocked": 8}, retrying=8, last="2026-12-11", fixable=8
        ),
        "docs.example.org": _row(),
    }
    doctor._write(doctor.folder(paths) / "days" / f"{day}.json", rows)
    monkeypatch.setattr(
        doctor, "_choices_alive", lambda p: ({}, {}, {"docs.example.org"})
    )
    monkeypatch.setattr(doctor, "_daily_lines", lambda p: [])
    out = doctor.report(paths, {"day": day, "stuck": sorted(rows)}).read_text()
    assert "- old.example.io: 8 failed (blocked 8); no longer read" in out
    assert f"- docs.example.org: 3 failed (short 3); {doctor.NEEDS_FIX}" in out


# ------------------------------------------------- links urllib refuses
def test_a_link_urllib_refuses_is_skipped_not_the_whole_page() -> None:
    url = "https://www.example.ai/blog/coderforge-preview"
    raw = _page(
        "CoderForge",
        f"<p>{LONG}</p><a href='https://[https://hf.example.co/datasets/x'>data</a>"
        "<a href='/blog/other-post'>other</a>",
    ).decode()
    ex = extract(url, raw)  # raised ValueError("Invalid IPv6 URL") before
    assert len(ex.text) >= 400
    assert [u for u, _ in ex.links] == ["https://www.example.ai/blog/other-post"]


BAD = "https://[https://hf.example.co/x"


def test_a_refresh_or_canonical_urllib_refuses_is_ignored() -> None:
    from workgraph.agents.study.siteindex import dedup

    url = "https://www.example.ai/blog/p"
    assert (
        seed.refresh_target(url, f'<meta http-equiv="refresh" content="0;url={BAD}">')
        == ""
    )
    assert dedup.canonical(f'<link rel="canonical" href="{BAD}">', url) == ""
