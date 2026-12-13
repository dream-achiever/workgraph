# SPDX-License-Identifier: Apache-2.0
"""roadmap.sh draws a roadmap's topics with JavaScript: the page the crawl
reads links no topic. Its public ``/<roadmap>.json`` lists them, so the
roadmap page becomes its topic list and each topic page is read."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from test_agents_study_siteindex import LONG
from test_agents_study_siteindex_rotation import SITEMAP, Web
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_roadmapsh as roadmapsh
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import extract

DAY = dt.date(2026, 12, 13)
R = "https://roadmap.sh"
ROADMAP = f"{R}/inference-engineering"
KV = f"{R}/inference-engineering/kv-cache@kvId"
PAGED = f"{R}/inference-engineering/pagedattention@pagedId"
# what the crawl reads today: a title, one line, no topic link (215 chars)
SHELL = (
    b"<html><head><title>Inference Engineering</title></head><body>"
    b'<a href="/roadmaps">All Roadmaps</a><h1>Inference Engineering</h1>'
    b"<p>Step-by-step guide to becoming an Inference Engineer in 2026</p>"
    b"</body></html>"
)


def _node(nid: str, kind: str, label: str, y: float) -> dict[str, object]:
    return {
        "id": nid,
        "type": kind,
        "position": {"x": 0, "y": y},
        "data": {"label": label},
    }


DRAWING = json.dumps(
    {
        "title": "Inference Engineering",
        "description": "Step-by-step guide to becoming an Inference Engineer",
        "nodes": [
            _node("pagedId", "subtopic", "PagedAttention", 200),
            _node("kvId", "topic", " KV  Cache ", 100),
            _node("kvId", "topic", "KV Cache", 100),  # drawn twice: once
            _node("t1", "label", "Prerequisites", 50),  # a label, not a topic
            _node("emptyId", "subtopic", "", 300),  # no label: left out
        ],
    }
).encode()


def _topic(title: str) -> bytes:
    return (
        f"<html><head><title>{title}</title></head><body><main>"
        f"<h1>{title}</h1><p>{LONG}</p></main></body></html>"
    ).encode()


def _web() -> Web:
    return Web(
        {
            f"{R}/robots.txt": b"User-agent: *\nDisallow: /packs/\n",
            f"{R}/sitemap.xml": SITEMAP,
            ROADMAP: SHELL,
            f"{R}/inference-engineering.json": DRAWING,
            KV: _topic("KV Cache"),
            PAGED: _topic("PagedAttention"),
        }
    )


def _site(seeds: list[str]) -> dict[str, object]:
    return {
        "host": "roadmap.sh",
        "url": f"{R}/",
        "seeds": seeds,
        "whole": True,
        "home": False,
        "bookmarks": 0,
    }


def test_only_a_roadmap_start_page_is_a_roadmap() -> None:
    assert roadmapsh.roadmap_of(ROADMAP) == "inference-engineering"
    assert (
        roadmapsh.roadmap_of("https://www.roadmap.sh/system-design") == "system-design"
    )
    assert roadmapsh.roadmap_of(KV) == ""  # a topic page
    assert roadmapsh.roadmap_of(f"{R}/") == ""
    assert roadmapsh.roadmap_of(f"{R}/guides?x=1") == ""
    assert roadmapsh.roadmap_of("https://example.com/inference-engineering") == ""
    assert roadmapsh.topic_url("ie", "Latency vs. Throughput", "a_B-1") == (
        f"{R}/ie/latency-vs-throughput@a_B-1"
    )


def test_a_roadmap_without_topic_links_is_a_shell() -> None:
    assert roadmapsh.is_shell(ROADMAP, extract(ROADMAP, SHELL.decode()))
    real = SHELL.replace(b"</body>", f'<a href="{KV}">KV Cache</a></body>'.encode())
    assert not roadmapsh.is_shell(ROADMAP, extract(ROADMAP, real.decode()))
    # a long guide on the site is a real page, not a drawing
    guide = f"{R}/guides"
    long = f"<html><body><p>{LONG * 20}</p></body></html>"
    assert not roadmapsh.is_shell(guide, extract(guide, long))


def test_topics_in_drawing_order_without_labels_or_repeats() -> None:
    got = roadmapsh.topics(json.loads(DRAWING))
    assert got == [("kvId", "KV Cache"), ("pagedId", "PagedAttention")]
    assert roadmapsh.topics({"nodes": "x"}) == []


def test_no_json_or_no_topics_keeps_the_page_as_read() -> None:
    web = Web({})
    assert roadmapsh.read(ROADMAP, web) is None  # 404: a guide, not a roadmap
    assert roadmapsh.read(f"{R}/guides/http-caching", web) is None  # never asked
    assert web.calls == [(f"{R}/inference-engineering.json", {})]
    empty = Web({f"{R}/inference-engineering.json": b'{"nodes": []}'})
    assert roadmapsh.read(ROADMAP, empty) is None
    bad = Web({f"{R}/inference-engineering.json": b"<html>"})
    assert roadmapsh.read(ROADMAP, bad) is None


def test_a_roadmap_is_read_as_its_topics_and_each_topic_page_is_read(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    crawl.crawl(paths, _site([ROADMAP]), max_pages=10, get=_web(), pause=0, today=DAY)
    with store.connect(paths, "roadmap.sh", create=False) as con:
        home = store.page(con, ROADMAP)
        assert home is not None and home["status"] == "ok"
        assert "KV Cache" in home["text"] and "PagedAttention" in home["text"]
        for url in (KV, PAGED):  # queued from the topic list, then read
            page = store.page(con, url)
            assert page is not None and page["status"] == "ok", url


def test_shells_stored_before_are_read_again_once(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "roadmap.sh") as con:
        store.save_page(
            con, {"url": ROADMAP, "title": "IE", "text": "short", "status": "ok"}
        )
        done = f"{R}/system-design"  # a roadmap whose topics are linked
        store.save_page(con, {"url": done, "title": "SD", "text": "x", "status": "ok"})
        con.execute(
            "INSERT INTO edges(src, dst, rel) VALUES (?, ?, 'links')",
            (f"p:{done}", f"p:{done}/caching@abc"),
        )
        store.save_page(con, {"url": KV, "title": "KV", "text": "x", "status": "ok"})
        assert roadmapsh.requeue_shells(con, "2026-12-13") == 1
        (row,) = con.execute("SELECT url, via FROM queue").fetchall()
        assert tuple(row) == (ROADMAP, "refresh")  # a re-read: freshness won't skip
        con.execute("DELETE FROM queue")
        assert roadmapsh.requeue_shells(con, "2026-12-14") == 0  # once per index
    # end to end: the next run of an index seeded before reads the topics
    with store.connect(paths, "roadmap.sh") as con:
        store.set_meta(con, "seeded", "2026-12-01")
        con.execute("DELETE FROM meta WHERE key=?", (roadmapsh.SHELLS_META,))
        con.execute("DELETE FROM pages WHERE url=?", (KV,))
    crawl.crawl(paths, _site([]), max_pages=10, get=_web(), pause=0, today=DAY)
    with store.connect(paths, "roadmap.sh", create=False) as con:
        page = store.page(con, KV)
        assert page is not None and page["status"] == "ok"
