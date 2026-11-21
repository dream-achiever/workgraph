# SPDX-License-Identifier: Apache-2.0
"""Study sources: feed parsing, safety, article text, registry, self-healing,
discovery, learned quality, ranking and the corroboration gate (§13).
No network: every fetch is a fake."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import socket
from pathlib import Path
from typing import Any, ClassVar

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import article, curriculum, feeds, fresh, sources
from workgraph.agents.study.config import study_dir

TODAY = dt.date(2026, 11, 21)

RSS = b"""<?xml version="1.0"?><rss version="2.0"
 xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>KV cache offloading</title><link>https://ex.com/kv</link>
<pubDate>Fri, 20 Nov 2026 10:00:00 GMT</pubDate>
<description>&lt;p&gt;Teaser&lt;/p&gt;</description>
<content:encoded><![CDATA[<p>Full text. <!DOCTYPE html> in code.</p>]]>
</content:encoded>
</item>
<item><title>Old post</title><link>https://ex.com/old</link>
<pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
<item><title>No date</title><link>https://ex.com/x</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Agent evals</title><link rel="alternate" href="https://b.org/e"/>
<updated>2026-11-19T08:00:00Z</updated><summary>S</summary></entry></feed>"""

SITEMAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://a.com/engineering/building-effective-agents</loc>
<lastmod>2026-11-20T00:00:00Z</lastmod></url>
<url><loc>https://a.com/careers/x</loc><lastmod>2026-11-20</lastmod></url>
</urlset>"""


def _item(source: str, tier: str, title: str, day: int = 20, **kw: Any) -> feeds.Item:
    return feeds.Item(source, tier, title, f"https://{source}/{title}",
                      dt.date(2026, 11, day), **kw)  # fmt: skip


# ------------------------------------------------------------------ feeds
def test_rss_atom_and_sitemap_parse() -> None:
    rss = feeds.parse_feed(RSS, "ex", "official")
    assert [i.title for i in rss] == ["KV cache offloading", "Old post"]
    assert rss[0].summary == "Teaser" and "Full text." in rss[0].content
    atom = feeds.parse_feed(ATOM, "b", "expert")
    assert atom[0].url == "https://b.org/e" and atom[0].date == dt.date(2026, 11, 19)
    sm = feeds.parse_sitemap(SITEMAP, "a", "official", ["/engineering/"])
    assert [i.title for i in sm] == ["Building effective agents"]


def test_read_source_keeps_the_window_and_handles_hf_papers() -> None:
    src = {"name": "ex", "tier": "official", "url": "https://ex.com/feed"}
    items = feeds.read_source(src, TODAY, 14, lambda u: RSS)
    assert [i.title for i in items] == ["KV cache offloading"]
    paper = {"id": "1", "title": "P", "upvotes": 7, "summary": "abs"}
    paper["publishedAt"] = "2026-11-20T00:00:00Z"
    rows = [{"paper": paper}]
    hf = {"name": "hf", "tier": "papers", "kind": "hf-papers",
          "url": "https://h/api?date={day}"}  # fmt: skip
    got = feeds.read_source(hf, TODAY, 2, lambda u: json.dumps(rows).encode())
    assert len(got) == 2 and got[0].extra["upvotes"] == 7  # one request per day


def test_untrusted_xml_with_entities_is_refused() -> None:
    bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><r>&a;</r>'
    with pytest.raises(ValueError, match="DTD"):
        feeds.safe_xml(bomb)
    with pytest.raises(ValueError):
        feeds.safe_xml(b"<r><!ENTITY x 'y'></r>")
    feeds.safe_xml(RSS)  # a doctype inside escaped content is fine


def test_fetch_refuses_other_schemes_and_unzips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError):
        feeds.fetch("file:///etc/passwd")

    class Resp:
        headers: ClassVar[dict[str, str]] = {"Content-Encoding": "gzip"}

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, n: int) -> bytes:
            return gzip.compress(b"<rss/>")

    monkeypatch.setattr(feeds._OPENER, "open", lambda *a, **k: Resp())
    monkeypatch.setattr(socket, "getaddrinfo", _resolves("93.184.216.34"))
    assert feeds.fetch("https://ex.com/feed") == b"<rss/>"


def _resolves(ip: str) -> Any:
    return lambda *a, **k: [(2, 1, 6, "", (ip, 443))]


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "fd00::1"],
)
def test_fetch_refuses_private_and_metadata_addresses(
    monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _resolves(ip))
    with pytest.raises(ValueError, match="not a public address"):
        feeds.fetch("https://evil.example/x")


def test_redirect_to_a_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request as ur

    monkeypatch.setattr(socket, "getaddrinfo", _resolves("127.0.0.1"))
    handler = feeds._CheckedRedirect()
    req = ur.Request("https://ok.example/")
    with pytest.raises(ValueError):
        handler.redirect_request(  # type: ignore[no-untyped-call]
            req, None, 302, "Found", {}, "http://localhost/admin"
        )
    with pytest.raises(ValueError, match="http"):
        feeds.public_url("file:///etc/passwd")


def test_discover_feed_reads_the_alternate_link() -> None:
    page = b'<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'  # noqa: E501
    assert (
        feeds.discover_feed("https://s.io/", lambda u: page) == "https://s.io/feed.xml"
    )
    assert feeds.discover_feed("https://s.io/", lambda u: b"<html/>") == ""


# ------------------------------------------------------------------ article
def test_article_text_prefers_main_content() -> None:
    page = (
        "<html><nav><p>Menu menu menu menu menu menu menu menu</p></nav>"
        "<article><h2>How the KV cache is sharded across nodes</h2>"
        "<p>Each node keeps a slice of the cache keyed by prefix hash.</p>"
        "<script>evil()</script></article><footer><p>Copyright footer text here</p>"
        "</footer></html>"
    )
    text = article.main_text(page)
    assert "sharded" in text and "prefix hash" in text
    assert "Menu" not in text and "evil" not in text and "Copyright" not in text
    item = _item("ex", "official", "t", content="x" * 2000)
    assert article.full_text(item, lambda u: b"") == "x" * 2000  # feed has it all
    short = _item("ex", "official", "t", content="teaser")
    assert "prefix hash" in article.full_text(short, lambda u: page.encode())

    def boom(u: str) -> bytes:
        raise OSError("down")

    assert article.full_text(short, boom) == "teaser"


# ------------------------------------------------------------------ registry
def test_registry_merges_builtin_user_and_discovered(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    names = {s["name"] for s in sources.registry(paths)}
    assert {"openai", "anthropic", "hf-daily-papers", "medium-llm"} <= names
    user = study_dir(paths) / "sources.toml"
    user.parent.mkdir(parents=True)
    user.write_text(
        "[sources.openai]\nenabled = false\n"
        '[sources.mine]\nurl = "https://m/feed"\ntier = "expert"\n'
    )
    names = {s["name"] for s in sources.registry(paths)}
    assert "openai" not in names and "mine" in names
    assert all(s["tier"] in sources.TIERS for s in sources.registry(paths))


def test_collect_heals_a_moved_feed_then_rests_a_dead_one(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    user = study_dir(paths) / "sources.toml"
    user.parent.mkdir(parents=True)
    names = [s["name"] for s in sources.registry(paths)]
    user.write_text(
        "".join(f"[sources.{n}]\nenabled = false\n" for n in names)
        + '[sources.blog]\nurl = "https://blog.io/old"\ntier = "official"\n'
    )
    page = b'<link type="application/rss+xml" href="https://blog.io/new">'

    def get(url: str) -> bytes:
        if url == "https://blog.io/new":
            return RSS
        if url == "https://blog.io/":
            return page
        raise OSError("404")

    logs: list[str] = []
    for _ in range(sources.HEAL_AFTER):
        sources.collect(paths, {"ai"}, TODAY, 14, logs.append, get)
    h = sources.load_state(paths)["health"]["blog"]
    assert h["url"] == "https://blog.io/new" and h["fail_streak"] == 0
    assert any("moved its feed" in m for m in logs)
    items = sources.collect(paths, {"ai"}, TODAY, 14, logs.append, get)
    assert [i.title for i in items] == ["KV cache offloading"]

    def dead(url: str) -> bytes:
        raise OSError("gone")

    state = sources.load_state(paths)
    state["health"]["blog"].pop("url")
    sources.save_state(paths, state)
    for _ in range(sources.HEAL_AFTER):
        sources.collect(paths, {"ai"}, TODAY, 14, logs.append, dead)
    h = sources.load_state(paths)["health"]["blog"]
    assert h["rest_until"] == "2026-11-28"
    assert any(
        "resting until 2026-11-28" in line for line in sources.report(paths, TODAY)
    )


def test_aggregator_links_discover_new_sources(tmp_path: Path) -> None:
    state: dict[str, Any] = {"health": {}, "discovered": {}}
    items = [_item("hacker-news", "aggregator", f"t{i}") for i in range(3)]
    for it in items:
        it.url = "https://newblog.dev/post"
    page = b'<link type="application/atom+xml" href="/atom.xml">'
    sources._discover(state, [], items, lambda u: page, lambda m: None)
    assert state["discovered"]["newblog-dev"]["url"] == "https://newblog.dev/atom.xml"
    assert state["discovered"]["newblog-dev"]["tier"] == "community"
    assert "newblog.dev" in state["discover_tried"]


def test_quality_learns_from_the_ledger_once_per_answer(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    led = study_dir(paths) / "quality.jsonl"
    led.parent.mkdir(parents=True)
    rows = [
        {"at": "1", "pack": "p", "q": "a", "confirmed": 2, "sources": ["bad"]},
        {"at": "1", "pack": "p", "q": "a", "confirmed": 2, "sources": ["bad"]},
        {"at": "2", "pack": "p", "q": "b", "confirmed": 0, "sources": ["good"]},
    ]
    led.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    q = sources.quality(paths)
    assert q["good"] == 1.0 and q["bad"] == pytest.approx(1 / 3)


# ------------------------------------------------------------------ fresh
def test_rank_rewards_corroboration_and_caps_each_source() -> None:
    items = [
        _item("medium-llm", "community", "Speculative decoding in production"),
        _item("openai", "official", "Speculative decoding in production at scale"),
        *[_item("hf", "papers", f"Paper {n}") for n in range(6)],
    ]
    ranked = fresh.rank(items, TODAY, 14, {})
    top = ranked[0]
    assert top[0].source == "openai" and top[2] == 1
    short = fresh.shortlist(ranked)
    assert sum(1 for i, _, _ in short if i.source == "hf") == fresh.PER_SOURCE
    worse = fresh.rank(items, TODAY, 14, {"openai": 0.2})
    assert worse[0][0].source != "openai"  # learned quality counts


def test_choose_needs_a_strong_or_second_source(tmp_path: Path) -> None:
    role = curriculum.load_roles(HubPaths(tmp_path))["ai-engineer"]
    ranked = [
        (_item("medium-llm", "community", "Agent memory tricks"), 1.0, 0),
        (_item("hacker-news", "aggregator", "Agent memory design"), 0.9, 0),
        (_item("openai", "official", "Agent memory at OpenAI"), 0.8, 0),
    ]
    replies = iter([
        json.dumps({"concept": "Agent memory", "items": [1]}),  # community only
        json.dumps({"concept": "Agent memory", "items": [3, 1]}),
    ])  # fmt: skip
    prompts: list[str] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        prompts.append(user)
        return next(replies)

    concept, used = fresh.choose(chat, "w", role, ranked, [], TODAY, 14)
    assert concept == "Agent memory" and [i.source for i in used] == [
        "openai",
        "medium-llm",
    ]
    assert "Today is 2026-11-21" in prompts[0] and "ENGINEERING" in prompts[0]
    assert "backed only by community" in prompts[1]
    two = [json.dumps({"concept": "X", "items": [1, 2]})]
    assert fresh.choose(lambda *a: two[0], "w", role, ranked, [], TODAY, 14)[0] == "X"
    never = json.dumps({"concept": "Y", "items": [1]})
    assert fresh.choose(lambda *a: never, "w", role, ranked, [], TODAY, 14) == ("", [])
    assert fresh.choose(lambda *a: "bad", "w", role, ranked, [], TODAY, 14) == ("", [])
    assert fresh.choose(chat, "w", role, [], [], TODAY, 14) == ("", [])


def test_ground_attaches_the_article_text() -> None:
    it = _item("openai", "official", "T", content="y" * 1600)
    src = fresh.ground([it], lambda u: b"")
    assert src[0]["source"] == "openai" and src[0]["tier"] == "official"
    assert src[0]["abstract"] == "y" * 1600 and src[0]["date"] == "2026-11-20"
    block = fresh.sources_block(src)
    assert "[S1] T (openai, 2026-11-20, https://openai/T)" in block
