# SPDX-License-Identifier: Apache-2.0
"""A page the goal audit fixes (title or text) is scored again at once: a
blog list titled with a topic, then fixed to "Stories", stayed a goal page
under the current goal version, where nothing looked again (2026-12-28)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import (
    frontier,
    goal_index,
    invariants,
    pageaudit,
    pagefix,
    score,
    store,
)
from workgraph.agents.study.siteindex import goal as gm

HOST = "a.example.org"
DAY = dt.date(2026, 12, 28)
NAME = "Kafka Message Queues"  # the site's name: a topic, on every page
OFF = "a picnic in the park with sandwiches and lemonade. " * 40
ON = "kafka event streaming, message queues and consumer groups. " * 40


def _url(slug: str) -> str:
    return f"https://{HOST}/guides/{slug}"


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    p = HubPaths(tmp_path)
    gm.save(p, gm.from_text("backend", "kafka, message queues"))

    def context(paths: Any, cfg: Any) -> tuple[list[gm.Goal], str, None]:
        goals = gm.active(p)
        return goals, gm.version(goals), None

    monkeypatch.setattr(pageaudit, "_context", context)
    monkeypatch.setattr(goal_index, "enabled", lambda *a: True)
    with store.connect(p, HOST) as con:
        for slug in ("picnic-in-the-park", "lemonade-for-everyone", "sandwich-ideas"):
            head = slug.replace("-", " ").title()
            _page(con, slug, NAME, f"# {head}\n{OFF}", headings=[head])
        _page(con, "kafka-topics", "Kafka topics", ON)
        frontier._rescore(con, gm.active(p), None)
        goal_index.sync(con)
    return p


def _page(con: Any, slug: str, title: str, text: str, **kw: Any) -> None:
    row = {"url": _url(slug), "title": title, "text": text, "status": "ok"}
    store.save_page(con, row | {"kind": "blog", "fetched": "2026-12-20"} | kw)


def _rows(paths: HubPaths) -> dict[str, tuple[Any, ...]]:
    with store.connect(paths, HOST) as con:
        found = {r[0] for r in con.execute("SELECT url FROM fts")}
        return {
            r[0].rsplit("/", 1)[1]: (*r[1:], r[0] in found)
            for r in con.execute("SELECT url, title, content, goal_ver FROM pages")
        }


def _fresh(paths: HubPaths) -> dict[str, float]:
    """What the current goal gives each page now."""
    goals = gm.active(paths)
    with store.connect(paths, HOST) as con:
        return {
            u.rsplit("/", 1)[1]: score.best(
                frontier._scores(con, goals, frontier._row(con, u), None)
            ).content
            for (u,) in con.execute("SELECT url FROM pages").fetchall()
        }


def _audit(paths: HubPaths) -> dict[str, Any]:
    return pageaudit.run(paths, None, DAY, lambda m: None)


def test_a_page_off_the_goal_after_its_title_is_fixed_leaves_the_index(
    paths: HubPaths,
) -> None:
    before = _rows(paths)
    assert before["sandwich-ideas"][1] >= score.RELEVANT
    assert before["sandwich-ideas"][3]
    assert _audit(paths)["fixed"] == {"sitetitle": 3}
    after = _rows(paths)
    title, content, ver, found = after["sandwich-ideas"]
    assert (title, found) == ("Sandwich Ideas", False)
    assert content < score.RELEVANT
    assert ver == gm.version(gm.active(paths))
    assert {k: r[1] for k, r in after.items()} == pytest.approx(_fresh(paths))
    assert after["kafka-topics"] == before["kafka-topics"]  # not fixed: untouched
    with store.connect(paths, HOST) as con:
        assert invariants.i3(con, ver, True)[0] == 0


def test_a_fixed_page_still_on_the_goal_stays_in_search_once(paths: HubPaths) -> None:
    with store.connect(paths, HOST) as con:
        con.execute(
            "UPDATE pages SET text=? WHERE url=?",
            ("Queues &amp;amp; topics &amp;amp; groups. " + ON, _url("kafka-topics")),
        )
    assert _audit(paths)["fixed"]["entities"] == 1
    assert _rows(paths)["kafka-topics"][3]
    with store.connect(paths, HOST) as con:
        n = con.execute(
            "SELECT count(*) FROM fts WHERE url=?", (_url("kafka-topics"),)
        ).fetchone()[0]
    assert n == 1


def test_your_mark_keeps_a_fixed_page_in(paths: HubPaths) -> None:
    gm.mark(paths, _url("sandwich-ideas"), "useful")
    _audit(paths)
    title, content, _, found = _rows(paths)["sandwich-ideas"]
    assert (title, content, found) == ("Sandwich Ideas", 1.0, True)


def test_only_pages_whose_title_or_text_changed_are_scored_again(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    with store.connect(paths, HOST) as con:
        con.execute("DELETE FROM fts WHERE url=?", (_url("kafka-topics"),))
        got = pageaudit.audit(con, DAY)
        con.rollback()
    assert got["fixed"] == {"sitetitle": 3, "search": 1}
    assert sorted(got["changed"]) == [
        _url(s)
        for s in ("lemonade-for-everyone", "picnic-in-the-park", "sandwich-ideas")
    ]


@pytest.mark.parametrize("had", ["", "older"])
def test_a_site_not_scored_for_this_goal_is_left_to_its_crawl_and_the_repair(
    paths: HubPaths, had: str
) -> None:
    before = _rows(paths)
    goals = gm.active(paths)
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "goal_ver", had)
        urls = [_url("sandwich-ideas")]
        ver = gm.version(goals)
        assert pagefix.score_again(con, goals, ver, None, urls, True) == 0
        assert pagefix.score_again(con, [], "", None, urls, True) == 0
    assert _rows(paths) == before
