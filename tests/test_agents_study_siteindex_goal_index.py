# SPDX-License-Identifier: Apache-2.0
"""goal_only: pages that fit no goal of the latest version are never indexed
(``siteindex_goal_index``, 2026-12-16)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_agents_study_siteindex_goal import (
    DAY,
    LESSONS,
    B,
    FakeWeb,
    H,
    _crawl,
    _goal,
    _paths,
    site_pages,
)
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_goal_index as gidx
from workgraph.agents.study import siteindex_query as query
from workgraph.agents.study import siteindex_refresh as refresh
from workgraph.agents.study import siteindex_store as store

NEWS = f"{B}/news/sd-0"  # "Weather update 0": read, fits no goal
LESSON = f"{B}/courses/sd/{LESSONS[0][0]}"


def _goal_only(paths: HubPaths, on: bool = True) -> None:
    cfg = cfgmod.load(paths)
    cfg.goal_only = on
    cfgmod.save(paths, cfg)


def _where(paths: HubPaths, url: str) -> dict[str, Any]:
    with store.connect(paths, H, create=False) as con:
        p = store.page(con, url)
        return {
            "status": p["status"] if p is not None else None,
            "dormant": p["dormant"] if p is not None else None,
            "text": bool(p is not None and p["text"]),
            "fts": con.execute("SELECT 1 FROM fts WHERE url=?", (url,)).fetchone()
            is not None,
            "nodes": con.execute(
                "SELECT COUNT(*) FROM nodes WHERE url=?", (url,)
            ).fetchone()[0],
            "queued": con.execute(
                "SELECT via FROM queue WHERE url=?", (url,)
            ).fetchone(),
        }


def test_goal_only_keeps_off_goal_pages_out_of_the_index(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _goal_only(paths)
    got = _crawl(paths, FakeWeb(site_pages()), [_goal()])
    off = _where(paths, NEWS)
    # read once and kept as a row (not read again for nothing), not indexed
    assert off["status"] == "ok" and off["dormant"] == 1 and off["text"]
    assert not off["fts"] and off["nodes"] == 0
    lesson = _where(paths, LESSON)
    assert lesson["fts"] and lesson["nodes"] > 0 and lesson["dormant"] == 0
    assert got["off_goal"] >= 1
    assert query.explore(paths, "weather forecast", H, 10) == []
    with store.connect(paths, H, create=False) as con:
        hits = con.execute("SELECT url FROM fts WHERE fts MATCH 'weather'").fetchall()
        assert hits == []


def test_goal_only_off_indexes_every_page_as_before(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _crawl(paths, FakeWeb(site_pages()), [_goal()])
    off = _where(paths, NEWS)
    assert off["status"] == "ok" and off["dormant"] == 1
    assert off["fts"]  # unchanged: indexed, readers filter it


def test_a_new_goal_hides_old_pages_and_brings_back_fitting_ones(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _goal_only(paths)
    web = FakeWeb(site_pages())
    _crawl(paths, web, [_goal()])
    cooking = gm.from_text("cook", "weather, rain forecast")
    _crawl(paths, web, [cooking])
    assert not _where(paths, LESSON)["fts"]  # fits no goal of the new version
    back = _where(paths, NEWS)
    assert back["fts"] and back["dormant"] == 0  # fits the new goal: back in
    _crawl(paths, web, [_goal()], max_pages=0)  # goal back: scored offline
    lesson = _where(paths, LESSON)
    assert lesson["fts"] and lesson["dormant"] == 0
    assert lesson["queued"] is not None and lesson["queued"][0] == refresh.VIA


def test_sync_hides_dormant_and_restores_fitting_pages(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        for url, dormant in ((f"{B}/a", 1), (f"{B}/b", 0)):
            store.save_page(
                con,
                {
                    "url": url,
                    "title": url[-1],
                    "headings": ["h"],
                    "text": "some text",
                    "status": "ok",
                },
            )
            # a fitting page has a content score at the goal bar or above
            store.update_page(
                con, url, goal_ver="v1", dormant=dormant, content=0.9 - 0.9 * dormant
            )
        con.execute(
            "INSERT INTO cites(src, url, host, anchor) VALUES (?, ?, ?, '')",
            (f"{B}/a", "https://other.example/", "other.example"),
        )
        con.execute(f"DELETE FROM fts WHERE url='{B}/b'")  # hidden earlier
        assert gidx.sync(con) == {"hidden": 1, "back": 1}
        assert con.execute("SELECT COUNT(*) FROM cites").fetchone()[0] == 0
        assert {r[0] for r in con.execute("SELECT url FROM fts")} == {f"{B}/b"}
        assert (
            con.execute("SELECT via FROM queue WHERE url=?", (f"{B}/b",)).fetchone()[0]
            == refresh.VIA
        )
        assert gidx.sync(con) == {"hidden": 0, "back": 0}  # settled
        assert gidx.count(con) == 1
        assert gidx.settle(con, f"{B}/b") is False


def test_sync_leaves_classic_pages_alone(tmp_path: Path) -> None:
    """Pages never scored for a goal (classic crawl) are not touched."""
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        store.save_page(
            con, {"url": f"{B}/c", "title": "c", "text": "t", "status": "ok"}
        )
        con.execute("UPDATE pages SET dormant=1 WHERE url=?", (f"{B}/c",))
        assert gidx.sync(con) == {"hidden": 0, "back": 0}


def test_goal_only_reads_no_site_whole(tmp_path: Path) -> None:
    """A seed-pack site was read whole (``take_all``): off-goal recipes too."""
    paths = _paths(tmp_path)
    site = next(s for s in crawl.candidates(paths, alive=False) if s["host"] == H)
    site = site | {"source": "pack:x"}

    def run(p: HubPaths) -> list[str]:
        web = FakeWeb(site_pages())
        crawl.crawl(p, site, max_pages=300, minutes=5, get=web, pause=0,
                    today=DAY, goals=[_goal()])  # fmt: skip
        return [u for u in web.calls if "/recipes/pasta" in u]

    assert run(paths)  # goal_only off: unchanged, the pack site is read whole
    other = _paths(tmp_path / "on")
    _goal_only(other)
    assert run(other) == []


def test_status_counts_only_goal_pages_as_indexed(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _goal_only(paths)
    _crawl(paths, FakeWeb(site_pages()), [_goal()])
    r = next(r for r in query.status(paths) if r["host"] == H)
    assert r["offgoal"] >= 1
    assert r["indexed"] == r["ok"] - r["offgoal"]
    _goal_only(paths, False)
    r = next(r for r in query.status(paths) if r["host"] == H)
    assert r["offgoal"] == 0 and r["indexed"] == r["ok"]  # as before
