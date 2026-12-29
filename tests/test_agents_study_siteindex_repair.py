# SPDX-License-Identifier: Apache-2.0
"""Site status issues repaired by rule, and each hour (2026-12-20):

- the page reader no longer keeps a thin first ``<article>`` (a headline card)
  when the post sits in a later element (antirez.com: 29 of 3,892 characters);
- a guessed well-known path that answers with the site's shell is ``empty``,
  not "a page that matters read as almost nothing" (engineering.zalando.com);
- thin goal pages are read again first after the reader changes;
- ``siteindex_repair`` applies those rules to stored pages every hour from the
  heal step, site by site from a saved cursor, skipping a busy index."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

from test_agents_study_siteindex import LONG
from test_agents_study_siteindex_resilience import SITEMAP, Web
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_guess as guess
from workgraph.agents.study import siteindex_heal as heal
from workgraph.agents.study import siteindex_reader as reader
from workgraph.agents.study import siteindex_repair as repair
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import sites
from workgraph.agents.study.siteindex_extract import Extract

DAY = dt.date(2026, 12, 20)
NOW = dt.datetime(2026, 12, 20, 15, 0)
POST = "Linked lists are composable: split or glue two lists in O(1). " * 40


# ------------------------------------------------------------ page reader
def _html(body: str) -> str:
    return f"<html><head><title>T</title></head><body>{body}</body></html>"


def test_a_thin_first_article_beside_the_post_reads_the_post() -> None:
    raw = _html(
        "<header><h1>&lt;antirez&gt;</h1></header>"
        "<section><article><h2><a href='/news/138'>In defense of linked lists"
        "</a></h2></article></section>"
        f"<topcomment><article class='comment'><pre>{POST}</pre></article>"
        "</topcomment>"
    )
    _, text = sites.page_text(raw)
    assert "composable" in text and len(text) > 2000


def test_a_long_first_article_is_kept_as_before() -> None:
    raw = _html(
        f"<article><p>{POST}</p></article><article><p>{'Other. ' * 500}</p></article>"
    )
    _, text = sites.page_text(raw)
    assert "composable" in text and "Other." not in text


def test_a_short_page_and_a_page_without_main_are_unchanged() -> None:
    small = _html("<article><p>Only a short note.</p></article><p>Footer.</p>")
    assert sites.page_text(small)[1] == "Only a short note."
    plain = _html(f"<div><p>{POST}</p></div>")
    assert "composable" in sites.page_text(plain)[1]


def test_short_cards_on_a_listing_read_the_whole_body() -> None:
    cards = "".join(
        f"<article><h2>Post {i}</h2><p>One line about post {i}.</p></article>"
        for i in range(40)
    )
    _, text = sites.page_text(_html(cards))
    assert "Post 0" in text and "Post 39" in text


# ------------------------------------------------------- guessed shells
def _ex(text: str, links: int = 0, outline: int = 0) -> Extract:
    ex = Extract(url="https://x.example.com/course")
    ex.text = text
    ex.links = [(f"https://x.example.com/{i}", "t") for i in range(links)]
    ex.outline = [(f"https://x.example.com/o{i}", "t") for i in range(outline)]
    return ex


def test_shell_is_thin_with_few_links_and_no_outline() -> None:
    assert guess.shell(_ex("Zalando Engineering Blog"))
    assert guess.shell(_ex("x" * 399, links=2))
    assert not guess.shell(_ex("x" * 400))
    assert not guess.shell(_ex("short", links=3))
    assert not guess.shell(_ex("short", outline=1))


def _save(con: Any, url: str, text: str, via: str, bookmarked: bool = False) -> None:
    store.save_page(
        con,
        {"url": url, "title": "t", "text": text, "status": "ok", "depth": 1,
         "fetched": "2026-12-01", "kind": "page", "via": via,
         "bookmarked": bookmarked},
    )  # fmt: skip


def _status(con: Any, url: str) -> str:
    return str(
        con.execute("SELECT status FROM pages WHERE url=?", (url,)).fetchone()[0]
    )


def test_guessed_only_for_well_known_never_a_bookmark(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "x.example.com") as con:
        _save(con, "https://x.example.com/course", "shell", guess.VIA)
        _save(con, "https://x.example.com/learn", "shell", guess.VIA, True)
        _save(con, "https://x.example.com/post", "shell", "link")
        assert guess.guessed(con, "https://x.example.com/new", guess.VIA)
        # a refresh of a page first stored from a guess is still a guess
        assert guess.guessed(con, "https://x.example.com/course", "refresh")
        assert not guess.guessed(con, "https://x.example.com/learn", guess.VIA)
        assert not guess.guessed(con, "https://x.example.com/post", "link")


def test_settle_marks_stored_shells_empty_and_out_of_search(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    h = "x.example.com"
    with store.connect(paths, h) as con:
        shell = f"https://{h}/course"
        real = f"https://{h}/guides"
        marked = f"https://{h}/learn"
        linked = f"https://{h}/post"
        _save(con, shell, "Zalando Engineering Blog", guess.VIA)
        _save(con, real, LONG, guess.VIA)
        _save(con, marked, "Zalando Engineering Blog", guess.VIA, True)
        _save(con, linked, "Zalando Engineering Blog", "link")
        done = guess.settle(con, DAY.isoformat())
        fts = {r[0] for r in con.execute("SELECT url FROM fts")}
        assert done == [shell]
        assert _status(con, shell) == "empty"
        assert shell not in fts and real in fts
        assert {_status(con, u) for u in (real, marked, linked)} == {"ok"}
        assert guess.settle(con, DAY.isoformat()) == []  # still the next hour


SHELL = (
    b"<html><head><title>Blog</title></head><body><main>Zalando</main></body></html>"
)


def _site(host: str) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "seeds": [], "whole": True,
            "home": False, "bookmarks": 0}  # fmt: skip


def _article(title: str) -> bytes:
    return (
        f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1>"
        f"<p>{LONG}</p></main></body></html>"
    ).encode()


def test_the_crawl_stores_a_guessed_shell_as_empty_not_a_failure(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    h = "guess.example.org"
    web = Web(
        {
            f"https://{h}/robots.txt": b"User-agent: *\n",
            f"https://{h}/sitemap.xml": SITEMAP,
            f"https://{h}/": _article("Home"),
            f"https://{h}/course": SHELL,  # the app shell, not a 404
            f"https://{h}/learn": _article("Learn caching"),
        }
    )
    got = crawl.crawl(paths, _site(h), max_pages=40, get=web, pause=0, today=DAY)
    with store.connect(paths, h, create=False) as con:
        assert _status(con, f"https://{h}/course") == "empty"
        assert _status(con, f"https://{h}/learn") == "ok"
        fts = {r[0] for r in con.execute("SELECT url FROM fts")}
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    assert f"https://{h}/course" not in fts
    # empty is an outcome, never retried (the other guesses are 404s)
    assert f"https://{h}/course" not in queued
    assert got["read"] >= 2


def test_a_bookmarked_short_page_is_never_a_guess(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    h = "mark.example.org"
    tiny = (
        b"<html><head><title>Cheat</title></head><body><main>"
        b"git rebase -i HEAD~3 squashes the last three commits into one."
        b"</main></body></html>"
    )
    web = Web(
        {f"https://{h}/robots.txt": b"User-agent: *\n", f"https://{h}/course": tiny}
    )
    site = _site(h) | {"seeds": [f"https://{h}/course"], "whole": False}
    crawl.crawl(paths, site, max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, h, create=False) as con:
        assert _status(con, f"https://{h}/course") != "empty"


# ------------------------------------------------- thin pages read first
def _goal_page(con: Any, url: str, text: str, goal: float = 0.6) -> None:
    store.save_page(
        con,
        {"url": url, "title": url, "text": text, "status": "ok", "depth": 2,
         "fetched": "2026-12-01", "kind": "page"},
    )  # fmt: skip
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) VALUES (?, 'g', ?, 0, '')",
        (url, goal),
    )


def test_stale_lists_thin_goal_pages_first(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "t.example.com") as con:
        _goal_page(con, "https://t.example.com/best", LONG, 0.9)
        _goal_page(con, "https://t.example.com/thin", "## In defense of", 0.6)
        got = [u for u, _ in reader.stale(con, "2026-12-20")]
    assert got == ["https://t.example.com/thin", "https://t.example.com/best"]


def test_queue_thin_takes_thin_pages_within_limit_and_tries(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "t.example.com") as con:
        for i in range(4):
            _goal_page(con, f"https://t.example.com/thin{i}", "## Title only")
        _goal_page(con, "https://t.example.com/long", LONG)
        first = reader.queue_thin(con, DAY, limit=3, ver="v1")
        assert len(first) == 3 and "https://t.example.com/long" not in first
        second = reader.queue_thin(con, DAY, limit=3, ver="v1")
        assert second == ["https://t.example.com/thin3"]  # queued ones wait
        con.execute("DELETE FROM queue")  # read, still thin: a second try
        assert len(reader.queue_thin(con, DAY, limit=10, ver="v1")) == 4
        con.execute("DELETE FROM queue")
        # MAX_TRIES (2) per page for one reader: never a loop
        assert reader.queue_thin(con, DAY, limit=10, ver="v1") == []
        assert reader.queue_thin(con, DAY, limit=0, ver="v1") == []
        assert reader.queue_thin(con, DAY, limit=5, ver="") == []


# ------------------------------------------------------ hourly repair
def _two_sites(paths: HubPaths) -> None:
    for h in ("a.example.com", "b.example.com"):
        with store.connect(paths, h) as con:
            _save(con, f"https://{h}/course", "shell", guess.VIA)
            _save(con, f"https://{h}/guides", LONG, guess.VIA)


def test_repair_settles_shells_on_every_site_and_reports(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _two_sites(paths)
    out = repair.run(paths, NOW)
    assert out["sites"] == 2 and out["left"] == 0
    assert out["fixed"]["guess_shell"] == 2
    with store.connect(paths, "a.example.com") as con:
        assert _status(con, "https://a.example.com/course") == "empty"
    text = "\n".join(repair.lines(out))
    assert "guess_shell 2" in text and "https://a.example.com/course" in text
    again = repair.run(paths, NOW)
    assert again["fixed"]["guess_shell"] == 0
    assert "nothing to repair" in "\n".join(repair.lines(again))
    assert repair.load(paths)["total"]["guess_shell"] == 2


def test_repair_goes_on_from_its_cursor_when_time_runs_out(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _two_sites(paths)
    first = repair.run(paths, NOW, seconds=0)  # no time: nothing, cursor kept
    assert first["sites"] == 0 and first["left"] == 2
    calls: list[str] = []

    def count(con: sqlite3.Connection, ver: str) -> int:
        calls.append(
            con.execute("SELECT value FROM meta WHERE key='host'").fetchone()[0]
        )
        return 0

    rule = repair.Rule("probe", "probe", count, lambda con, day: [])
    repair.run(paths, NOW, rules=(rule,))
    assert len(calls) == 2


def test_a_busy_or_broken_index_never_stops_the_pass(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths = HubPaths(home=tmp_path)
    _two_sites(paths)
    real = repair._site

    def flaky(p: HubPaths, host: str, *a: Any) -> dict[str, list[str]]:
        if host == "a.example.com":
            raise sqlite3.OperationalError("database is locked")
        return real(p, host, *a)

    monkeypatch.setattr(repair, "_site", flaky)
    out = repair.run(paths, NOW)
    assert out["busy"] == 1 and out["fixed"]["guess_shell"] == 1
    assert "1 busy (next hour)" in "\n".join(repair.lines(out))


def test_heal_ends_with_the_repair_and_survives_its_failure(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths = HubPaths(home=tmp_path)
    _two_sites(paths)
    out = heal.run(paths, now=NOW)
    assert out["repair"]["fixed"]["guess_shell"] == 2
    assert any("site repair: 2 of 2" in r for r in heal.lines(out))
    report = (heal.folder(paths) / "heal.md").read_text()
    assert "guess_shell 2" in report
    assert heal.run(paths, now=NOW, repair_seconds=0)["repair"] == {}

    def boom(*a: Any, **k: Any) -> dict[str, Any]:
        raise RuntimeError("repair broke")

    monkeypatch.setattr(repair, "run", boom)
    assert heal.run(paths, now=NOW)["repair"] == {}  # the heal still ends


def test_a_thin_page_scored_on_its_headline_is_still_read_again(
    tmp_path: Path,
) -> None:
    """antirez.com posts cut to their title scored 0.0: only a re-read shows
    they fit, so the thin list takes any goal score (best first); guessed
    paths are the guess rule's."""
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "t.example.com") as con:
        _goal_page(con, "https://t.example.com/news/138", "## In defense", 0.0)
        _goal_page(con, "https://t.example.com/news/164", "## Redis", 0.75)
        _save(con, "https://t.example.com/course", "shell", guess.VIA)
        got = [u for u, _ in reader.thin_stale(con, "v1", "2026-12-20")]
    assert got == ["https://t.example.com/news/164", "https://t.example.com/news/138"]


# ------------------------------------------------------------ <base href>
def test_relative_links_resolve_against_the_page_base() -> None:
    from workgraph.agents.study.siteindex_extract import doc_base, extract

    raw = (
        '<html><head><base href="/"><title>Salary</title></head><body><main>'
        f'<p>{LONG}</p><a href="in/salary/lead--t">Lead</a></main></body></html>'
    )
    url = "https://6figr.com/in/salary/algorithms--s"
    links = [u for u, _ in extract(url, raw).links]
    assert "https://6figr.com/in/salary/lead--t" in links
    assert not any("salary/in/salary" in u for u in links)
    # no base, or a base on another site: the page's own address, as before
    assert doc_base(url, "<html></html>") == url
    assert doc_base(url, '<base href="https://cdn.other.com/">') == url


def test_doubled_paths_leave_the_queue_and_search_each_hour(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    h = "6figr.com"
    bad = f"https://{h}/in/salary/in/salary/lead--t"
    real = f"https://{h}/in/salary/lead--t"
    docs = f"https://{h}/docs/docs/intro"  # one repeated segment: a real address
    with store.connect(paths, h) as con:
        _save(con, bad, LONG, "link")
        _save(con, docs, LONG, "link")
        store.enqueue(con, f"https://{h}/in/salary/in/salary/x--t", 2, 0.5, "link")
        store.enqueue(con, real, 2, 0.5, "link")
    out = repair.run(paths, NOW)
    assert out["fixed"]["bad_address"] == 2
    with store.connect(paths, h) as con:
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        fts = {r[0] for r in con.execute("SELECT url FROM fts")}
        assert _status(con, bad) == "duplicate" and bad not in fts
        assert _status(con, docs) == "ok" and docs in fts
    assert real in queued and not any("salary/in/salary" in u for u in queued)
    assert repair.run(paths, NOW)["fixed"]["bad_address"] == 0


# ------------------------------------------------------------ forwards
FORWARD = (
    "<!DOCTYPE html><html><head><title>Content moved</title>"
    '<meta http-equiv="refresh" content="0; url={to}"/></head></html>'
)


def test_the_goal_read_turns_a_forward_into_moved_not_short() -> None:
    from types import SimpleNamespace

    import pytest

    from workgraph.agents.study import siteindex_crawl_goal as cg
    from workgraph.agents.study.bookmarks_readers import ReadError

    def cond(url: str, tag: str, mod: str) -> Any:
        to = "https://ec.example.com/posts/validate-commands-cqrs/"
        return SimpleNamespace(
            body=FORWARD.format(to=to).encode(), etag="", modified=""
        )

    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(store._DDL)
    try:
        with pytest.raises(ReadError) as err:
            cg.read_cond(con, "https://ec.example.com/2019/02/20/validate/", cond)
    finally:
        con.close()
    assert err.value.target == "https://ec.example.com/posts/validate-commands-cqrs/"  # type: ignore[attr-defined]


def test_short_failures_are_read_again_once_per_reader_not_bookmarks(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "f.example.com") as con:
        for path, marked in (("/ref/dp", False), ("/mine", True)):
            store.mark(con, f"https://f.example.com{path}", "short", "2026-12-10")
            con.execute(
                "UPDATE pages SET bookmarked=?, depth=1 WHERE url=?",
                (int(marked), f"https://f.example.com{path}"),
            )
        got = reader.queue_thin(con, DAY, limit=10, ver="v1")
    assert got == ["https://f.example.com/ref/dp"]


def test_a_host_never_indexed_is_left_to_the_discard(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "1.bp.blogspot.com") as con:
        _save(con, "https://1.bp.blogspot.com/course", "shell", guess.VIA)
    out = repair.run(paths, NOW)
    assert out["of"] == 0 and out["fixed"]["guess_shell"] == 0


def test_failed_guesses_no_page_links_to_are_empty_not_failures(
    tmp_path: Path,
) -> None:
    """praxistao.com kept 23 of its own guesses as failures (2026-12-23)."""
    paths = HubPaths(tmp_path)
    h = "https://a.example.com"
    with store.connect(paths, "a.example.com") as con:
        for path in ("/cheatsheet", "/blog", "/learn", "/posts/raft"):
            store.mark(con, h + path, "short", "2026-12-19")
        store.enqueue(con, f"{h}/cheatsheet", 1, 2.5, "retry")
        con.execute("UPDATE pages SET bookmarked=1 WHERE url=?", (f"{h}/learn",))
        con.execute(
            "INSERT INTO edges(src, dst, rel) VALUES (?, ?, 'links')",
            (f"p:{h}/", f"p:{h}/blog"),
        )
        assert guess.guessed(con, f"{h}/cheatsheet", "retry")
        assert not guess.guessed(con, f"{h}/blog", "retry")  # the site links to it
        assert not guess.guessed(con, f"{h}/learn", "retry")  # your bookmark
    out = repair.run(paths)
    assert out["fixed"]["guess_failed"] == 1
    with store.connect(paths, "a.example.com") as con:
        assert _status(con, f"{h}/cheatsheet") == "empty"
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert f"{h}/cheatsheet" not in queued
        for path in ("/blog", "/learn", "/posts/raft"):
            assert _status(con, h + path) == "short"


def test_repair_turns_a_read_bookmarks_row_into_a_re_read(tmp_path: Path) -> None:
    """Invariant I2 (ambitionbox.com, 10 pages, 2026-12-26): rows an older
    version queued as ``bookmark`` for indexed pages waited for the site's
    next crawl; the hourly repair settles them. So does a ``link`` row a second
    crawl left for a page being read (cadenceworkflow.io, 2 pages, 2026-12-29):
    its site was over its budget, so no crawl reached the row. A new cause still
    shows: I2 is checked after each site run, before the hourly repair."""
    from workgraph.agents.study.siteindex import invariants

    paths = HubPaths(home=tmp_path)
    h = "a.example.com"
    read, failed, new, link = (f"https://{h}/{p}" for p in ("r", "f", "n", "l"))
    with store.connect(paths, h) as con:
        _goal_page(con, read, LONG)
        _goal_page(con, link, LONG)
        store.save_page(con, {"url": failed, "status": "blocked", "text": ""})
        for u in (read, failed, new):
            store.enqueue(con, u, 0, 3.0, "bookmark")
        store.enqueue(con, link, 1, 0.5, "link")
        assert invariants.i2(con)[0] == 2
    out = repair.run(paths, NOW)
    assert out["fixed"]["read_bookmark"] == 2
    assert out["samples"]["read_bookmark"] == [link, read]
    with store.connect(paths, h) as con:
        got = {r["url"]: (r["via"], r["prio"]) for r in con.execute(
            "SELECT url, via, prio FROM queue")}  # fmt: skip
        assert got[read] == ("refresh", 3.0)
        assert got[failed][0] == got[new][0] == "bookmark"  # not read: still wait
        assert got[link] == ("refresh", 0.5)  # its place in the queue is kept
        assert invariants.i2(con) == (0, [])
    assert repair.run(paths, NOW)["fixed"]["read_bookmark"] == 0
