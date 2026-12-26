# SPDX-License-Identifier: Apache-2.0
"""Product/AI company websites give only their engineering posts; malware
and phishing hosts and left-out sites leave the index (ADR-0077 §39)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_alive as alive
from workgraph.agents.study import siteindex_blocklist as blocklist
from workgraph.agents.study import siteindex_company_posts as cp
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_discard as discard
from workgraph.agents.study import siteindex_store as store


def _site(host: str, seeds: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    return {
        "host": host, "url": f"https://{host}/", "bookmarks": 1, "home": False,
        "priority": 0, "seeds": seeds or [], "whole": True, "budget": 100,
        "score": 1,
    } | kw  # fmt: skip


def test_company_site_detection() -> None:
    for h in ("arize.com", "baseten.co", "ai.meta.com", "x.ai", "aws.amazon.com",
              "huggingface.co", "platform.openai.com", "mistral.ai"):  # fmt: skip
        assert cp.is_company_site(h), h
    for h in ("github.com", "engineering.fb.com", "blog.cloudflare.com",
              "developers.googleblog.com", "dropbox.tech", "geeksforgeeks.org",
              "baeldung.com", "netflixtechblog.com"):  # fmt: skip
        assert not cp.is_company_site(h), h


def test_restrict_keeps_only_posts_and_reads_goal_posts_only() -> None:
    sites = [
        _site("www.anyscale.com", [
            "https://www.anyscale.com/blog/fine-tuning-is-for-form",
            "https://www.anyscale.com/endpoints",
        ]),
        _site("arize.com"),
        _site("geeksforgeeks.org"),
        _site("aws.amazon.com", [
            "https://aws.amazon.com/getting-started/",
            "https://aws.amazon.com/builders-library/",
            "https://aws.amazon.com/blogs/architecture/x",
        ], whole=False),
    ]  # fmt: skip
    out, changed = cp.restrict(sites)
    by = {s["host"]: s for s in out}
    assert by["www.anyscale.com"]["seeds"] == [
        "https://www.anyscale.com/blog/fine-tuning-is-for-form"
    ]
    assert by["arize.com"]["seeds"] == ["https://arize.com/blog"]
    assert not by["arize.com"]["whole"] and by["arize.com"]["goal_only"]
    assert by["aws.amazon.com"]["seeds"] == [
        "https://aws.amazon.com/builders-library/",
        "https://aws.amazon.com/blogs/architecture/x",
    ]
    assert by["geeksforgeeks.org"] == sites[2]  # not a company: unchanged
    assert set(changed) == {"www.anyscale.com", "arize.com", "aws.amazon.com"}


def test_your_company_blogs_choice_keeps_the_site() -> None:
    out, changed = cp.restrict([_site("arize.com")], {"arize.com": ""})
    assert out[0]["whole"] and not changed


def test_prune_takes_marketing_pages_out_of_search(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    site = cp.restrict([_site("arize.com")])[0][0]
    with store.connect(paths, "arize.com") as con:
        for u in ("https://arize.com/pricing", "https://arize.com/blog/llm-evals"):
            store.save_page(con, {"url": u, "status": "ok", "text": "text", "title": u})
        store.enqueue(con, "https://arize.com/customers", 1, 1.0, "link")
        n = cp.prune(con, lambda u: crawl._in_scope(u, site), "2026-12-12")
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
        fts = [r[0] for r in con.execute("SELECT url FROM fts")]
        queue = con.execute("SELECT COUNT(*) FROM queue").fetchone()[0]
    assert n == 1
    assert st["https://arize.com/pricing"] == "offscope"
    assert st["https://arize.com/blog/llm-evals"] == "ok"
    assert fts == ["https://arize.com/blog/llm-evals"] and queue == 0


def test_blocklist_parse_listed_and_shared_parents() -> None:
    bad = blocklist.parse("# list\n0.0.0.0 evil.com\n0.0.0.0 x.github.io\nphish.net\n")
    assert bad == {"evil.com", "x.github.io", "phish.net"}
    assert blocklist.listed("www.evil.com", bad) == "evil.com"
    assert blocklist.listed("a.b.evil.com", bad) == "evil.com"
    assert blocklist.listed("x.github.io", bad) == "x.github.io"
    assert blocklist.listed("y.github.io", bad) == ""
    assert blocklist.listed("good.dev", bad) == ""


def test_blocklist_refresh_daily_and_keeps_copy_when_offline(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    calls: list[str] = []

    def web(url: str) -> bytes:
        calls.append(url)
        return b"0.0.0.0 evil.com\n"

    day = dt.date.today()
    assert blocklist.refresh(paths, web, day) == {"evil.com"}
    assert blocklist.refresh(paths, web, day) == {"evil.com"}  # fresh copy
    assert len(calls) == len(blocklist.SOURCES)

    def down(url: str) -> bytes:
        raise OSError("offline")

    later = day + dt.timedelta(days=2)
    assert blocklist.refresh(paths, down, later) == {"evil.com"}


def test_sweep_drops_left_out_and_blocklisted_indexes(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    (tmp_path / ".Trash").mkdir()
    for h in ("lecloud.net", "good.dev", "evil.com"):
        with store.connect(paths, h) as con:
            store.save_page(con, {"url": f"https://{h}/", "status": "ok", "text": "t"})
    alive.save(paths, {"lecloud.net": {"state": "insecure"},
                       "good.dev": {"state": "ok"}})  # fmt: skip
    blocklist.path_of(paths).write_text("0.0.0.0 evil.com\n", encoding="utf-8")
    assert discard.leftovers(paths) == ["evil.com", "lecloud.net"]
    discard.sweep(paths)
    assert store.hosts(paths) == ["good.dev"]


def test_company_subdomain_or_known_blog_brand_without_posts_is_dropped(
    tmp_path: Path,
) -> None:
    sites = [
        _site("support.microsoft.com"),  # brand has devblogs: nothing to read here
        _site("console.aws.amazon.com"),
        _site("gist.github.com", ["https://gist.github.com/a/1"]),  # others' code
        _site("learn.microsoft.com", ["https://learn.microsoft.com/en-us/learn/x"]),
    ]
    out, changed = cp.restrict(sites)
    assert [s["host"] for s in out] == ["gist.github.com"]
    assert set(changed) == {
        "support.microsoft.com", "console.aws.amazon.com", "learn.microsoft.com"
    }  # fmt: skip
    paths = HubPaths(home=tmp_path)
    (tmp_path / ".Trash").mkdir()
    for h in ("support.microsoft.com", "gist.github.com", "baeldung.com"):
        with store.connect(paths, h) as con:
            store.save_page(con, {"url": f"https://{h}/", "status": "ok", "text": "t"})
    gone = discard.company_leftovers(paths, out, grace_hours=0)
    assert list(gone) == ["support.microsoft.com"]
    assert store.hosts(paths) == ["baeldung.com", "gist.github.com"]
