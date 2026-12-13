# SPDX-License-Identifier: Apache-2.0
"""Blocked goal pages heal from Common Crawl (2026-12-13).

About 370 goal pages stayed ``blocked`` (Medium-hosted engineering blogs,
ACM, DZone) because the Internet Archive held no readable copy. Common Crawl,
a free public archive, is the second archive: its index names the WARC file
and byte range, one ranged GET reads that record. The blocked site itself is
never asked again and no bot check is evaded."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from test_agents_study_siteindex import LONG, _http, _page
from test_agents_study_siteindex_archive import _avail
from test_agents_study_siteindex_resilience import SITEMAP, Web, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_commoncrawl as cc
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.bookmarks_readers import ReadError

DAY = dt.date(2026, 12, 13)
H = "https://blog.example.org"
ART = f"{H}/raft-consensus-46fe225c35c9"
NEW, OLD = "https://cc/CC-MAIN-2026-49-index", "https://cc/CC-MAIN-2026-43-index"
FILE = "crawl-data/CC-MAIN-2026-49/segments/1/warc/x.warc.gz"


def _query(api: str, url: str = ART) -> str:
    q = "?output=json&filter=status:200&url=" + urllib.parse.quote(url, safe="")
    return api + q


def _cap(ts: str, status: str = "200", mime: str = "text/html") -> bytes:
    return json.dumps(
        {"url": ART, "timestamp": ts, "status": status, "mime": mime,
         "filename": FILE, "offset": "100", "length": "50"}
    ).encode()  # fmt: skip


def _record(html: bytes, zipped: bool = False) -> bytes:
    body = gzip.compress(html) if zipped else html
    enc = b"Content-Encoding: gzip\r\n" if zipped else b""
    warc = (
        b"WARC/1.0\r\nWARC-Type: response\r\n\r\n"
        b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n" + enc + b"\r\n" + body
    )
    return gzip.compress(warc)


def _pages(lines: list[bytes] | None = None) -> dict[str, bytes]:
    got = {cc.COLLINFO: json.dumps([{"cdx-api": NEW}, {"cdx-api": OLD}]).encode()}
    if lines is not None:
        got[_query(NEW)] = b"\n".join(lines)
    return got


class Rng:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.calls: list[tuple[str, int, int]] = []

    def __call__(self, url: str, first: int, last: int) -> bytes:
        self.calls.append((url, first, last))
        return self.data


ARTICLE = _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>")


def test_the_newest_readable_capture_is_read_with_one_ranged_get() -> None:
    web = Web(_pages([_cap("20261101"), _cap("20261120"), _cap("20261125", "403")]))
    rng = Rng(_record(ARTICLE))
    ex = cc.read(ART, web, rng)
    assert ex.title.startswith("Raft") and len(ex.text) >= cc.MIN_TEXT
    assert rng.calls == [(cc.DATA + FILE, 100, 149)]  # only that record
    assert not any(u.startswith(H) for u, _ in web.calls)  # the site: never


def test_a_crawl_without_the_page_asks_the_next_crawl() -> None:
    pages = _pages()
    pages[_query(OLD)] = _cap("20261020")
    ex = cc.read(ART, Web(pages), Rng(_record(ARTICLE, zipped=True)))
    assert ex.title.startswith("Raft")  # gzip body from the site, unpacked


def test_no_readable_capture_is_no_copy() -> None:
    web = Web(_pages([_cap("20261101", mime="application/pdf"), _cap("2026", "301")]))
    rng = Rng(b"")
    with pytest.raises(cc.NoCrawlCopy):
        cc.read(ART, web, rng)
    assert rng.calls == []


def test_a_copy_of_the_block_page_is_never_content() -> None:
    block = f"<html><head><title>Just a moment...</title></head><p>{LONG}</p>".encode()
    with pytest.raises(ReadError):
        cc.read(ART, Web(_pages([_cap("20261101")])), Rng(_record(block)))


def test_an_empty_copy_is_no_copy() -> None:
    with pytest.raises(cc.NoCrawlCopy):
        empty = Rng(_record(_page("x", "<p>hi</p>")))
        cc.read(ART, Web(_pages([_cap("20261101")])), empty)


def test_a_failing_index_pauses_common_crawl() -> None:
    class Down(Web):
        def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
            if url.startswith(NEW):
                self.calls.append((url, {}))
                raise urllib.error.HTTPError(url, 503, "busy", {}, None)  # type: ignore[arg-type]
            return super().__call__(url, private)

    web = Down(_pages())
    with pytest.raises(urllib.error.HTTPError):
        cc.read(ART, web, Rng(b""))
    asked = len(web.calls)
    with pytest.raises(cc.NoCrawlCopy, match="paused"):
        cc.read(ART, web, Rng(b""))
    assert len(web.calls) == asked  # not asked again during the pause


def test_a_record_too_large_is_not_downloaded() -> None:
    big = json.loads(_cap("20261101"))
    big["length"] = str(cc.MAX_RECORD + 1)
    rng = Rng(b"")
    with pytest.raises(cc.NoCrawlCopy):
        cc.read(ART, Web(_pages([json.dumps(big).encode()])), rng)
    assert rng.calls == []


def _blocked_site(extra: dict[str, bytes]) -> Web:
    return Web(
        dict(
            [_avail(ART, {})],  # the Internet Archive has no copy
            **{
                f"{H}/robots.txt": b"User-agent: *\n",
                f"{H}/sitemap.xml": SITEMAP,
                ART: _http(ART, 403),
            },
            **extra,
        )
    )


def test_a_blocked_goal_article_heals_from_common_crawl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(cc, "_range", Rng(_record(ARTICLE)))
    web = _blocked_site(_pages([_cap("20261101")]))
    got = crawl.crawl(paths, _site([ART]), max_pages=5, get=web, pause=0, today=DAY)
    assert got["archived"] == 1
    with store.connect(paths, "blog.example.org", create=False) as con:
        row = store.page(con, ART)
        assert row is not None and row["status"] == "ok" and row["archived"] == 1


def test_no_copy_in_either_archive_stays_blocked(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    web = _blocked_site(_pages([]))
    crawl.crawl(paths, _site([ART]), max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "blog.example.org", create=False) as con:
        row = store.page(con, ART)
        assert row is not None and row["status"] == "blocked"
