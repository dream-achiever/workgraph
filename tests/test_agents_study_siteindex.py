# SPDX-License-Identifier: Apache-2.0
"""Site index (ADR-0077 §39): extract, graph, crawl and query on a fake site."""

from __future__ import annotations

import datetime as dt
import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_extract as extract
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 11, 27)
B = "https://learn.example.org"
LONG = " ".join(["Caching keeps hot data close to the reader."] * 40)


def _page(title: str, body: str, head: str = "") -> bytes:
    return (
        f"<html><head><title>{title} | Example Learn</title>{head}</head>"
        f"<body><nav><a href='/login'>Log in</a></nav><main>{body}</main></body></html>"
    ).encode()


def _http(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]


CHEAT_ROWS = "".join(
    f"<tr><td>cmd{i}</td><td>does thing number {i} well</td></tr>" for i in range(10)
)
SITE: dict[str, Any] = {
    f"{B}/robots.txt": b"User-agent: *\nDisallow: /private/\n"
    b"Sitemap: https://learn.example.org/sitemap.xml\n",
    f"{B}/sitemap.xml": (
        b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/'
        b'sitemap/0.9"><url><loc>https://learn.example.org/private/x</loc></url>'
        b"<url><loc>https://learn.example.org/blog/2020/01/consistent-hashing</loc>"
        b"<lastmod>2020-01-02</lastmod></url></urlset>"
    ),
    f"{B}/": _page(
        "Home",
        "<h1>Learn</h1><a href='/courses/sd/'>System design course</a>"
        "<a href='/blog/'>Blog</a><a href='/cheatsheet/'>Cheatsheet</a>"
        "<a href='/interview-questions/'>Questions</a>"
        "<a href='https://other.example.com/x'>elsewhere</a>"
        "<a href='/logo.png'>logo</a>",
    ),
    f"{B}/courses/sd/": _page(
        "System Design Course",
        "<h1>System Design Course</h1><ol>"
        "<li><a href='/courses/sd/intro'>Introduction</a></li>"
        "<li><a href='/courses/sd/caching'>Caching</a></li>"
        "<li><a href='/courses/sd/sharding'>Sharding</a></li></ol>",
    ),
    f"{B}/courses/sd/intro": _page(
        "Intro",
        f"<h1>Intro to system design</h1><h2>Load balancing</h2><p>{LONG}</p>"
        "<a href='/courses/sd/caching'>Next</a>",
        "<link rel='next' href='/courses/sd/caching'>",
    ),
    f"{B}/courses/sd/caching": _page(
        "Caching",
        f"<h1>Caching</h1><h2>Cache eviction</h2><h2>Load balancing</h2><p>{LONG}</p>",
        "<link rel='next' href='/courses/sd/sharding'>",
    ),
    f"{B}/courses/sd/sharding": _page(
        "Sharding", f"<h1>Sharding</h1><h2>Consistent hashing</h2><p>{LONG}</p>"
    ),
    f"{B}/cheatsheet/": _page(
        "Git cheatsheet",
        "<h1>Git cheat sheet</h1><table><tr><th>Command</th><th>What</th></tr>"
        f"{CHEAT_ROWS}</table><p>{LONG}</p>",
    ),
    f"{B}/interview-questions/": _page(
        "Interview questions",
        "<h1>System design interview questions</h1>"
        "<h2>What is consistent hashing?</h2><h2>How does a cache evict entries?</h2>"
        f"<h2>Why shard a database at all?</h2><p>{LONG}</p>",
    ),
    f"{B}/blog/": _page(
        "Blog", "<h1>Blog</h1><a href='/blog/2020/01/consistent-hashing'>CH</a>"
    ),
    f"{B}/blog/2020/01/consistent-hashing": _page(
        "Consistent hashing", f"<h1>Consistent hashing</h1><p>{LONG}</p>"
    ),
    f"{B}/premium/lesson": _page(
        "Premium", "<p>Sign in to continue reading this lesson.</p>"
    ),
    f"{B}/old-page": _http(f"{B}/old-page", 404),
    f"{crawl.WAYBACK}{B}/old-page": _page(
        "Old page", f"<h1>Old page on queues</h1><p>{LONG}</p>"
    ),
}


class FakeWeb:
    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        self.calls.append((url, dict(private or {})))
        got = self.pages.get(url)
        if got is None:
            raise _http(url, 404)
        if isinstance(got, BaseException):
            raise got
        return bytes(got)


def _bookmark(paths: HubPaths, rows: dict[str, dict[str, Any]]) -> None:
    items = {}
    for url, r in rows.items():
        items[url] = {
            "host": bookmarks.host_of(url),
            "route": "study",
            "type": "article",
            "priority": 0,
            **r,
        }
    bookmarks.save(paths, {"scanned": DAY.isoformat(), "items": items})


def _site(paths: HubPaths) -> dict[str, Any]:
    _bookmark(
        paths,
        {
            f"{B}/": {"type": "home", "route": "skip"},
            f"{B}/premium/lesson": {},
            f"{B}/old-page": {},
        },
    )
    (s,) = [c for c in crawl.candidates(paths) if c["host"] == "learn.example.org"]
    return s


# ----------------------------------------------------------------- extract
def test_extract_reads_kind_structure_and_ignores_the_site_name() -> None:
    raw = SITE[f"{B}/courses/sd/"].decode()
    ex = extract.extract(f"{B}/courses/sd/", raw)
    assert ex.kind == "course"
    assert [u for u, _ in ex.outline] == [
        f"{B}/courses/sd/intro",
        f"{B}/courses/sd/caching",
        f"{B}/courses/sd/sharding",
    ]
    # links: same site only, no login, no images, no other hosts
    urls = {u for u, _ in extract.extract(f"{B}/", SITE[f"{B}/"].decode()).links}
    assert f"{B}/login" not in urls and not any("other.example" in u for u in urls)
    assert not any(u.endswith(".png") for u in urls)
    lesson = extract.extract(
        f"{B}/courses/sd/intro", SITE[f"{B}/courses/sd/intro"].decode()
    )
    assert lesson.next_url == f"{B}/courses/sd/caching"
    assert "load balancing" in lesson.topics
    # a site whose name has "Interview" in it: its blog is not interview prep
    blog = (
        _page("Blog", "<h1>Blog</h1>")
        .decode()
        .replace("Example Learn", "Tech Interview")
    )
    assert extract.extract(f"{B}/blog/", blog).kind == "blog"


def test_extract_cheats_skip_header_rows_and_questions_are_found() -> None:
    cs = extract.extract(f"{B}/cheatsheet/", SITE[f"{B}/cheatsheet/"].decode())
    assert cs.kind == "cheatsheet"
    assert cs.cheats[0] == ("cmd0", "does thing number 0 well")
    assert all(a != "Command" for a, _ in cs.cheats)
    iq = extract.extract(
        f"{B}/interview-questions/", SITE[f"{B}/interview-questions/"].decode()
    )
    assert iq.kind == "interview"
    assert "What is consistent hashing?" in iq.questions


def test_extract_wall_difficulty_and_listing_topics() -> None:
    wall = extract.extract(f"{B}/premium/lesson", SITE[f"{B}/premium/lesson"].decode())
    assert wall.wall
    prob = _page(
        "Two sum", "<h1>Two Sum</h1><p>Difficulty: Easy</p><p>Given an array</p>"
    )
    ex = extract.extract(f"{B}/problems/two-sum", prob.decode())
    assert ex.kind == "problem" and ex.difficulty == "easy" and ex.tier == "foundation"
    # "medium" in running text does not make a guide a problem
    guide = _page("Guide", f"<h1>Guide</h1><p>a medium sized team {LONG}</p>")
    assert extract.extract(f"{B}/guide-x", guide.decode()).difficulty == ""
    # a listing's headings are other pages' titles, not its topics
    listing = "".join(f"<h2>Post number {i}</h2>" for i in range(10))
    bl = extract.extract(f"{B}/blog/", _page("Blog", listing).decode())
    assert bl.topics == []


def test_norm_url_keeps_page_numbers_only() -> None:
    assert (
        extract.norm_url("HTTPS://X.org/a//b?utm=1&page=2#top")
        == "https://x.org/a/b?page=2"
    )


# --------------------------------------------------------- crawl and graph
def test_candidates_cover_whole_site_bookmarks_and_skip_social(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _bookmark(
        paths,
        {
            f"{B}/": {"type": "home", "route": "skip"},
            "https://twitter.com/x/status/1": {"type": "other", "route": "skip"},
            "https://github.com/a/b": {"type": "repo"},
            "https://www.linkedin.com/in/x": {"type": "home", "route": "skip"},
            "https://localhost:8080/": {"type": "home", "route": "skip"},
        },
    )
    got = {c["host"]: c for c in crawl.candidates(paths)}
    assert got["learn.example.org"]["home"] and got["learn.example.org"]["whole"]
    assert not got["github.com"]["whole"]  # page by page: only what you bookmarked
    assert "twitter.com" not in got and "localhost" not in str(got)


def test_crawl_indexes_the_whole_site_obeys_robots_and_archives(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    web = FakeWeb(SITE)
    got = crawl.crawl(paths, site, max_pages=50, get=web, pause=0, today=DAY)
    assert got["read"] >= 9 and got["walls"] == 1 and got["archived"] == 1
    assert f"{B}/private/x" not in [u for u, _ in web.calls]  # robots.txt
    assert not any(u.endswith("/login") for u, _ in web.calls)
    with store.connect(paths, "learn.example.org", create=False) as con:
        assert store.page(con, f"{B}/premium/lesson")["status"] == "signin"
        old = store.page(con, f"{B}/old-page")
        assert old["status"] == "ok" and old["archived"] == 1 and old["bookmarked"] == 1
        nxt = con.execute(
            "SELECT dst FROM edges WHERE src=? AND rel='next'",
            (f"p:{B}/courses/sd/intro",),
        ).fetchall()
        assert [r[0] for r in nxt] == [f"p:{B}/courses/sd/caching"]
        off = store.get_meta(con, "offerings")
        assert {"course", "cheatsheet", "interview", "post"} <= set(off["kinds"])
        assert off["items"]["cheat"] == 10 and off["items"]["question"] == 3
        courses = store.get_meta(con, "courses")
        assert courses[0]["title"].startswith("System Design Course")
        assert courses[0]["lessons"] == 3
    # a second run reads nothing again (fresh) and keeps the queue
    again = crawl.crawl(
        paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY
    )
    assert again["read"] == 0


def test_crawl_stops_on_429_and_keeps_good_copies(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    crawl.crawl(paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY)
    slow = dict(SITE)
    slow[f"{B}/cheatsheet/"] = _http(f"{B}/cheatsheet/", 429)
    with store.connect(paths, "learn.example.org") as con:
        store.enqueue(con, f"{B}/cheatsheet/", 0, 9.0, "test")
    later = DAY + dt.timedelta(days=40)  # stale: it is fetched again
    got = crawl.crawl(paths, site, max_pages=5, get=FakeWeb(slow), pause=0, today=later)
    assert "429" in got["stopped"]
    with store.connect(paths, "learn.example.org", create=False) as con:
        assert store.page(con, f"{B}/cheatsheet/")["status"] == "ok"  # copy kept
        assert (
            con.execute(
                "SELECT COUNT(*) FROM queue WHERE url=?", (f"{B}/cheatsheet/",)
            ).fetchone()[0]
            == 1
        )  # tried again next run


def test_crawl_budget_and_page_by_page_scope(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths) | {"budget": 3}
    got = crawl.crawl(paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY)
    assert got["read"] == 3 and "budget" in got["stopped"]
    narrow = {
        "host": "learn.example.org",
        "url": f"{B}/",
        "whole": False,
        "seeds": [f"{B}/courses/sd/"],
    }
    assert crawl._in_scope(f"{B}/courses/sd/caching", narrow)
    assert not crawl._in_scope(f"{B}/blog/", narrow)


# -------------------------------------------------------------------- query
def _indexed(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path)
    crawl.crawl(
        paths, _site(paths), max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY
    )
    return paths


def test_explore_path_explain_offers_status(tmp_path: Path) -> None:
    paths = _indexed(tmp_path)
    rows = query.explore(paths, "consistent hashing")
    assert rows and rows[0]["host"] == "learn.example.org"
    assert any("consistent-hashing" in r["url"] or "sharding" in r["url"] for r in rows)
    caching = [
        r
        for r in query.explore(paths, "cache eviction")
        if r["url"].endswith("caching")
    ]
    assert caching and caching[0]["in"]["title"].startswith("System Design Course")
    assert caching[0]["next"]["url"].endswith("/sharding")
    p = query.path(
        paths, "learn.example.org", f"{B}/courses/sd/intro", f"{B}/courses/sd/sharding"
    )
    assert [r["url"] for r in p][-1].endswith("/sharding") and len(p) == 3
    ex = query.explain(paths, "load balancing")
    assert ex["sites"]["learn.example.org"] >= 2
    assert ex["pages"][0]["tier"] in ("foundation", "intermediate")
    o = query.offers(paths, "learn.example.org")
    assert o["pages"]["ok"] >= 9 and o["core"]
    assert query.status(paths)[0]["host"] == "learn.example.org"
    topics = json.loads((store.root(paths) / "topics.json").read_text())
    assert "learn.example.org" in topics["load balancing"]
    with pytest.raises(FileNotFoundError):
        query.offers(paths, "nothing.example")
    assert query.explore(paths, "   ") == []


def test_a_page_added_after_the_first_run_is_queued(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = _site(paths)
    crawl.crawl(paths, site, max_pages=50, get=FakeWeb(SITE), pause=0, today=DAY)
    new = f"{B}/courses/sd/new-lesson"
    pages = dict(SITE) | {new: b"<html><title>New</title><p>new lesson</p></html>"}
    web = FakeWeb(pages)
    later = site | {"seeds": [*site["seeds"], new]}  # e.g. a company's blog path
    crawl.crawl(paths, later, max_pages=50, get=web, pause=0, today=DAY)
    assert new in [u for u, _ in web.calls]


def test_blog_replacing_a_company_site_is_alive_checked_and_dropped_when_dead(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_alive as alive

    paths = HubPaths(tmp_path)
    _bookmark(paths, {"https://netflix.com/": {"type": "home", "route": "skip"}})
    raw = crawl.candidates(paths, alive=False)
    blog = "netflixtechblog.com"  # not bookmarked itself, so the check adds it
    assert [b["host"] for b in crawl.blog_hosts(paths, raw)] == [blog]
    assert blog in {c["host"] for c in crawl.candidates(paths)}
    alive.save(paths, {blog: {"state": "dead", "detail": "every variant failed"}})
    assert blog not in {c["host"] for c in crawl.candidates(paths)}


def test_pack_pages_survive_company_swap_and_join_whole_bookmarked_sites(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_sources as sources

    paths = HubPaths(tmp_path)
    tih = "https://www.techinterviewhandbook.org/"
    _bookmark(paths, {tih: {"type": "home", "route": "skip"}})  # whole site
    sources.add_pack(paths, "behavioral")
    got = {c["host"]: c for c in crawl.candidates(paths)}
    # amazon.jobs is a career host, but the pack chose this page for its content
    assert got["amazon.jobs"]["seeds"] == [
        "https://www.amazon.jobs/content/en/our-workplace/leadership-principles"
    ]
    site = got["techinterviewhandbook.org"]
    assert site["whole"] and site["bookmarks"] == 1
    assert f"{tih}behavioral-interview-questions/" in site["seeds"]
