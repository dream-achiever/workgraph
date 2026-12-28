"""Failures of the week 2026-12-20..26 in the website index, each at its cause.

Tag pages lifted over their cap by their meaning (I4), sites left on an older
goal version (I3), "database is locked" ending a whole run, the crawler's own
guesses named as the reason a site is empty, paid previews kept as goal pages.
"""

from __future__ import annotations

import datetime as dt
import email.message
import sqlite3
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.siteindex import (
    crawl,
    frontier,
    inflight,
    invariants,
    never,
    pageaudit,
    previews,
    query,
    repair,
    run_sites,
    score,
    store,
)
from workgraph.agents.study.siteindex import goal as goalmod
from workgraph.agents.study.siteindex import run as site_run

HOST = "x.example.org"
DAY = dt.date(2026, 12, 26)
WALL = (
    "Member-only story\n\n# Kafka internals\n\nThis post is for paid subscribers\n"
    + "kafka " * 30
)


class _Sem:
    """Meaning that lifts every score, as ``Semantic.adjust`` may (+0.30)."""

    model = "m"

    def meanings(self, goals: Any, vec: Any) -> dict[str, float]:
        return {g.name: 1.0 for g in goals}

    def adjust(self, goals: Any, scores: dict[str, score.Score], vec: Any) -> Any:
        for s in scores.values():
            s.content = min(1.0, s.content + 0.3)
        return scores


@pytest.fixture
def goals(monkeypatch: pytest.MonkeyPatch) -> list[goalmod.Goal]:
    from workgraph.agents.study.siteindex import semantic

    monkeypatch.setattr(semantic, "page_vec", lambda con, url, model: [1.0])
    return [goalmod.from_text("kafka", "kafka, message queues, event streaming")]


def _page(con: sqlite3.Connection, url: str, title: str, text: str) -> None:
    store.save_page(con, {"url": url, "title": title, "text": text, "status": "ok"})


# ------------------------------------------------------------- I4: lists
@pytest.mark.parametrize(
    ("url", "title", "kept"),
    [
        ("https://x.example.org/tag/kafka/", "Kafka", False),
        ("https://x.example.org/kafka-internals", "Kafka internals", True),
    ],
)
def test_meaning_never_lifts_a_tag_page_over_its_cap(
    tmp_path: Path, goals: list[goalmod.Goal], url: str, title: str, kept: bool
) -> None:
    with store.connect(HubPaths(tmp_path), HOST) as con:
        row = {"url": url, "title": title, "text": "kafka event streaming " * 40}
        best = score.best(frontier._scores(con, goals, row, _Sem()))
    assert (best.content >= score.RELEVANT) is kept


def test_i4_judges_the_title_the_scorer_judges(tmp_path: Path) -> None:
    thread = "https://x.example.org/t/cms-performance/1468"
    tag = "https://x.example.org/tag/cms/"
    with store.connect(HubPaths(tmp_path), HOST) as con:
        for url in (thread, tag):
            _page(con, url, "CMS Performance - HTTP Archive", "words " * 200)
            con.execute("UPDATE pages SET content=0.8 WHERE url=?", (url,))
            con.execute(
                "INSERT INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', 0.8, 0, '[]')",
                (url,),
            )
        assert invariants.i4(con, False) == (1, [tag])


# --------------------------------------------------- previews given up
def test_a_preview_leaves_the_goal_pages_after_every_re_read(
    tmp_path: Path, goals: list[goalmod.Goal]
) -> None:
    url = f"https://{HOST}/kafka"
    with store.connect(HubPaths(tmp_path), HOST) as con:
        _page(con, url, "Kafka internals", WALL)
        con.execute("UPDATE pages SET content=0.9 WHERE url=?", (url,))
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'kafka', 0.9, 0, '[]')",
            (url,),
        )
        tries: dict[str, Any] = {url: {"tries": 1, "issue": "wall"}}
        assert previews.settle(con, {}, tries) == []  # still being read again
        tries[url]["tries"] = pageaudit.MAX_TRIES
        assert previews.settle(con, {}, tries) == [url]
        assert pageaudit.goal_pages(con) == []
        # the next audit does not see it: its tries stay, and so does the cap
        kept: dict[str, Any] = {}
        previews.settle(con, tries, kept)
        assert kept == tries
        store.set_meta(con, pageaudit.META, kept)
        row = {"url": url, "title": "Kafka internals", "text": WALL}
        assert score.best(frontier._scores(con, goals, row, None)).content == 0
        # the whole post, read later: a goal page again
        row["text"] = "kafka event streaming and message queues " * 200
        assert score.best(frontier._scores(con, goals, row, None)).content > 0


# ------------------------------------------------------- I3: goal version
def test_the_hourly_repair_scores_a_site_for_the_latest_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, goals: list[goalmod.Goal]
) -> None:
    paths = HubPaths(tmp_path)
    ver = goalmod.version(goals)
    monkeypatch.setattr(pageaudit, "_context", lambda p, c: (goals, ver, None))
    monkeypatch.setattr(invariants, "goal_version", lambda p, c: ver)
    for host, had in (("old.example.org", "older"), ("new.example.org", None)):
        with store.connect(paths, host) as con:
            _page(con, f"https://{host}/kafka", "Kafka", "kafka " * 200)
            if had:
                con.execute("UPDATE pages SET goal_ver=?", (had,))
                store.set_meta(con, "goal_ver", had)
    out = repair.run(paths, dt.datetime(2026, 12, 26, 12))
    assert out["fixed"]["old_goal"] == 1 and out["errors"] == 0
    assert any("old_goal 1" in r for r in repair.lines(out))
    with store.connect(paths, "old.example.org") as con:
        assert store.get_meta(con, "goal_ver") == ver
        assert invariants.i3(con, ver, False)[0] == 0
    with store.connect(paths, "new.example.org") as con:
        assert store.get_meta(con, "goal_ver") is None  # its goal crawl's job
    # health reads the new count at once
    assert invariants.load(paths)["hosts"]["old.example.org"]["I3"] == 0
    assert repair.run(paths, dt.datetime(2026, 12, 26, 13))["fixed"]["old_goal"] == 0


# ------------------------------------------------------- the locked index
def _q(con: sqlite3.Connection, url: str) -> sqlite3.Row:
    store.enqueue(con, url, 2, 0.7, "link", "anchor", "area")
    return store.pop(con, 1)[0]


def test_a_read_never_holds_the_write_lock_and_a_stop_keeps_its_page(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    url = f"https://{HOST}/a"
    with store.connect(paths, HOST) as con:
        q = _q(con, url)
        store.done(con, url)
        inflight.hold(con, q)
        # another writer, while the page is read from the network
        with store.connect(paths, HOST, timeout_s=0.1) as other:
            store.set_meta(other, "x", 1)
    with store.connect(paths, HOST) as con:  # the run was killed: a new one
        assert store.pop(con, 1) == []
        assert inflight.restore(con)
        back = store.pop(con, 1)[0]
        assert (back["url"], back["depth"], back["via"]) == (url, 2, "link")
        assert not inflight.restore(con)


def test_the_crawl_reads_with_the_index_free(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    free: list[bool] = []

    def get(url: str, *a: Any, **k: Any) -> bytes:
        if url.endswith("/post"):
            with store.connect(paths, HOST, timeout_s=0.1) as other:
                store.set_meta(other, "x", 1)
            free.append(True)
        body = "<p>" + "Kafka keeps an ordered log per partition. " * 40 + "</p>"
        return f"<html><title>P</title><body>{body}</body></html>".encode()

    with store.connect(paths, HOST) as con:
        store.set_meta(con, "seeded", "2026-12-26")
        store.enqueue(con, f"https://{HOST}/post", 0, 9.0, "link")
    site = {"host": HOST, "url": f"https://{HOST}/", "seeds": [], "whole": True}
    crawl.crawl(paths, site, max_pages=1, get=get, pause=0, today=DAY)
    assert free == [True]
    with store.connect(paths, HOST) as con:
        assert store.get_meta(con, inflight.META) is None


def test_a_locked_index_is_one_sites_failure_not_a_dead_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = sqlite3.OperationalError("database is locked")
    assert isinstance(locked, run_sites.SITE_ERRORS)
    marked: list[str] = []
    monkeypatch.setattr(
        site_run, "_mark_unreachable", lambda p, s, d: marked.append(s["host"])
    )
    paths, log = HubPaths(tmp_path), [].append
    assert "locked" in site_run._site_error(paths, {"host": "a"}, locked, DAY, log)
    site_run._site_error(paths, {"host": "b"}, OSError("no route"), DAY, log)
    assert marked == ["b"]


# -------------------------------------------------------- nothing found
def test_the_crawlers_own_guesses_are_not_why_a_site_is_empty(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    cfg.goal_only = True
    cfgmod.save(paths, cfg)
    with store.connect(paths, "off.example.org") as con:
        for p in ("course", "learn", "practice"):
            store.mark(con, f"https://off.example.org/{p}", "gone", "2026-12-26")
        _page(con, "https://off.example.org/", "Off goal", "gardening " * 200)
        con.execute("UPDATE pages SET dormant=1 WHERE status='ok'")
    with store.connect(paths, "gone.example.org") as con:
        store.mark(con, "https://gone.example.org/learn", "gone", "2026-12-26")
    want = {"off.example.org": "offgoal", "gone.example.org": "gone"}
    assert {r["host"]: r["kind"] for r in query.nothing_found(paths)} == want
    rows = query.status(paths)
    assert {r["host"]: r["empty_kind"] for r in rows} == want
    types_ = {f.type for f in providers.sites_nothing_found(paths, DAY)}
    assert types_ == {"decision", "environment"}  # neither is a defect


def test_a_copy_is_never_the_reason_beside_another() -> None:
    row = {
        "progress": 1.0,
        "tried": 11,
        "offgoal": 1,
        "outcomes": {"duplicate": 10},
    }
    assert query.finish(row)[1] == "offgoal"


# ------------------------------------------------------- closed, archive
def _401(asks: str) -> urllib.error.HTTPError:
    h = email.message.Message()
    if asks:
        h["WWW-Authenticate"] = asks
    return urllib.error.HTTPError("http://x/", 401, "no", h, None)


def test_a_servers_password_box_is_closed_not_a_sign_in() -> None:
    assert crawl._status(_401('Basic realm="Under maintenance"')) == "gone"
    assert crawl._status(_401("Bearer")) == "signin"
    assert crawl._status(_401("")) == "signin"


def test_web_archives_are_never_indexed_as_sites() -> None:
    assert never.kind("archive.is") == never.kind("web.archive.org") == "archive"
    assert "archive" in never.reason("archive.ph")
    assert not never.never("archive.example.org")


# ------------------------------------------------------------ goal areas
@pytest.mark.parametrize(
    ("preset", "title"),
    [
        ("career", "Salary Negotiation: Make More Money, Be More Valued"),
        ("ai-era", "Agent Skills"),
        ("ai-era", "Is the Agent Harness Dead?"),
    ],
)
def test_pages_of_a_named_goal_area_fit_it(preset: str, title: str) -> None:
    from workgraph.agents.study.siteindex import presets

    g = goalmod.from_text(preset, presets.EXTRA[preset]["text"])
    row = {"url": "https://x.example.org/p", "title": title, "text": title * 9}
    assert score.best(score.page([g], row)).content >= score.RELEVANT


def test_a_mark_for_any_goal_teaches_only_the_goal_it_fits(tmp_path: Path) -> None:
    from workgraph.agents.study.siteindex import presets

    paths = HubPaths(tmp_path)
    tree, odd = "https://x.example.org/tree", "https://x.example.org/odd"
    title = "Maximum Binary Tree (LeetCode 654): Solution | X"
    goalmod.mark(paths, tree, "useful", "*", title)
    goalmod.mark(paths, odd, "useful", "*", "Gardening")
    career = goalmod.from_text("career", presets.EXTRA["career"]["text"])
    dsa = goalmod.from_text("dsa", goalmod.PRESETS["dsa"]["text"])
    before = [t["label"] for t in career.topics]
    goalmod._feedback(paths, [career, dsa])
    assert [t["label"] for t in career.topics] == before
    assert dsa.useful == [odd, tree] and career.useful == [odd]
    # one word that names no topic on its own is never learned
    assert not {"solution", "file"} & {t["label"] for t in dsa.topics}


def test_a_list_of_coaches_to_book_is_promotional() -> None:
    from workgraph.agents.study.core import promo

    url = "https://x.example.org/en/mock-interviews/company/adobe"
    sells = (
        "# Practice mock interviews\n24,647 clients coached\n"
        "## Pick a mock interview coach to get started\n68 coaches available\n"
    )
    assert promo.why(url, "Adobe mock interviews", sells + "coach " * 2000)
    assert promo.why("https://x.example.org/en/resume-service/role/sre")
    lesson = "Mock interviews: how to practise with a peer or a coach. " * 40
    assert promo.why(url, "Best mock interview platforms", lesson) == ""


@pytest.mark.parametrize(
    ("preset", "title"),
    [
        ("system-design", "Retries with Exponential Backoff and Jitter"),
        ("system-design", "Change Data Capture: Streaming Database Changes"),
        ("system-design", "Two Phase Commit and Sagas"),
        ("cs-fundamentals", "Write-Ahead Logging"),
        ("backend", "API Authorization"),
    ],
)
def test_core_topics_are_named_by_their_preset(preset: str, title: str) -> None:
    g = goalmod.from_text(preset, goalmod.PRESETS[preset]["text"])
    row = {"url": "https://x.example.org/p", "title": title, "text": title * 9}
    assert score.best(score.page([g], row)).content >= score.RELEVANT


def test_a_bare_level_is_not_a_career_page() -> None:
    from workgraph.agents.study.siteindex import presets

    g = goalmod.from_text("career", presets.EXTRA["career"]["text"])
    title = "Adding level control to pretty-print in json"
    row = {"url": "https://x.example.org/p", "title": title, "text": title * 9}
    assert score.best(score.page([g], row)).content < score.RELEVANT


def test_a_site_policy_page_is_not_a_goal_page() -> None:
    from workgraph.agents.study.core import promo

    for u in ("about/privacy.html", "terms-of-service", "legal/cookie-policy/"):
        assert promo.why(f"https://x.example.org/{u}")
    for u in ("blog/privacy-engineering", "docs/glossary/terms", "privacy/budget"):
        assert promo.why(f"https://x.example.org/{u}") == ""


def test_a_host_with_no_index_is_an_answer_not_a_defect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph import featurelog
    from workgraph.agents.study.commands import cli_site_status as status
    from workgraph.agents.study.siteindex import left_out

    paths, said = HubPaths(tmp_path), []
    monkeypatch.setattr(featurelog, "verdict", said.append)
    monkeypatch.setattr(query, "status", lambda *a, **k: [{"host": HOST}])
    monkeypatch.setattr(left_out, "left_out", lambda *a, **k: [])
    monkeypatch.setattr(status, "_no_longer_read", lambda *a: set())
    monkeypatch.setattr(status._base(), "_not_started", lambda *a: [])
    args = argparse.Namespace(host="nope.example.org", blogs=False)
    assert status._status(args, paths, cfgmod.StudyConfig()) == 1  # as before
    assert status._status_blogs([], "nope.example.org", paths) == 1
    assert [s.split(" matches")[0] for s in said] == [
        "no indexed website",
        "no blog indexed yet",
    ]
    assert "no indexed website matches 'nope.example.org'" in capsys.readouterr().out
