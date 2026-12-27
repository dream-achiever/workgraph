# SPDX-License-Identifier: Apache-2.0
"""Measuring the index never changes the goal (ADR-0115, 2026-12-27): an audit
mark teaches nothing, a mark on one page scores only that page again, words of
any page are never learned, and a real goal change rescores every site, the
most read ones first."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import deadline
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.siteindex import (
    audit,
    audit_days,
    frontier,
    heal,
    invariants,
    marks,
    pageaudit,
    repair,
    score,
    store,
    terms,
)
from workgraph.agents.study.siteindex import goal as gm

HOST = "a.example.org"
TEXT = "kafka event streaming, message queues and consumer groups. " * 40
OFF = "a picnic in the park with sandwiches and lemonade. " * 40


def _url(name: str, host: str = HOST) -> str:
    return f"https://{host}/{name}"


def _page(con: sqlite3.Connection, url: str, title: str, text: str) -> None:
    store.save_page(
        con, {"url": url, "title": title, "text": text, "status": "ok", "kind": "blog"}
    )


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    p = HubPaths(tmp_path)
    gm.save(p, gm.from_text("backend", "kafka, message queues"))

    def context(paths: Any, cfg: Any) -> tuple[list[gm.Goal], str, None]:
        goals = gm.active(p)
        return goals, gm.version(goals), None

    monkeypatch.setattr(pageaudit, "_context", context)
    monkeypatch.setattr(
        invariants, "goal_version", lambda p, c: gm.version(gm.active(p))
    )
    return p


def _index(paths: HubPaths, host: str = HOST, pages: int = 3) -> None:
    with store.connect(paths, host) as con:
        for i in range(pages):
            _page(con, _url(f"kafka-{i}", host), f"Kafka part {i}", TEXT)
        _page(con, _url("picnic", host), "Picnic", OFF)
        goals = gm.active(paths)
        frontier._rescore(con, goals, None)


def _scores(paths: HubPaths, host: str = HOST) -> dict[str, tuple[Any, ...]]:
    with store.connect(paths, host) as con:
        return {
            r[0]: tuple(r[1:])
            for r in con.execute("SELECT url, content, hub, goal_ver FROM pages")
        }


# ------------------------------------------------------------ what marks teach
@pytest.mark.parametrize("verdict", [True, False])
def test_an_audit_mark_leaves_topics_and_version_unchanged(
    paths: HubPaths, verdict: bool
) -> None:
    before = gm.active(paths)
    page = {"url": _url("x"), "title": "Kafka Consensus Algorithms | X"}
    audit.record(paths, page, verdict)
    after = gm.active(paths)
    assert [g.topics for g in after] == [g.topics for g in before]
    assert gm.version(after) == gm.version(before)
    # it still pins its own page
    assert (after[0].useful if verdict else after[0].not_useful) == [_url("x")]


def test_a_hand_mark_that_teaches_a_topic_is_a_goal_change(paths: HubPaths) -> None:
    ver = gm.version(gm.active(paths))
    gm.mark(paths, _url("b"), "useful", "backend", "Consistent Hashing")
    goals = gm.active(paths)
    assert "consistent hash" in {t["label"] for t in goals[0].topics}
    assert gm.version(goals) != ver


def test_a_changed_topic_exclusion_or_rule_changes_the_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ver(**kw: Any) -> str:
        return gm.version([gm.from_text("g", "kafka", **kw)])

    base = ver()
    assert base == ver()
    assert len({base, ver(preset="backend"), ver(exclude=["php"])}) == 3
    monkeypatch.setattr(gm, "RULES", gm.RULES + 1)
    assert ver() != base


@pytest.mark.parametrize(
    "title",
    [
        "Solution",
        "File",
        "The Guide",
        "Problem",
        "File Solutions",
        "Database File",
        "Reports",
        "Context",
        "Set the Time",
    ],
)
def test_words_of_any_page_are_never_learned(title: str) -> None:
    g = gm.Goal(name="g", source="manual")
    g.learn(title)
    assert g.topics == []


@pytest.mark.parametrize(
    ("title", "topic"),
    [
        ("Consistent Hashing", "consistent hash"),
        ("Read Amplification", "read amplification"),
        ("Design Netflix | System Design Interview", "netflix"),
        ("Kafka", "kafka"),
        ("LeetCode 654 Solution", "leetcod"),  # a subject, not a junk word
    ],
)
def test_words_that_name_a_subject_are_still_learned(title: str, topic: str) -> None:
    g = gm.Goal(name="g", source="manual")
    g.learn(title)
    assert topic in {t["label"] for t in g.topics}


# ------------------------------------------------------- one page, not the index
@pytest.mark.parametrize("via", ["", audit.VIA])
def test_a_mark_scores_only_its_own_page_again(paths: HubPaths, via: str) -> None:
    _index(paths)
    before = _scores(paths)
    gm.mark(paths, _url("kafka-1"), "not-useful", "*", "Kafka part 1", via=via)
    assert marks.now(paths, cfgmod.load(paths), _url("kafka-1"))
    after = _scores(paths)
    assert after.pop(_url("kafka-1"))[0] == 0 < before.pop(_url("kafka-1"))[0]
    assert after == before
    with store.connect(paths, HOST) as con:
        goals = gm.active(paths)
        assert invariants.i3(con, gm.version(goals), False)[0] == 0
        assert marks.due(con, goals) == []


def test_a_cleared_mark_gives_the_page_its_own_score_back(paths: HubPaths) -> None:
    _index(paths)
    before = _scores(paths)
    cfg, url = cfgmod.load(paths), _url("picnic")
    gm.mark(paths, url, "useful", "*", "")
    assert marks.now(paths, cfg, url) and _scores(paths)[url][0] == 1.0
    gm.mark(paths, url, "clear")
    assert marks.now(paths, cfg, url) and _scores(paths) == before


def test_a_marked_page_joins_and_leaves_the_search_index(paths: HubPaths) -> None:
    from workgraph.agents.study.siteindex import goal_index as gidx

    _index(paths)
    with store.connect(paths, HOST) as con:
        gidx.sync(con)
        for verdict, found in (("useful", 1), ("not-useful", 0)):
            gm.mark(paths, _url("picnic"), verdict)
            marks.apply(con, gm.active(paths), None, True)
            n = con.execute(
                "SELECT count(*) FROM fts WHERE url=?", (_url("picnic"),)
            ).fetchone()[0]
            assert n == found, verdict


def test_a_marked_link_not_read_yet_moves_in_the_queue(paths: HubPaths) -> None:
    _index(paths)
    good, bad = _url("odd-title"), _url("kafka-later")
    with store.connect(paths, HOST) as con:
        goals = gm.active(paths)
        for u in (good, bad):
            frontier.inv.add(con, goals, u)
        store.enqueue(con, bad, 1, 0.7, "inventory")
    gm.mark(paths, good, "useful")
    gm.mark(paths, bad, "not-useful")
    with store.connect(paths, HOST) as con:
        assert marks.apply(con, gm.active(paths), None, False) == [bad, good]
        queued = dict(con.execute("SELECT url, prio FROM queue").fetchall())
    assert bad not in queued and queued[good] >= 1.0


def test_a_mark_made_while_the_index_is_busy_is_applied_by_the_repair(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(marks, "WAIT_S", 0.05)
    _index(paths)
    url = _url("kafka-1")
    gm.mark(paths, url, "not-useful")
    lock = sqlite3.connect(store.db_path(paths, HOST))
    lock.execute("BEGIN IMMEDIATE")
    try:
        assert not marks.now(paths, cfgmod.load(paths), url)
    finally:
        lock.rollback()
        lock.close()
    out = repair.run(paths, dt.datetime(2026, 12, 27, 12))
    assert out["fixed"]["page_mark"] == 1 and out["fixed"]["old_goal"] == 0
    assert out["samples"]["page_mark"] == [url] and _scores(paths)[url][0] == 0
    assert repair.run(paths, dt.datetime(2026, 12, 27, 13))["fixed"]["page_mark"] == 0


def test_a_mark_reaches_the_page_on_the_next_crawl_too(paths: HubPaths) -> None:
    _index(paths)
    gm.mark(paths, _url("kafka-1"), "not-useful")
    said: list[str] = []
    with store.connect(paths, HOST) as con:
        frontier.Frontier(gm.active(paths), lambda u: True).start(con, said.append)
    assert _scores(paths)[_url("kafka-1")][0] == 0
    assert not any("goal changed" in m for m in said)


def test_a_mark_of_another_site_or_without_an_index_changes_nothing(
    paths: HubPaths,
) -> None:
    _index(paths)
    before = _scores(paths)
    url = "https://elsewhere.example.net/x"
    gm.mark(paths, url, "useful")
    assert not marks.now(paths, cfgmod.load(paths), url)
    with store.connect(paths, HOST) as con:
        assert marks.apply(con, gm.active(paths), None, True) == []
    assert _scores(paths) == before


# ------------------------------------------------- a goal change: every page
def test_a_goal_change_rescores_the_most_read_sites_first(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = {"a.example.org": 1, "b.example.org": 3, "c.example.org": 2}
    for host, n in sizes.items():
        _index(paths, host, n)
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    ver, seen = gm.version(gm.active(paths)), []
    real = repair._site

    def site(p: HubPaths, host: str, *a: Any) -> Any:
        seen.append(host)
        return real(p, host, *a)

    monkeypatch.setattr(repair, "_site", site)
    out = repair.run(paths, dt.datetime(2026, 12, 27, 12))
    assert seen == ["b.example.org", "c.example.org", "a.example.org"]
    assert out["fixed"]["old_goal"] == 9 and out["left"] == 0
    for host in sizes:
        assert {r[2] for r in _scores(paths, host).values()} == {ver}


def test_a_rescore_cut_short_goes_on_with_the_sites_left(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    for host, n in (("a.example.org", 1), ("b.example.org", 3)):
        _index(paths, host, n)
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    real, clock = repair._site, [0.0]

    def site(p: HubPaths, host: str, *a: Any) -> Any:
        clock[0] += 100
        return real(p, host, *a)

    monkeypatch.setattr(repair, "_site", site)
    monkeypatch.setattr(repair.time, "monotonic", lambda: clock[0])
    assert repair.run(paths, seconds=50)["fixed"]["old_goal"] == 4
    assert repair.load(paths)["cursor"] == ""  # the round itself has not moved
    assert repair.run(paths, seconds=50)["fixed"]["old_goal"] == 2
    ver = gm.version(gm.active(paths))
    assert {
        r[2] for h in ("a", "b") for r in _scores(paths, f"{h}.example.org").values()
    } == {ver}


def _timed(monkeypatch: pytest.MonkeyPatch, each: float) -> tuple[list[str], Any]:
    """Every site takes ``each`` seconds; the sites in the order repaired."""
    real, clock, seen = repair._site, [0.0], []

    def site(p: HubPaths, host: str, *a: Any) -> Any:
        clock[0] += each
        seen.append(host[0])
        return real(p, host, *a)

    monkeypatch.setattr(repair, "_site", site)
    monkeypatch.setattr(repair.time, "monotonic", lambda: clock[0])
    return seen, clock


def _limit(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setenv(deadline.DEADLINE_ENV, deadline.stamp(seconds))


def test_the_hourly_heal_gives_old_scores_a_longer_share(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    for host, n in (("a", 1), ("b", 3), ("c", 2)):
        _index(paths, f"{host}.example.org", n)
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    seen, _ = _timed(monkeypatch, 150)  # each site alone is past SECONDS
    _limit(monkeypatch, 900)
    out = heal._repair(paths, dt.datetime(2026, 12, 27, 12), None)
    assert seen == ["b", "c", "a"] and out["fixed"]["old_goal"] == 9
    seen.clear()  # nothing old left: the usual share
    heal._repair(paths, dt.datetime(2026, 12, 27, 13), None)
    assert seen == ["a"]


def test_the_longer_share_ends_before_the_schedulers_stop(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    for host in "abcd":
        _index(paths, f"{host}.example.org", 1)
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    seen, _ = _timed(monkeypatch, 110)
    _limit(monkeypatch, 300)  # a schedule saved by an older release
    repair.run(paths, old_seconds=repair.OLD_SECONDS)
    assert seen == ["a", "b"]  # a third would end at 330 s


def test_a_site_too_big_for_the_time_left_lets_the_others_go_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    for host, n in (("a", 1), ("b", 3)):
        _index(paths, f"{host}.example.org", n)
    with store.connect(paths, "b.example.org") as con:
        con.executemany(
            "INSERT INTO inventory(url, anchor, est) VALUES (?, '', 0)",
            [(_url(f"x{i}", "b.example.org"),) for i in range(200)],
        )
    monkeypatch.setattr(audit_days, "LINK_S", 2.0)  # 200 links: 400 s
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    seen, _ = _timed(monkeypatch, 10)
    _limit(monkeypatch, 400)
    out = repair.run(paths, old_seconds=repair.OLD_SECONDS)
    assert seen == ["a"] and list(out["slow"]) == ["b.example.org"]
    assert "1 too big for the time left" in repair.lines(out)[0]
    seen.clear()  # an hour with the time takes it
    _limit(monkeypatch, 900)
    out = repair.run(paths, old_seconds=repair.OLD_SECONDS)
    assert seen[0] == "b" and out["slow"] == {}
    assert out["fixed"]["old_goal"] == 4


def test_a_repair_typed_by_hand_never_leaves_a_big_site(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _index(paths, HOST, 1)
    monkeypatch.setattr(audit_days, "PAGE_S", 1e6)
    monkeypatch.delenv(deadline.DEADLINE_ENV, raising=False)
    gm.save(paths, gm.from_text("backend", "kafka, message queues, raft"))
    out = repair.run(paths)
    assert out["fixed"]["old_goal"] == 2 and out["slow"] == {}


# ----------------------------------------------------------- faster, same score
def test_the_kept_word_sets_are_the_words_of_the_text() -> None:
    for text in ("", "Caching & load balancing", TEXT, "fan-out " * 200):
        assert terms.bag(text) == set(terms.words(text))
        assert terms.bag(text) == set(terms.words(text))  # and from the cache


def test_a_text_is_split_into_words_once_for_all_goals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    real = terms.words
    monkeypatch.setattr(terms, "words", lambda t: calls.append(len(t)) or real(t))
    goals = [gm.from_text(f"g{i}", f"kafka, topic{i}") for i in range(10)]
    calls.clear()
    body = "one unique body for this test, kafka and queues " * 50
    score.page(goals, {"url": _url("x"), "title": "Kafka", "text": body})
    assert sum(n > terms.SHORT for n in calls) <= 2  # the body; title and body


# ------------------------------------------------------------------ list pages
@pytest.mark.parametrize(
    ("path", "listing"),
    [
        ("category/java/java-list", True),
        ("Category/Trees/BST/", True),
        ("questions/tagged/cpu-cache", True),
        ("tagged/apache-kafka/", True),
        ("tag/asyncio/43", True),
        ("topics/company/our-kafka-outage", False),  # an article's address
        ("discuss/topic/interview/acme/", False),
        ("blog/tagged-pointers", False),
    ],
)
def test_nested_category_and_tagged_pages_are_lists(path: str, listing: bool) -> None:
    assert bool(score.listing_page(_url(path), "Kafka event streaming")) is listing
