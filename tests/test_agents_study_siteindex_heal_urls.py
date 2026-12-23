# SPDX-License-Identifier: Apache-2.0
"""Site-index failures from bad addresses and server errors (2026-12-12):
non-ASCII paths (genai.owasp.org), backslashes from a page's scripts
(infoq.com), a script's ``undefined`` in a link (bugfree.ai) and HTTP 5xx
pages counted as "offline" (bugfree.ai, systemdesignschool.io)."""

from __future__ import annotations

import datetime as dt
import io
import urllib.error
from pathlib import Path
from typing import Any, ClassVar

from workgraph.agents.context import HubPaths
from workgraph.agents.study import feeds
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_outage as outage
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import links, norm_url

DAY = dt.date(2026, 12, 12)
LONG = " ".join(["Consistent hashing spreads keys over a ring of nodes."] * 20)


def _st(con: Any, url: str) -> str:
    row = store.page(con, url)
    assert row is not None, url
    return str(row["status"])


# ------------------------------------------------------------ non-ASCII paths
def test_wire_url_encodes_non_ascii_and_keeps_ascii_urls_as_they_are() -> None:
    url = "https://genai.owasp.org/resource/llm-애플리케이션/"
    assert feeds.wire_url(url) == (
        "https://genai.owasp.org/resource/llm-%EC%95%A0%ED%94%8C%EB%A6%AC%EC%BC%80"
        "%EC%9D%B4%EC%85%98/"
    )
    plain = "https://a.example/p%20q?page=2&x=a+b"
    assert feeds.wire_url(plain) == plain  # ASCII: untouched, escapes kept
    mixed = "https://a.example/caf%C3%A9/é?q=é"
    assert feeds.wire_url(mixed) == "https://a.example/caf%C3%A9/%C3%A9?q=%C3%A9"


def test_fetch_sends_a_non_ascii_url_encoded(monkeypatch: Any) -> None:
    sent: list[str] = []

    class Resp(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {}

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: Any) -> None:
            return None

    class Opener:
        def open(self, req: Any, timeout: float = 0) -> Resp:
            sent.append(req.full_url)
            return Resp(b"<html>ok</html>")

    checked: list[str] = []

    def check(u: str) -> str:
        checked.append(u)
        return u

    monkeypatch.setattr(feeds, "public_url", check)
    monkeypatch.setattr(feeds, "_OPENER", Opener())
    assert feeds.fetch("https://a.example/é") == b"<html>ok</html>"
    assert sent == ["https://a.example/%C3%A9"]
    assert checked == sent  # the guard checks the URL that is sent


def test_wire_url_encodes_the_host_alone_never_the_user_part() -> None:
    import urllib.parse

    wire = feeds.wire_url("http://ü@127.0.0.1:8080/x")
    assert wire.isascii()
    assert urllib.parse.urlsplit(wire).hostname == "127.0.0.1"
    assert urllib.parse.urlsplit(wire).port == 8080
    wire = feeds.wire_url("https://user@bücher.example:8443/é")
    assert urllib.parse.urlsplit(wire).hostname == "xn--bcher-kva.example"
    assert wire == "https://user@xn--bcher-kva.example:8443/%C3%A9"


# -------------------------------------------------------------- bad addresses
def test_norm_url_reads_a_backslash_as_a_slash() -> None:
    bad = "https://www.infoq.com/news/2026/09/cloudflare-dns-cache/\\\\\\"
    assert norm_url(bad) == "https://www.infoq.com/news/2026/09/cloudflare-dns-cache/"
    ok = "https://www.infoq.com/news/2026/09/cloudflare-dns-cache/"
    assert norm_url(ok) == ok  # unchanged


def test_links_skip_a_scripts_empty_value() -> None:
    raw = (
        '<a href="/course/undefined">x</a><a href="/course/null">y</a>'
        '<a href="/course/system-design">Course</a>'
    )
    got = [u for u, _ in links(raw, "https://bugfree.ai/", "bugfree.ai")]
    assert got == ["https://bugfree.ai/course/system-design"]


def test_settle_bad_urls_repairs_failed_and_queued_addresses(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    bad = "https://www.infoq.com/articles/graal/\\\\\\"
    good = "https://www.infoq.com/articles/graal/"
    junk = "https://www.infoq.com/course/undefined"
    queued_bad = "https://www.infoq.com/news/x/\\\\\\"
    with store.connect(paths, "infoq.com") as con:
        store.mark(con, bad, "network", "2026-12-11")
        store.mark(con, junk, "network", "2026-12-11")
        store.mark(con, "https://www.infoq.com/ok", "ok", "2026-12-11")
        store.enqueue(con, queued_bad, 1, 0.7, "link")
        store.enqueue(con, "https://www.infoq.com/fine", 1, 0.6, "link")
        assert outage.settle_bad_urls(con) == 3
        assert _st(con, bad) == "duplicate"
        assert _st(con, junk) == "duplicate"
        assert _st(con, "https://www.infoq.com/ok") == "ok"
        q = {r[0]: r[1] for r in con.execute("SELECT url, via FROM queue")}
        assert q == {
            good: "retry",
            "https://www.infoq.com/news/x/": "link",
            "https://www.infoq.com/fine": "link",
        }
        assert outage.settle_bad_urls(con) == 0  # nothing left to repair


def test_a_bookmarked_bad_address_is_left_alone(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    bad = "https://a.example/p/\\\\"
    with store.connect(paths, "a.example") as con:
        store.mark(con, bad, "short", "2026-12-11")
        con.execute("UPDATE pages SET bookmarked=1 WHERE url=?", (bad,))
        assert outage.settle_bad_urls(con) == 0
        assert _st(con, bad) == "short"


# ------------------------------------------------- HTTP 5xx is not "offline"
class Web:
    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        got = self.pages.get(url)
        if got is None:
            raise urllib.error.HTTPError(url, 404, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]
        if isinstance(got, int):
            raise urllib.error.HTTPError(url, got, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]
        return bytes(got)


def _site(host: str) -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "seeds": [],
        "whole": True,
        "home": False,
        "bookmarks": 1,
    }


def test_server_errors_in_a_row_do_not_stop_the_site(tmp_path: Path) -> None:
    host = "s.example.org"
    paths = HubPaths(tmp_path)
    broken = [f"https://{host}/p/{i}" for i in range(4)]
    good = f"https://{host}/p/good"
    page = f"<html><head><title>Good</title></head><body><p>{LONG}</p></body></html>"
    web = Web(
        {
            f"https://{host}/robots.txt": b"User-agent: *\n",
            **{u: 500 for u in broken},
            good: page.encode(),
        }
    )
    with store.connect(paths, host) as con:
        store.set_meta(con, "seeded", DAY.isoformat())
        for u in broken:
            store.enqueue(con, u, 1, 2.0, "retry")
        store.enqueue(con, good, 1, 1.0, "link")
    got = crawl.crawl(paths, _site(host), max_pages=5, get=web, pause=0, today=DAY)
    assert got["stopped"] != outage.STOPPED
    assert got["read"] == 1
    with store.connect(paths, host) as con:
        assert _st(con, good) == "ok"
        assert {_st(con, u) for u in broken} == {"network"}


def test_real_network_errors_in_a_row_still_stop_the_site(tmp_path: Path) -> None:
    host = "n.example.org"
    paths = HubPaths(tmp_path)
    down = [f"https://{host}/p/{i}" for i in range(4)]
    pages: dict[str, Any] = {f"https://{host}/robots.txt": b"User-agent: *\n"}

    def web(url: str, private: dict[str, str] | None = None) -> bytes:
        if url in pages:
            return bytes(pages[url])
        raise urllib.error.URLError("timed out")

    with store.connect(paths, host) as con:
        store.set_meta(con, "seeded", DAY.isoformat())
        for u in down:
            store.enqueue(con, u, 1, 2.0, "link")
    got = crawl.crawl(paths, _site(host), max_pages=5, get=web, pause=0, today=DAY)
    assert got["stopped"] == outage.STOPPED  # as before


def test_links_repair_a_typod_absolute_link_instead_of_joining_it_as_a_path() -> None:
    raw = (
        '<a href="(https:/levels.fyi/standard)">Standard</a>'
        '<a href="x/https:/levels.fyi/y">bad</a>'
        '<a href="/blog/pay(2025)">Pay</a>'
    )
    got = [u for u, _ in links(raw, "https://www.levels.fyi/blog/a", "levels.fyi")]
    assert got == [
        "https://levels.fyi/standard",
        "https://www.levels.fyi/blog/pay(2025)",  # brackets in a path stay
    ]


def test_settle_bad_urls_retires_a_typod_link_saved_as_a_path(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    bad = "https://www.levels.fyi/blog/(https:/levels.fyi/standard)"
    ok = "https://www.levels.fyi/blog/pay(2025)"
    with store.connect(paths, "levels.fyi") as con:
        store.mark(con, bad, "blocked", "2026-12-22")
        store.mark(con, ok, "blocked", "2026-12-22")
        store.enqueue(con, bad, 1, 0.7, "retry")
        assert outage.settle_bad_urls(con) == 1  # its queue row goes with it
        assert _st(con, bad) == "duplicate" and _st(con, ok) == "blocked"
        assert [r[0] for r in con.execute("SELECT url FROM queue")] == []
