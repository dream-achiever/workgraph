# SPDX-License-Identifier: Apache-2.0
"""Bookmarks -> whole sites, problems, company bank, path, cards, daily (§38)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.study import (
    bookmarks,
    bookmarks_assets,
    bookmarks_daily,
    bookmarks_read,
    bookmarks_sites,
    session,
    sites,
    sites_auto,
)
from workgraph.agents.study import bookmarks_readers as rd
from workgraph.agents.study import config as cfgmod

DAY = dt.date(2026, 11, 27)
TEXT = "Consistent hashing places keys on a ring so few move when nodes change. " * 20


def _index(
    paths: HubPaths, rows: dict[str, dict[str, Any]], scanned: dt.date = DAY
) -> None:
    items = {}
    for n, (url, extra) in enumerate(rows.items()):
        title = extra.get("title", "")
        folders = extra.get("folders", [])
        items[url] = {
            "title": title, "folders": folders, "added": "2026-01-01", "position": n,
            "host": bookmarks.host_of(url), **bookmarks.classify(url, title, folders),
        }  # fmt: skip
    bookmarks.save(paths, {"scanned": scanned.isoformat(), "items": items})


def _read_ok(paths: HubPaths, url: str, meta: dict[str, Any] | None = None) -> None:
    row = bookmarks.load(paths)["items"][url]
    page = rd.Page(row.get("title") or "Page", TEXT, "page", meta or {})
    bookmarks_read.save_page(paths, url, row, page, DAY)
    data = bookmarks_read.load(paths)
    data["pages"][url] = {"status": "ok", "at": DAY.isoformat()}
    bookmarks_read._save(paths, data)


# --------------------------------------------------------------- whole sites
def test_plan_sections_whole_sites_and_junk(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    w = "https://workat.tech"
    rows = {f"{w}/core-cs/tutorial/t{n}-x": {} for n in range(3)}
    rows |= {f"{w}/machine-coding/tutorial/m{n}-x": {} for n in range(2)}
    rows |= {f"{w}/profile/p{n}/a-b": {} for n in range(3)}  # an account section
    rows |= {f"https://blog.dev/post-{n}-a": {} for n in range(5)}  # root slugs
    rows |= {f"https://leetcode.com/problems/p{n}/": {} for n in range(9)}  # a reader
    rows |= {"https://tiny.dev/a-b": {}}
    _index(paths, rows)
    plan = {p["host"]: p for p in bookmarks_sites.plan(paths)}
    assert set(plan) == {"workat.tech", "blog.dev"}
    assert plan["workat.tech"]["paths"] == ["/core-cs/", "/machine-coding/"]
    assert plan["blog.dev"]["paths"] == []  # read whole
    assert plan["workat.tech"]["budget"] == bookmarks_sites.budget_for(8)
    assert len(plan["workat.tech"]["seeds"]) == 8


def test_apply_adds_widens_never_narrows_and_shrinks_unused(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "https://workat.tech/", ["/core-cs/"], "expert")
    rows = {f"https://workat.tech/machine-coding/tutorial/m{n}-x": {} for n in range(5)}
    rows |= {f"https://blog.dev/post-{n}-a": {} for n in range(5)}
    _index(paths, rows)
    done = bookmarks_sites.apply(paths, DAY)
    assert done["added"] == ["blog.dev"] and done["widened"] == ["workat.tech"]
    by = {sites.host_of(s["url"]): s for s in sites.load(paths)}
    assert by["workat.tech"]["paths"] == ["/core-cs/", "/machine-coding/"]
    assert by["blog.dev"]["source"] == bookmarks_sites.SOURCE
    assert by["blog.dev"]["budget"] == bookmarks_sites.budget_for(5)
    assert len(by["blog.dev"]["seeds"]) == 5  # kept by sites.load
    later = DAY + dt.timedelta(days=bookmarks_sites.SHRINK_DAYS)
    done = bookmarks_sites.apply(paths, later)
    assert set(done["shrunk"]) == {"blog.dev", "workat.tech"}
    by = {sites.host_of(s["url"]): s for s in sites.load(paths)}
    assert by["blog.dev"]["budget"] == bookmarks_sites.budget_for(5) // 2
    sites_auto.record_use(paths, {"blog.dev"}, later)
    done = bookmarks_sites.apply(paths, later + dt.timedelta(days=61))
    assert "blog.dev" not in done["shrunk"]


def test_a_site_you_removed_is_not_added_back_from_bookmarks(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths, {f"https://blog.dev/post-{n}-a": {} for n in range(5)})
    assert bookmarks_sites.apply(paths, DAY)["added"] == ["blog.dev"]
    assert sites.remove(paths, "blog.dev") and sites.removed(paths) == {"blog.dev"}
    assert bookmarks_sites.apply(paths, DAY)["added"] == []  # stays removed
    assert sites.load(paths) == []
    sites.add(paths, "https://blog.dev/", [], "expert")  # you add it again
    assert sites.removed(paths) == set()
    assert {sites.host_of(s["url"]) for s in sites.load(paths)} == {"blog.dev"}


def test_seeds_are_listed_and_budgets_used(tmp_path: Path) -> None:
    site = {"url": "https://blog.dev/", "paths": ["/guides/"], "tier": "expert",
            "kind": "sitemap", "seeds": ["https://blog.dev/guides/a-b",
                                         "https://other.dev/x"]}  # fmt: skip

    def get(url: str) -> bytes:
        raise OSError("offline")

    _, urls, _ = sites.listing(site, get)
    assert "https://blog.dev/guides/a-b" in urls and "https://other.dev/x" not in urls
    paths = HubPaths(tmp_path)
    sites.save(paths, [{**site, "budget": 3}])
    seen: list[int] = []

    def fake_sync(p: Any, s: Any, g: Any, log: Any, max_pages: int) -> dict[str, int]:
        seen.append(max_pages)
        return {"listed": 7}

    orig = sites.sync_site
    sites.sync_site = fake_sync  # type: ignore[assignment]
    try:
        sites.sync(
            paths, get, resolves=lambda h: True, hosts={"blog.dev"}, budgets=True
        )
        sites.sync(paths, get, resolves=lambda h: True, hosts={"none.dev"})
    finally:
        sites.sync_site = orig  # type: ignore[assignment]
    assert seen == [3]


# -------------------------------------------------------------------- assets
def test_problems_similar_and_company_bank(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    lc = "https://leetcode.com/problems/two-sum/"
    gfg = "https://practice.geeksforgeeks.org/problems/longest/1"
    exp = "https://www.geeksforgeeks.org/juspay-interview-experience-for-sde-2022/"
    _index(paths, {lc: {"folders": ["Must Do"]}, gfg: {}, exp: {}})
    _read_ok(paths, lc, {"judge": "leetcode", "difficulty": "Easy", "tags": ["Array"],
                         "similar": [{"slug": "3sum", "title": "3Sum",
                                      "difficulty": "Medium"}]})  # fmt: skip
    _read_ok(
        paths, gfg, {"judge": "gfg", "difficulty": "Hard", "companies": ["juspay"]}
    )
    probs = bookmarks_assets.problems(paths)
    assert [p["url"] for p in probs][:1] == [lc]  # your "Must Do" first
    assert probs[0]["tier"] == "foundation"
    sim = next(p for p in probs if p["url"].endswith("/3sum/"))
    assert sim["related_to"] == lc and sim["tier"] == "intermediate"
    bank = bookmarks_assets.companies(paths)
    assert [r["type"] for r in bank["juspay"]] == ["interview-experience", "problem"]
    assert bookmarks_assets.company_bank(paths, "Jus") == bank["juspay"]


def test_reading_path_today_cards_and_session(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    basics = "https://x.dev/tutorial/sql-basics"
    adv = "https://x.dev/blog/advanced-kafka-internals"
    mine = "https://x.dev/blog/rate-limiter-design"
    lc = "https://leetcode.com/problems/two-sum/"
    _index(paths, {adv: {}, basics: {"title": "SQL basics"},
                   mine: {"folders": ["Interview prep"]}, lc: {}})  # fmt: skip
    for u in (basics, adv, mine):
        _read_ok(paths, u)
    path = [r["url"] for r in bookmarks_assets.reading_path(paths)]
    assert path == [mine, basics, adv]  # priority, then foundation -> expert
    plan = bookmarks_assets.today(paths, DAY)
    assert [r["url"] for r in plan["pages"]] == [mine, basics]
    assert [r["url"] for r in plan["problems"]] == [lc]
    assert bookmarks_assets.today(paths, DAY) == plan  # fixed for the day
    empty = HubPaths(tmp_path / "late")
    _index(empty, {basics: {"title": "SQL basics"}})
    assert bookmarks_assets.today(empty, DAY)["pages"] == []
    _read_ok(empty, basics)  # read later the same day: the pick is topped up
    assert [r["url"] for r in bookmarks_assets.today(empty, DAY)["pages"]] == [basics]
    nxt = bookmarks_assets.today(paths, DAY + dt.timedelta(days=1))
    assert [r["url"] for r in nxt["pages"]] == [adv]
    line = bookmarks_assets.today_line(plan)
    assert line == "From your bookmarks today: 2 page(s), 1 problem(s)"
    steps = session.plan([], {}, False, False, line)
    assert steps[-1]["step"] == "bookmarks" and steps[-1]["what"] == line
    assert session.plan([], {}, False, False) == []

    class Chat:
        def __call__(self, *a: Any, **k: Any) -> Any:
            return json.dumps({"cards": [{
                "q": "How does consistent hashing place keys?",
                "tldr": "On a ring.",
                "answer": "Consistent hashing places keys on a ring so few move "
                          "when nodes change.",
            }]})  # fmt: skip

    import workgraph.agents.study.llm as llm

    orig = llm._json_call
    llm._json_call = lambda chat, model, s, u, n, schema: json.loads(chat())  # type: ignore[assignment]
    try:
        n = bookmarks_assets.cards(paths, Chat(), "m", day=DAY, limit=5)
    finally:
        llm._json_call = orig  # type: ignore[assignment]
    assert n == 3
    deck = json.loads(bookmarks_assets.deck_path(paths).read_text())
    assert deck["questions"][0]["source"] == mine
    assert {q["level"] for q in deck["questions"]} == {
        "basic",
        "intermediate",
        "senior",
    }
    assert bookmarks_assets.card_todo(paths) == []


def test_recent_job_ads_go_to_history_jobs(tmp_path: Path) -> None:
    from workgraph.agents.study import history

    paths = HubPaths(tmp_path)
    cfg = history.config(paths)
    cfg["enabled"] = True
    history.save_config(paths, cfg)
    new = "https://jobs.lever.co/acme/1234-abcd"
    old = "https://jobs.lever.co/acme/9999-old"
    _index(paths, {new: {"title": "Backend Engineer"}, old: {}})
    items = bookmarks.load(paths)
    items["items"][new]["added"] = (DAY - dt.timedelta(days=3)).isoformat()
    bookmarks.save(paths, items)
    assert bookmarks_assets.route_jobs(paths, DAY) == 1
    assert len(history.of_kind(history.load(paths), "job")) == 1


# --------------------------------------------------------------------- daily
def test_daily_reads_a_slice_and_coverage_reports(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    urls = [f"https://blog.dev/post-{n}-about-raft" for n in range(15)]
    _index(paths, {u: {} for u in urls}, DAY - dt.timedelta(days=1))
    pages = {u: f"<main>{TEXT}</main>".encode() for u in urls}

    def get(url: str, private: Any = None) -> bytes:
        if url in pages:
            return pages[url]
        raise OSError("no")

    orig = sites._resolves
    sites._resolves = lambda h: True  # type: ignore[assignment]
    try:
        out = bookmarks_daily.daily(paths, True, today=DAY, get=get)
        assert out["read"]["ok"] == bookmarks_daily.READ_PER_TICK
        assert "scan" in out and "sections" in out
        assert out["scan"]["files"] == 0  # no browser here: nothing marked removed
        assert len(bookmarks.items(paths)) == 15
        out = bookmarks_daily.daily(paths, True, today=DAY, get=get)
        assert "scan" not in out and out["read"]["ok"] == 5
        assert bookmarks_daily.read_today(paths, DAY) == 15
        off = bookmarks_daily.daily(paths, False, today=DAY + dt.timedelta(days=1))
        assert "read" not in off and "sites" not in off
    finally:
        sites._resolves = orig  # type: ignore[assignment]
    row = bookmarks_daily.coverage(paths)[0]
    assert row["host"] == "blog.dev" and row["bookmarked"] == 15 and row["read"] == 15
    assert row["saved_bookmarked"] == 15 and row["whole_site"]


def test_config_flag_round_trips(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.bookmarks
    cfg.bookmarks = False
    cfgmod.save(paths, cfg)
    assert not cfgmod.load(paths).bookmarks
