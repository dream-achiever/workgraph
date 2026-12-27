# SPDX-License-Identifier: Apache-2.0
"""Goal crawl of the website index (ADR-0077 §39): goal, scorer, frontier,
inventory, dedup, coverage, why, rescore, feedback, model rerank, CLI, MCP."""

from __future__ import annotations

import datetime as dt
import io
import json
import sqlite3
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import bookmarks
from workgraph.agents.study import siteindex_coverage as cov
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_dedup as dedup
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_http as http
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_terms as terms
from workgraph.agents.study import siteindex_why as why

DAY = dt.date(2026, 11, 29)
B = "https://learn.example.org"
H = "learn.example.org"
GOAL_TEXT = "system design: caching, sharding, consistent hashing, rate limiting, raft"


def _words(topic: str, n: int = 90) -> str:
    """A distinct body about ``topic`` (no two pages share their text)."""
    base = f"{topic} explained step by step. " + " ".join(
        f"{topic} detail {i} covers point {i * 7} of {topic}." for i in range(n // 8)
    )
    return f"<p>{base}</p>"


def _page(title: str, body: str, head: str = "") -> bytes:
    return (
        f"<html><head><title>{title} | Example Learn</title>{head}</head>"
        f"<body><nav><a href='/login'>Log in</a></nav><main>{body}</main></body></html>"
    ).encode()


def _http(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]


LESSONS = [
    ("caching", "Caching"),
    ("sharding", "Sharding"),
    ("consistent-hashing", "Consistent hashing"),
    ("rate-limiting", "Rate limiting"),
]


def site_pages() -> dict[str, Any]:
    p: dict[str, Any] = {
        f"{B}/robots.txt": f"User-agent: *\nSitemap: {B}/sitemap.xml\n".encode(),
        f"{B}/sitemap.xml": (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/'
            'sitemap/0.9">'
            + "".join(
                f"<url><loc>{B}{u}</loc></url>"
                for u in ["/courses/sd/consistent-hashing", "/mirror/sharding"]
                + [f"/recipes/pasta-{i}" for i in range(10)]
            )
            + "</urlset>"
        ).encode(),
        f"{B}/": _page(
            "Home",
            "<h1>Learn</h1><a href='/courses/sd/'>System design course</a>"
            "<a href='/recipes/'>Recipes</a><a href='/news/'>News</a>"
            + "".join(
                f"<a href='/news/sd-{i}'>System design news {i}</a>" for i in range(20)
            )
            + "<a href='/tag/sharding'>Sharding</a>"
            "<a href='/blog/caching-copy'>Caching notes</a>"
            "<a href='/account/'>Your account</a>" + _words("welcome", 40),
            "<link rel='alternate' type='application/rss+xml' href='/feed.xml'>",
        ),
        f"{B}/courses/sd/": _page(
            "System Design Course",
            "<h1>System Design Course</h1><ol>"
            + "".join(f"<li><a href='/courses/sd/{s}'>{t}</a></li>" for s, t in LESSONS)
            + "</ol>",
        ),
        f"{B}/recipes/": _page(
            "Recipes",
            "<h1>Recipes</h1><ul>"
            + "".join(
                f"<li><a href='/recipes/pasta-{i}'>Pasta dish {i}</a></li>"
                for i in range(12)
            )
            + "</ul>",
        ),
        f"{B}/news/": _page(
            "News",
            "<h1>News</h1><ul>"
            + "".join(
                f"<li><a href='/news/sd-{i}'>System design news {i}</a></li>"
                for i in range(20)
            )
            + "</ul>",
        ),
        f"{B}/tag/sharding": _page(
            "Sharding",
            "<h1>Sharding</h1><a href='/courses/sd/sharding'>Sharding lesson</a>"
            "<a href='/courses/sd/consistent-hashing'>Consistent hashing</a>",
        ),
        f"{B}/blog/caching-copy": _page(
            "Caching notes",
            _words("caching copy"),
            f"<link rel='canonical' href='{B}/courses/sd/caching'>",
        ),
        f"{B}/feed.xml": (
            "<?xml version='1.0'?><rss><channel><title>x</title><item>"
            f"<title>Raft consensus explained</title><link>{B}/blog/raft</link>"
            "<pubDate>Mon, 02 Nov 2026 00:00:00 GMT</pubDate></item></channel></rss>"
        ).encode(),
        f"{B}/blog/raft": _page(
            "Raft consensus explained", _words("raft leader election")
        ),
    }
    for i, (slug, title) in enumerate(LESSONS):
        nxt = LESSONS[i + 1][0] if i + 1 < len(LESSONS) else ""
        head = f"<link rel='next' href='/courses/sd/{nxt}'>" if nxt else ""
        p[f"{B}/courses/sd/{slug}"] = _page(
            title,
            f"<h1>{title}</h1><h2>{title} in practice</h2>" + _words(title.lower()),
            head,
        )
    p[f"{B}/mirror/sharding"] = (
        p[f"{B}/courses/sd/sharding"]
        .replace(b"<title>Sharding |", b"<title>Mirror of sharding |")
        .replace(b"rel='next'", b"rel='x'")
    )
    for i in range(12):
        p[f"{B}/recipes/pasta-{i}"] = _page(
            f"Pasta dish {i}", _words(f"tomato basil {i}")
        )
    for i in range(20):
        p[f"{B}/news/sd-{i}"] = _page(
            f"Weather update {i}", _words(f"rain forecast {i}")
        )
    return p


class FakeWeb:
    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str, private: dict[str, str] | None = None) -> bytes:
        self.calls.append(url)
        got = self.pages.get(url)
        if got is None:
            raise _http(url, 404)
        return bytes(got)


def _bookmark(paths: HubPaths, extra: dict[str, dict[str, Any]] | None = None) -> None:
    items = {
        f"{B}/": {"host": H, "route": "skip", "type": "home", "priority": 0},
        **(extra or {}),
    }
    bookmarks.save(paths, {"scanned": DAY.isoformat(), "items": items})


def _paths(tmp_path: Path) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    _bookmark(paths)
    return paths


def _goal() -> gm.Goal:
    return gm.from_text("sd", GOAL_TEXT)


def _crawl(
    paths: HubPaths, web: FakeWeb, goals: list[gm.Goal] | None, **kw: Any
) -> dict[str, Any]:
    site = next(s for s in crawl.candidates(paths, alive=False) if s["host"] == H)
    return crawl.crawl(
        paths,
        site,
        max_pages=kw.pop("max_pages", 300),
        minutes=5,
        get=web,
        pause=0,
        today=kw.pop("today", DAY),
        goals=goals,
        **kw,
    )


def _status(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, H, create=False) as con:
        return {
            r["url"]: r["status"] for r in con.execute("SELECT url, status FROM pages")
        }


# ------------------------------------------------------------- goal and terms


def test_terms_stem_forms_together_and_phrases_split() -> None:
    assert terms.stem("caching") == terms.stem("cache") == terms.stem("cached")
    assert terms.stem("databases") == terms.stem("database")
    assert terms.phrases("Consistent hashing and virtual nodes") == [
        ("consistent", "hash"),
        ("virtual", "node"),
    ]
    assert terms.phrases("design") == []  # a generic word alone is no topic
    assert (
        terms.slug_words(f"{B}/blog/consistent-hashing.html")
        == " blog consistent hashing"
    )


def test_goal_from_text_adds_preset_synonyms_level_and_validates() -> None:
    g = gm.from_text("x", "senior system design for interviews")
    labels = {t["label"] for t in g.topics}
    assert {"shard", "consistent hash"} <= labels  # preset system-design pulled in
    assert g.level == "expert"
    assert "lesson" in g.kinds
    with pytest.raises(ValueError, match="preset"):
        gm.from_text("x", "", preset="nope")
    with pytest.raises(ValueError, match="kind"):
        gm.from_text("x", "caching", kinds=["podcast"])
    with pytest.raises(ValueError, match="topic"):
        gm.from_text("x", "the and of")


def test_active_goals_modes_save_clear_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    assert gm.active(paths, "auto") == []  # no goal: the classic crawl
    assert gm.active(paths, "on", ["dsa"])[0].source == "roles"
    gm.save(paths, gm.from_text("sd", GOAL_TEXT))
    assert [g.name for g in gm.active(paths, "auto")] == ["sd"]
    assert gm.active(paths, "off") == []
    with pytest.raises(ValueError):
        gm.active(paths, "sometimes")
    from workgraph.agents.study import targets

    targets.add(paths, "Acme", rounds=["hld"])
    names = [g.name for g in gm.active(paths, "auto", today=DAY)]
    assert names == ["sd", "target:acme"]
    assert gm.clear(paths, "sd") == 1
    assert [g.source for g in gm.active(paths, "auto", today=DAY)] == ["target"]
    v1 = gm.version(gm.active(paths, "auto", today=DAY))
    gm.mark(paths, f"{B}/x", "useful", "*", "Bloom filters in practice")
    g = gm.active(paths, "auto", today=DAY)[0]
    assert f"{B}/x" in g.useful and "bloom filter" in {t["label"] for t in g.topics}
    # that topic is the role's own: the mark pins its page, nothing else moves
    assert gm.version([g]) == v1


# ------------------------------------------------------------------- scorer


def test_link_scores_topic_listing_negative_and_series() -> None:
    goals = [_goal()]
    good = score.link(goals, f"{B}/courses/sd/caching", "Caching")
    assert good.content >= 0.7 and any("cach" in w for w in good.why)
    assert (
        score.link(goals, f"{B}/recipes/pasta-1", "Pasta dish 1").best < score.QUEUE_MIN
    )
    assert score.link(goals, f"{B}/account/", "System design account").best == 0
    assert score.link(goals, f"{B}/fr/courses/sd/caching", "Caching").best == 0
    late = score.link(goals, f"{B}/blog/page/6", "Older posts")
    assert late.content == 0 and late.hub < score.QUEUE_MIN
    tag = score.link(goals, f"{B}/tag/sharding", "Sharding")
    assert tag.content == 0 and tag.hub >= 0.9
    assert score.link(goals, f"{B}/tag/cooking", "Cooking").best == 0
    nxt = score.link(goals, f"{B}/courses/sd/lesson-9", "Next", parent=0.9, nxt=True)
    assert nxt.content >= 0.8 and "next in a relevant series" in nxt.why


def test_page_scores_title_kind_level_and_marks() -> None:
    g = _goal()
    row = {
        "url": f"{B}/a",
        "title": "Sharding | Site",
        "headings": ["Sharding", "Consistent hashing"],
        "text": "sharding " * 50,
        "kind": "lesson",
        "tier": "intermediate",
    }
    s = score.page([g], row)["sd"]
    assert s.content >= 0.8 and "lesson wanted" in s.why
    off = score.page(
        [g], {**row, "title": "Pasta", "headings": ["Tomato"], "text": "basil " * 50}
    )
    assert off["sd"].content < score.RELEVANT
    g.level = "expert"
    low = score.page([g], {**row, "tier": "foundation"})["sd"]
    assert low.content < s.content and "beginner level" in low.why
    g.not_useful.append(f"{B}/a")
    assert score.page([g], row)["sd"].content == 0


def test_area_skips_date_folders() -> None:
    from workgraph.agents.study.siteindex_inventory import area_of

    assert area_of(f"{B}/blog/2017/09/03/dns-post/") == "/blog/"
    assert area_of(f"{B}/courses/sd/caching") == "/courses/sd/"
    assert area_of(f"{B}/news/sd-1") == "/news/"
    assert area_of(f"{B}/") == "/"


def test_dedup_canonical_and_simhash() -> None:
    raw = f"<link rel='canonical' href='{B}/courses/sd/caching'>"
    assert dedup.canonical(raw, f"{B}/blog/copy") == f"{B}/courses/sd/caching"
    assert dedup.canonical(raw, f"{B}/courses/sd/caching") == ""  # itself
    assert (
        dedup.canonical("<link rel=canonical href='https://other.org/x'>", f"{B}/a")
        == ""
    )
    a = dedup.simhash(" ".join(f"word{i} topic{i % 7}" for i in range(200)))
    b = dedup.simhash(" ".join(f"word{i} topic{i % 7}" for i in range(200)) + " extra")
    c = dedup.simhash(" ".join(f"other{i} thing{i % 5}" for i in range(200)))
    assert a and dedup.distance(a, b) <= dedup.NEAR < dedup.distance(a, c)
    assert dedup.simhash("too short") == ""


# ------------------------------------------------------------------- crawl


def test_goal_crawl_reads_every_relevant_page_and_skips_the_rest(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    web = FakeWeb(site_pages())
    got = _crawl(paths, web, [_goal()])
    st = _status(paths)
    for slug, _ in LESSONS:  # the whole course, incl. the sitemap-only lesson
        assert st[f"{B}/courses/sd/{slug}"] == "ok"
    assert st[f"{B}/blog/raft"] == "ok"  # found only through the site's feed
    recipes = [u for u in web.calls if "/recipes/pasta" in u]
    assert recipes == []  # listed, never fetched
    assert f"{B}/account/" not in web.calls
    assert st[f"{B}/blog/caching-copy"] == "duplicate"  # canonical points elsewhere
    assert st[f"{B}/mirror/sharding"] == "duplicate"  # same text as the lesson
    news = [u for u in web.calls if "/news/sd-" in u]
    assert len(news) == frontier.SATURATE  # the section stopped giving goal pages
    assert got["goal"]["saturated"] == 20 - frontier.SATURATE
    assert got["stopped"] == "every relevant page listed is read"
    assert got["goal"]["relevant_unread"] == 0
    with store.connect(paths, H, create=False) as con:
        listed = {r[0] for r in con.execute("SELECT url FROM inventory")}
        assert f"{B}/recipes/pasta-3" in listed  # kept for a later goal
        sec = con.execute(
            "SELECT saturated FROM sections WHERE area='/news/'"
        ).fetchone()
        assert sec[0] == 1
        g = con.execute(
            "SELECT content FROM page_goal WHERE url=? AND goal='sd'",
            (f"{B}/courses/sd/caching",),
        ).fetchone()
        assert g[0] >= score.RELEVANT


def test_without_goals_the_crawl_is_the_classic_one(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    web = FakeWeb(site_pages())
    got = _crawl(paths, web, None)
    assert "goal" not in got and got["stopped"] == "queue empty"
    assert any("/recipes/pasta" in u for u in web.calls)  # everything is read
    assert _status(paths)[f"{B}/blog/caching-copy"] == "ok"  # no dedup


def test_goal_change_rescores_offline_and_marks_dormant(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    web = FakeWeb(site_pages())
    _crawl(paths, web, [_goal()])
    before = len(web.calls)
    cooking = gm.from_text("cook", "pasta, recipes")
    with store.connect(paths, H) as con:
        fr = frontier.Frontier([cooking], lambda u: u.startswith(B))
        fr.start(con, lambda m: None)
        assert store.get_meta(con, "goal_ver") == gm.version([cooking])
        dormant = con.execute(
            "SELECT dormant FROM pages WHERE url=?", (f"{B}/courses/sd/caching",)
        ).fetchone()[0]
        assert dormant == 1  # kept, never deleted
        queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    assert len(web.calls) == before  # nothing fetched to score again
    assert f"{B}/recipes/pasta-3" in queued  # listed earlier, wanted now
    got = _crawl(paths, web, [cooking])
    assert _status(paths)[f"{B}/recipes/pasta-3"] == "ok"
    assert got["goal"]["relevant_pages"] >= 10


def test_switching_from_classic_scores_its_queue(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    web = FakeWeb(site_pages())
    _crawl(paths, web, None, max_pages=3)  # classic: home + recipes etc. queued
    with store.connect(paths, H, create=False) as con:
        assert con.execute(
            "SELECT COUNT(*) FROM queue WHERE url LIKE '%/recipes/pasta%'"
        ).fetchone()[0]
    web.calls.clear()
    _crawl(paths, web, [_goal()])
    assert not [u for u in web.calls if "/recipes/pasta" in u]
    assert _status(paths)[f"{B}/courses/sd/rate-limiting"] == "ok"


def test_conditional_get_keeps_unchanged_pages_and_widens_revisits(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    web = FakeWeb(site_pages())
    seen: list[tuple[str, str, str]] = []

    def cond(url: str, etag: str, modified: str) -> http.Got:
        seen.append((url, etag, modified))
        if etag:
            return http.Got(None, etag, modified)
        return http.Got(web(url), f'"{len(seen)}"', "")

    _crawl(paths, web, [_goal()], cond=cond)
    url = f"{B}/courses/sd/caching"
    with store.connect(paths, H, create=False) as con:
        etag = store.page(con, url)["etag"]
        assert etag
        fr = frontier.Frontier([_goal()], lambda u: True)
        assert fr.fresh(con, url, DAY + dt.timedelta(days=5), "")
        assert not fr.fresh(
            con, url, DAY + dt.timedelta(days=frontier.REVISIT_RELEVANT), ""
        )
    with store.connect(paths, H) as con:
        store.enqueue(con, url, 0, 9.0, "bookmark")
    got = _crawl(paths, web, [_goal()], cond=cond, today=DAY + dt.timedelta(days=30))
    assert (url, etag, "") in seen
    assert got["goal"]["unchanged"] >= 1
    with store.connect(paths, H, create=False) as con:
        p = store.page(con, url)
        assert p["interval"] == frontier.REVISIT_RELEVANT * 2
        assert p["fetched"] == (DAY + dt.timedelta(days=30)).isoformat()


def test_crawl_delay_from_robots_lengthens_the_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    pages = site_pages()
    pages[f"{B}/robots.txt"] = b"User-agent: *\nCrawl-delay: 4\n"
    slept: list[float] = []
    monkeypatch.setattr(crawl.time, "sleep", slept.append)
    site = next(s for s in crawl.candidates(paths, alive=False) if s["host"] == H)
    crawl.crawl(
        paths,
        site,
        max_pages=2,
        get=FakeWeb(pages),
        pause=1.0,
        today=DAY,
        goals=[_goal()],
    )
    # the pause counts from the request: the fake web answers at once
    assert slept and all(s == pytest.approx(4.0, abs=0.1) for s in slept)


class _Clock:
    """``time`` for the crawl: each page read takes ``took`` seconds."""

    def __init__(self, took: float) -> None:
        self.now, self.took, self.slept = 1000.0, took, []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.now += s


@pytest.mark.parametrize(("took", "waits"), [(0.3, 0.7), (1.5, None)])
def test_pause_counts_from_the_request_so_a_slow_page_waits_less(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, took: float, waits: float | None
) -> None:
    paths = _paths(tmp_path)
    clock = _Clock(took)
    monkeypatch.setattr(crawl, "time", clock)
    web = FakeWeb(site_pages())

    def slow(url: str, private: dict[str, str] | None = None) -> bytes:
        if not url.endswith(("robots.txt", ".xml")):
            clock.now += took
        return web(url)

    site = next(s for s in crawl.candidates(paths, alive=False) if s["host"] == H)
    got = crawl.crawl(
        paths, site, max_pages=3, get=slow, pause=1.0, today=DAY, goals=[_goal()]
    )
    assert got["read"] >= 2
    if waits is None:  # the page took longer than the pause: no idle second
        assert clock.slept == []
    else:  # pages still start at least one pause apart
        assert clock.slept and all(s == pytest.approx(waits) for s in clock.slept)


# ---------------------------------------------------- coverage, why, feedback


def test_coverage_why_and_gap_suggestions(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _bookmark(
        paths,
        {
            "https://raftbook.example.com/paxos-vs-raft": {
                "host": "raftbook.example.com",
                "route": "study",
                "type": "article",
                "title": "Leader election deep dive",
                "priority": 0,
            }
        },
    )
    g = gm.from_text("sd", GOAL_TEXT + ", leader election, bloom filters")
    web = FakeWeb(site_pages())
    _crawl(paths, web, [g])
    out = cov.coverage(paths, [g])
    topics = {t["topic"]: t for t in out["goals"][0]["topics"]}
    assert topics["cach"]["pages"] >= 1 and topics["cach"]["best"]["site"] == H
    gaps = {x["topic"]: x["try"] for x in out["goals"][0]["gaps"]}
    assert "bloom filter" in gaps
    assert gaps.get("leader election") in (None, ["raftbook.example.com"])
    site = out["sites"][H]
    assert site["relevant_read"] >= 5 and site["recall"] == 1.0
    assert "/news/" in site["saturated"] and site["duplicates"] == 2
    w = why.why(paths, f"{B}/courses/sd/caching", [g])
    assert w["verdict"] == "indexed: relevant to the goal" and w["goals"][0]["why"]
    assert why.why(paths, f"{B}/recipes/pasta-2", [g])["verdict"].startswith(
        "listed only"
    )
    assert why.why(paths, f"{B}/blog/caching-copy", [g])["verdict"].startswith(
        "not kept: duplicate"
    )
    st = _status(paths)
    skipped = next(
        f"{B}/news/sd-{i}" for i in range(20) if f"{B}/news/sd-{i}" not in st
    )
    assert why.why(paths, skipped, [g])["verdict"].startswith("skipped: its section")
    assert (
        why.why(paths, "https://nowhere.example.net/x", [g])["verdict"]
        == "no index for this site yet"
    )
    rows = [{"url": f"{B}/courses/sd/caching"}, {"url": f"{B}/recipes/"}]
    assert [r["url"] for r in cov.rank(paths, rows, "sd")] == [
        f"{B}/courses/sd/caching"
    ]
    assert cov.rank(paths, rows, "") == rows


def test_feedback_marks_change_scores_on_rescore(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    gm.save(paths, _goal())
    _crawl(paths, FakeWeb(site_pages()), gm.active(paths))
    url = f"{B}/courses/sd/caching"
    gm.mark(paths, url, "not-useful", "sd")
    goals = gm.active(paths)
    with store.connect(paths, H) as con:
        frontier.rescore(con, goals)
        assert store.page(con, url)["content"] == 0
    gm.mark(paths, url, "clear")
    with store.connect(paths, H) as con:
        frontier.rescore(con, gm.active(paths))
        assert store.page(con, url)["content"] >= score.RELEVANT


def test_model_rerank_moves_only_borderline_pages_a_little(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_review_model as rm
    from workgraph.agents.study import siteindex_score_model as sm

    paths = _paths(tmp_path)
    g = _goal()
    _crawl(paths, FakeWeb(site_pages()), [g])
    a, b = f"{B}/courses/sd/caching", f"{B}/tag/sharding"
    with store.connect(paths, H) as con:
        con.execute("UPDATE page_goal SET content=0.45 WHERE url IN (?, ?)", (a, b))
        con.execute(
            "UPDATE page_goal SET content=0.9 WHERE url=?",
            (f"{B}/courses/sd/sharding",),
        )
    monkeypatch.setattr(rm, "models", lambda rt, p: (["fake:1b"], ""))

    class Rt:
        def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, str]:
            assert "Goal:" in user
            return {
                "text": json.dumps(
                    {"pages": [{"n": 1, "score": 3}, {"n": 2, "score": 0}]}
                )
            }

    moved, why_ = sm.rerank(paths, H, [g], [a, b, f"{B}/courses/sd/sharding"], rt=Rt())
    assert (moved, why_) == (2, "")
    with store.connect(paths, H, create=False) as con:
        got = dict(
            con.execute("SELECT url, content FROM page_goal WHERE goal='sd'").fetchall()
        )
        assert got[a] == pytest.approx(0.65) and got[b] == pytest.approx(0.25)
        assert got[f"{B}/courses/sd/sharding"] == 0.9  # not borderline: untouched
        assert store.page(con, a)["dormant"] == 0
    assert (
        sm.parse("garbage", 2) == {}
        and sm.parse('{"pages":[{"n":5,"score":2}]}', 2) == {}
    )


# ------------------------------------------------------- store, run, CLI, MCP


def test_old_index_gets_goal_columns_in_place(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    p = store.db_path(paths, H)
    p.parent.mkdir(parents=True)
    con = sqlite3.connect(p)
    con.executescript(
        "CREATE TABLE pages (url TEXT PRIMARY KEY, title TEXT, kind TEXT, "
        "section TEXT, headings TEXT, text TEXT, lastmod TEXT, fetched TEXT, "
        "status TEXT, signed INTEGER DEFAULT 0, depth INTEGER DEFAULT 0, via TEXT, "
        "archived INTEGER DEFAULT 0, "
        "bookmarked INTEGER DEFAULT 0, tier TEXT DEFAULT '');"
        "CREATE TABLE queue (url TEXT PRIMARY KEY, depth INTEGER, prio REAL, via TEXT);"
        "INSERT INTO pages(url, status) VALUES ('u', 'ok');"
    )
    con.commit()
    con.close()
    with store.connect(paths, H) as con:
        store.update_page(con, "u", content=0.7, hash="ab")
        assert store.page(con, "u")["content"] == 0.7
        store.save_page(con, {"url": "u", "status": "ok", "text": "t"})
        assert store.page(con, "u")["hash"] == "ab"  # a page read again keeps them
        assert store.get_meta(con, "schema") == store.SCHEMA
        with pytest.raises(ValueError):
            store.update_page(con, "u", title="x")


def test_run_uses_saved_goals_and_classic_without(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_run

    paths = _paths(tmp_path)
    kw: dict[str, Any] = dict(
        get=FakeWeb(site_pages()),
        is_signed=lambda h, host: False,
        today=DAY,
        pause=0,
        signin_first=False,
        pages=300,
    )
    out = siteindex_run.run(paths, **kw)
    assert "goal" not in out["sites"][H]
    gm.save(paths, _goal())
    logs: list[str] = []
    out = siteindex_run.run(paths, log=logs.append, **kw)
    assert "goal" in out["sites"][H] and "border" not in out["sites"][H]
    assert any(line.startswith("site goals: sd") for line in logs)


def _cli(argv: list[str], paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> str:
    from workgraph.agents.study import cli
    from workgraph.agents.study import config as cfgmod

    parser = cli.argparse.ArgumentParser()
    s = parser.add_subparsers(dest="study_command")
    cli.cli_site.add_parsers(s)
    args = parser.parse_args(argv)
    assert cli.cli_site.HANDLERS["site"](args, paths, cfgmod.load(paths)) == 0
    return capsys.readouterr().out


def test_cli_goal_coverage_why_mark_rescore_explore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    assert "no goals" in _cli(["site", "goal"], paths, capsys)
    out = _cli(
        ["site", "goal", GOAL_TEXT, "--name", "sd", "--level", "expert"], paths, capsys
    )
    assert "goal sd:" in out and "level expert" in out and "## sd [manual]" in out
    _crawl(paths, FakeWeb(site_pages()), gm.active(paths))
    out = _cli(["site", "coverage"], paths, capsys)
    assert "## sd:" in out and H in out and "100%" in out
    for word in ("list", "show"):  # lists the goals; never makes a goal "list"
        out = _cli(["site", "goal", word], paths, capsys)
        assert "## sd [manual]" in out and f"goal {word}:" not in out
    assert [g.name for g in gm.active(paths)] == ["sd"]
    out = _cli(["site", "why", f"{B}/courses/sd/caching"], paths, capsys)
    assert "indexed: relevant to the goal" in out and "goal sd: content" in out
    assert "not-useful" in _cli(
        ["site", "mark", f"{B}/courses/sd/caching", "not-useful"], paths, capsys
    )
    assert f"{H}:" in _cli(["site", "rescore"], paths, capsys)
    out = _cli(["site", "explore", "sharding", "--goal", "sd"], paths, capsys)
    assert "/courses/sd/sharding" in out and "(goal " in out
    assert "/courses/sd/caching" not in out  # marked not useful
    out = _cli(["site", "goal", "--mode", "off"], paths, capsys)
    assert "goal crawl: off" in out and "no goals" in out
    _cli(["site", "goal", "--mode", "auto", "--clear"], paths, capsys)
    assert gm.active(paths) == []


def test_mcp_site_explore_goal_filter_and_coverage(tmp_path: Path) -> None:
    from workgraph.mcp.server import build_site_explore

    paths = _paths(tmp_path)
    gm.save(paths, _goal())
    _crawl(paths, FakeWeb(site_pages()), gm.active(paths))
    out = build_site_explore("sharding", goal="sd", paths=paths)
    assert "goal sd:" in out and f"recall {H}: 100%" in out and " goal=" in out
    plain = build_site_explore("sharding", paths=paths)
    assert "goal sd:" not in plain
    assert "no such goal" in build_site_explore("sharding", goal="zzz", paths=paths)


def test_off_goal_budget_grows_with_goal_pages_read(tmp_path: Path) -> None:
    """developer.okta.com: 34 off-goal and 76 goal pages stored; a fixed
    budget of 30 stopped every run before one read (2026-12-15)."""
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        fr = frontier.Frontier([_goal()], lambda u: True, off_budget=30)

        def add(n: int, content: float, tag: str) -> None:
            for i in range(n):
                store.save_page(con, {"url": f"{B}/{tag}{i}", "status": "ok"})
                con.execute(
                    "UPDATE pages SET content=?, hub=0 WHERE url=?",
                    (content, f"{B}/{tag}{i}"),
                )

        add(34, 0.1, "off")
        assert fr.stop(con)  # nothing on goal yet: the budget stops it
        add(10, 0.9, "on")
        assert fr.stop(con) == ""  # 34 < 30 + 10: goal pages earn room
        add(6, 0.1, "more")
        assert "off-goal budget 30" in fr.stop(con)  # 40 >= 40


# --------------------------------------- no count limit on goal pages (default)


def _goal_ok(paths: HubPaths) -> int:
    with store.connect(paths, H, create=False) as con:
        return int(
            con.execute(
                "SELECT COUNT(*) FROM pages WHERE status='ok' AND content>=?",
                (score.RELEVANT,),
            ).fetchone()[0]
        )


def test_a_page_count_stops_goal_pages_only_with_goal_limits(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    got = _crawl(paths, FakeWeb(site_pages()), [_goal()], max_pages=2)
    assert got["read"] == 2  # goal limits on: the old count


def test_without_goal_limits_the_count_is_for_off_goal_pages(tmp_path: Path) -> None:
    capped = _paths(tmp_path / "a")
    _crawl(capped, FakeWeb(site_pages()), [_goal()], max_pages=2)
    free = _paths(tmp_path / "b")
    got = _crawl(
        free, FakeWeb(site_pages()), [_goal()], max_pages=2, goal_unlimited=True
    )
    assert _goal_ok(free) > _goal_ok(capped)  # goal pages: no count limit
    assert got["goal"]["off_goal"] <= 2  # off-goal pages keep the run's count
    st = _status(free)
    for slug, _ in LESSONS:
        assert st[f"{B}/courses/sd/{slug}"] == "ok"


def test_deep_goal_links_are_followed_only_without_goal_limits(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    deep = frontier.MAX_DEPTH if hasattr(frontier, "MAX_DEPTH") else 5
    with store.connect(paths, H) as con:
        capped = frontier.Frontier([_goal()], lambda u: True, max_depth=deep)
        free = frontier.Frontier(
            [_goal()], lambda u: True, max_depth=deep, goal_unlimited=True
        )
        goal = f"{B}/courses/sd/consistent-hashing-deep"
        off = f"{B}/recipes/pasta-deep"
        assert not capped.offer(con, goal, "Consistent hashing", "link", deep + 3)
        assert free.offer(con, goal, "Consistent hashing", "link", deep + 3)
        assert not free.offer(con, off, "Pasta recipe", "link", deep + 3)
