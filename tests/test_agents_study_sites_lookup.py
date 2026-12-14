# SPDX-License-Identifier: Apache-2.0
"""Study reads the learning-site catalog per concept, follows the links those
pages make to find more sites, and draws more kinds of pictures.
No network: every fetch is a fake."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import diagram, mermaid, sites, sites_catalog, sites_lookup

DAY = dt.date(2026, 11, 24)
BODY = "B-tree indexes keep keys sorted in pages. " * 40


def _paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _page(title: str, links: str = "") -> bytes:
    return (
        f"<html><head><title>{title}</title></head><body><main><p>{BODY}</p>"
        f"{links}</main></body></html>"
    ).encode()


ROWS = [
    {"url": "https://db.example/", "paths": ["/blog/"], "tier": "expert",
     "topics": ["databases"], "why": ""},
    {"url": "https://ml.example/", "paths": [], "tier": "expert",
     "topics": ["ml"], "why": ""},
]  # fmt: skip
TABLE = {"databases": {"index", "b-tree", "database"}, "ml": {"model", "training"}}
SITEMAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://db.example/blog/b-tree-index-internals</loc></url>
<url><loc>https://db.example/blog/hiring-update</loc></url>
<url><loc>https://db.example/blog/lsm-trees</loc></url>
<url><loc>https://db.example/blog/b-tree-page-splits</loc></url>
<url><loc>https://db.example/blog/b-tree-index-locking</loc></url>
<url><loc>https://db.example/blog/vacuum</loc></url>
<url><loc>https://db.example/blog/index-tuning</loc></url>
<url><loc>https://db.example/blog/indexes-overview</loc></url>
<url><loc>https://db.example/blog/index-advisor</loc></url>
</urlset>"""


def _web(calls: list[str]):
    pages = {
        "https://db.example/robots.txt": (
            b"User-agent: *\nDisallow: /blog/b-tree-index-locking\n"
        ),
        "https://db.example/sitemap.xml": SITEMAP,
        "https://db.example/blog/b-tree-index-internals": _page(
            "B-tree index internals",
            '<a href="https://other.example/notes/b-tree-index-deep-dive">'
            "a deep dive on b-tree indexes</a>"
            '<a href="https://twitter.com/x/b-tree-index">tweet</a>',
        ),
        "https://db.example/blog/b-tree-page-splits": _page("B-tree page splits"),
        "https://other.example/robots.txt": b"",
        "https://other.example/notes/b-tree-index-deep-dive": _page(
            "A deep dive into B-tree index design"
        ),
    }

    def get(url: str) -> bytes:
        calls.append(url)
        if url in pages:
            return pages[url]
        raise OSError(f"404 {url}")

    return get


def _lookup(paths: HubPaths, calls: list[str], **kw):
    return sites_lookup.lookup(
        paths, "B-tree index", "backend", get=_web(calls), today=DAY, rows=ROWS,
        table=TABLE, pause=0, resolves=lambda h: True, **kw,
    )  # fmt: skip


def test_concept_goes_to_its_field_sites_only() -> None:
    fields = sites_lookup.field_scores("B-tree index", "", TABLE)
    assert fields == {"databases": 4}  # "b-tree" and "index", counted twice
    chosen = sites_lookup.candidates(ROWS, fields, set())
    assert [r["url"] for r in chosen] == ["https://db.example/"]
    assert sites_lookup.candidates(ROWS, fields, {"db.example"}) == []


def test_reads_matching_pages_respects_robots_and_finds_linked_site(
    tmp_path: Path,
) -> None:
    paths, calls = _paths(tmp_path), []
    out = _lookup(paths, calls)
    assert out["fields"] == ["databases"]
    # the address names the concept; robots.txt forbids the locking page
    assert out["read"] == [
        "https://db.example/blog/b-tree-index-internals",
        "https://db.example/blog/b-tree-page-splits",
    ]  # PER_SITE = 2
    assert "https://db.example/blog/b-tree-index-locking" not in calls
    assert "https://db.example/blog/hiring-update" not in calls
    # fewer than ENOUGH pages fit: the cited site is read; twitter is not
    assert out["linked"] == ["https://other.example/notes/b-tree-index-deep-dive"]
    assert not any("twitter" in c for c in calls)
    hosts = sites.lookup_hosts(paths)
    assert hosts["other.example"]["via"] == "linked"
    assert hosts["other.example"]["tier"] == "reference"
    assert hosts["db.example"]["via"] == "catalog"
    # the pages now ground the concept like a synced site's
    urls = [p["url"] for _, p in sites.matching(paths, "B-tree index", k=5)]
    assert "https://other.example/notes/b-tree-index-deep-dive" in urls
    assert next(h for h, _ in sites_lookup.found_sites(paths)) == "other.example"


def test_second_lookup_uses_cache_and_force_reuses_listing(tmp_path: Path) -> None:
    paths, calls = _paths(tmp_path), []
    _lookup(paths, calls)
    calls.clear()
    assert "skipped" in _lookup(paths, calls)  # looked up recently
    assert calls == []
    _lookup(paths, calls, force=True)
    assert "https://db.example/sitemap.xml" not in calls  # listing kept 14 days


def test_offline_stops_and_does_not_mark_concept(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    out = sites_lookup.lookup(
        paths, "B-tree index", get=_web([]), today=DAY,
        rows=[{**ROWS[0], "url": f"https://db{i}.example/"} for i in range(4)],
        table=TABLE, pause=0, resolves=lambda h: False,
    )  # fmt: skip
    assert out["stopped"] == "offline" and out["read"] == []
    assert not sites_lookup.looked_up(paths, "B-tree index", DAY)


def test_remove_drops_a_looked_up_host(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _lookup(paths, [])
    assert sites.remove(paths, "other.example")
    assert "other.example" not in sites.lookup_hosts(paths)
    assert all("other.example" not in str(p["url"]) for p in sites.pages(paths))


def test_out_links_keep_other_sites_with_text() -> None:
    raw = (
        '<a href="/local">x</a><a href="https://a.example/p/raft?x=1#y">Raft '
        'paper</a><a href="https://a.example/">home</a><a href="mailto:x">m</a>'
    )
    got = sites.out_links(raw, "https://me.example/post")
    assert got == [{"url": "https://a.example/p/raft", "text": "Raft paper"}]


def test_builtin_catalog_has_fields_for_every_topic() -> None:
    rows, table = sites_catalog.load(), sites_catalog.fields()
    assert len(rows) >= 200
    assert set(sites_catalog.topics(rows)) <= set(table)
    assert "databases" in sites_catalog.fields_of("B-tree indexes", table)


# ------------------------------------------------------------------ pictures
def test_new_shapes_render_svg_and_mermaid() -> None:
    specs = {
        "state": {"kind": "state", "start": "Follower",
                  "transitions": [{"from": "Follower", "to": "Candidate",
                                   "label": "timeout"},
                                  {"from": "Candidate", "to": "Leader"}]},
        "tree": {"kind": "tree", "root": "Storage",
                 "children": [{"label": "B-tree"}, {"label": "LSM",
                               "children": ["Leveled", "Tiered"]}]},
        "layers": {"kind": "layers", "layers": [{"label": "App"},
                   {"label": "TCP", "note": "reliable bytes"}]},
        "timeline": {"kind": "timeline", "events": [{"at": "t0", "label": "write"},
                     {"at": "t1", "label": "fsync"}]},
        "chart": {"kind": "chart", "unit": "ns",
                  "bars": [{"label": "L1", "value": 1},
                           {"label": "Disk", "value": "10,000,000"}]},
    }  # fmt: skip
    for kind, spec in specs.items():
        assert "<svg" in diagram.render(spec), kind
        assert mermaid.markdown(spec), kind
    assert "log scale" in diagram.render(specs["chart"])
    assert mermaid.markdown(specs["state"]).startswith("```mermaid\nstateDiagram-v2")
    assert "flowchart TD" in mermaid.markdown(specs["tree"])
    assert mermaid.markdown(specs["chart"]).startswith("| What | Value |")
    assert "<li>" in diagram.as_steps(specs["timeline"])
    assert "Candidate" in diagram.as_steps(specs["state"])


def test_bad_shapes_draw_nothing() -> None:
    for spec in (
        {"kind": "chart", "bars": [{"label": "x", "value": "lots"}]},
        {"kind": "timeline", "events": 5},
        {"kind": "layers", "layers": [{"label": "only one"}]},
        {"kind": "state", "transitions": "x"},
        {"kind": "tree"},
    ):
        assert diagram.render(spec) == ""
        assert mermaid.markdown(spec) == ""


# ------------------------------------------------------------------ outline
def test_outline_is_grounded_on_passages_and_keeps_two_visuals() -> None:
    import json

    from workgraph.agents.study import curriculum
    from workgraph.agents.study import generate as gen

    pick = curriculum.Pick(
        curriculum.Role("be", "Backend", "backend", ("B-tree index",)),
        "B-tree index",
        "manual",
    )
    seen: list[str] = []
    reply = {
        "title": "B-trees",
        "questions": [{"q": "Why?"}, {"q": "How?"}, {"q": "When?"}],
        "visuals": [
            {"kind": "chart", "bars": []},
            "not a picture",
            {"kind": "layers"},
            {"kind": "timeline"},
        ],
    }

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        seen.append(user)
        return json.dumps(reply)

    ps = [
        {"id": "R1", "title": "B-tree internals", "tier": "expert",
         "url": "https://db.example/b", "text": "Pages split at half full."}
    ]  # fmt: skip
    data = gen.outline(chat, "w", pick, 5, "", ps)
    assert "Pages split at half full." in seen[0]
    assert "Base the key points, the diagram" in seen[0]
    assert "timeline" in seen[0] and "chart" in seen[0]  # shapes offered
    assert [v["kind"] for v in data["visuals"]] == ["chart", "layers"]
    no_refs = gen.outline(chat, "w", pick, 5)
    assert "Base the key points" not in seen[1] and no_refs["title"] == "B-trees"


def test_file_names_are_not_words_and_a_rare_word_is_enough() -> None:
    assert sites_lookup.slug_words("https://a.example/copy/index.html") == "copy"
    slugs = [f"/blog/post-{i}" for i in range(400)] + [
        "/blog/raft-explained",
        "/blog/team-leadership",
        "/blog/leader-of-the-pack",
        "/blog/leader-leases",
    ]
    words = ["raft", "leader", "election"]
    assert sites_lookup.rare_word(words, slugs) == ""  # "election" is in none
    assert sites_lookup.rare_word(["raft", "leader"], slugs) == "raft"
    assert sites_lookup.rare_word(["raft"], slugs) == ""  # one word: must match
    assert not sites_lookup.fits(words, "https://a.example/blog/team-leadership")
    assert not sites_lookup.fits(words, "https://a.example/blog/leader-of-the-pack")
    assert sites_lookup.fits(words, "https://a.example/blog/leader-election")
    assert sites_lookup.fits(["b-tree", "index"], "https://a.example/b-tree", "b-tree")
    assert not sites_lookup.fits(["b-tree", "index"], "https://a.example/index-for-x")


def test_links_to_ips_and_local_names_are_never_followed() -> None:
    for host in ("127.0.0.1", "169.254.169.254", "[::1]", "localhost", "nas.local",
                 "10.0.0.5:8080", "svc.internal"):  # fmt: skip
        assert not sites_lookup._named_host(host), host
    assert sites_lookup._named_host("brooker.co.za")


def test_a_huge_sitemap_index_stops_at_the_lookup_limit(tmp_path: Path) -> None:
    """2026-12-14: the pack writer went silent for 100+ min reading a sitemap
    index of hundreds of children; the lookup now passes its own limit to
    ``sites.listing`` and keeps no cut-short list for 14 days."""
    import time

    children = "".join(
        f"<sitemap><loc>https://db.example/s{i}.xml</loc></sitemap>" for i in range(200)
    )
    index = (
        '<?xml version="1.0"?><sitemapindex '
        f'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{children}</sitemapindex>'
    ).encode()

    def get(url: str) -> bytes:
        if url.endswith("/robots.txt"):
            return b""
        if url.endswith("/sitemap.xml"):
            return index
        time.sleep(0.05)  # 200 children x 0.05 s = 10 s without the limit
        return SITEMAP

    paths = _paths(tmp_path)
    started = time.monotonic()
    sites_lookup.lookup(
        paths, "B-tree index", "backend", get=get, today=DAY, rows=ROWS[:1],
        table=TABLE, pause=0, resolves=lambda h: True, max_seconds=0.5,
    )  # fmt: skip
    assert time.monotonic() - started < 3
    assert sites_lookup.cached_listing(paths, "db.example", DAY) is None
