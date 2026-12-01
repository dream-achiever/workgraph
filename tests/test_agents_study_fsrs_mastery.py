# SPDX-License-Identifier: Apache-2.0
"""ADR-0093 §1: FSRS-5 scheduling and per-concept mastery (BKT)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import review
from workgraph.agents.study import cli as studycli
from workgraph.agents.study import cli_mastery, fsrs, learn, mastery, runner, srs
from workgraph.agents.study import config as cfgmod

D = dt.date(2026, 11, 20)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path / "hub")


def _pack(paths: HubPaths, name: str, concept: str, n: int = 2) -> None:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    qs = [{"q": f"Q{i}", "level": "basic", "answer_md": f"A{i}"} for i in range(n)]
    (d / "pack.json").write_text(
        json.dumps({"title": f"{concept} pack", "concept": concept, "questions": qs})
    )


# ---------------------------------------------------------------- fsrs math
def test_first_good_stability_is_w2_and_interval_equals_s_at_90() -> None:
    st = fsrs.first(fsrs.GOOD)
    assert st.stability == pytest.approx(3.173)
    assert fsrs.interval(st.stability, 0.9) == pytest.approx(3.173)
    assert fsrs.retrievability(st.stability, st.stability) == pytest.approx(0.9)
    assert fsrs.first(fsrs.AGAIN).stability == pytest.approx(0.40255)
    assert fsrs.first(fsrs.EASY).stability == pytest.approx(15.69105)


def test_initial_difficulty_formula_and_bounds() -> None:
    # D0(G) = w4 - e^(w5 (G-1)) + 1
    assert fsrs.init_difficulty(1) == pytest.approx(7.1949)
    assert fsrs.init_difficulty(3) == pytest.approx(5.2824, abs=1e-3)
    for g in (1, 2, 3, 4):
        assert 1 <= fsrs.init_difficulty(g) <= 10
    d = 10.0
    for _ in range(50):
        d = fsrs.next_difficulty(d, fsrs.AGAIN)
    assert d <= 10
    d = 1.0
    for _ in range(50):
        d = fsrs.next_difficulty(d, fsrs.EASY)
    assert d >= 1


def test_again_lowers_and_good_raises_stability() -> None:
    st = fsrs.State(10.0, 5.0)
    assert fsrs.review(st, fsrs.AGAIN, 10).stability < 10
    good = fsrs.review(st, fsrs.GOOD, 10).stability
    assert good > 10
    assert fsrs.review(st, fsrs.EASY, 10).stability > good
    assert fsrs.review(st, fsrs.HARD, 10).stability < good
    # same day: short-term stability S * e^(w17 (G - 3 + w18))
    assert fsrs.review(st, fsrs.GOOD, 0).stability == pytest.approx(
        10 * 2.718281828 ** (0.51655 * 0.6621), rel=1e-6
    )
    with pytest.raises(ValueError):
        fsrs.review(st, 5, 1)


def test_grade_mapping() -> None:
    assert [fsrs.grade_of_score(s) for s in (0, 3.9, 4, 5.9, 6, 8.4, 8.5, 10)] == [
        1,
        1,
        2,
        2,
        3,
        3,
        4,
        4,
    ]
    assert [
        fsrs.grade_of_score(srs.RATINGS[r]) for r in ("missed", "shaky", "got")
    ] == [
        1,
        2,
        3,
    ]


# ---------------------------------------------------------------- srs fsrs mode
def test_fsrs_graded_new_item_sets_state_due_and_box() -> None:
    data: dict = {"items": {}}
    box = srs.graded(data, "p#1", 7.0, D, scheduler="fsrs")  # Good
    item = data["items"]["p#1"]
    assert item["stability"] == pytest.approx(3.173)
    assert item["reps"] == 1 and item["lapses"] == 0
    assert item["due"] == (D + dt.timedelta(days=3)).isoformat()
    assert box == 1 and srs.next_days(data, "p#1", D) == 3
    # Again three days later: a lapse, stability drops, back to box 0
    later = D + dt.timedelta(days=3)
    assert srs.graded(data, "p#1", 1.0, later, scheduler="fsrs") == 0
    assert item["lapses"] == 1 and item["stability"] < 3.173


def test_fsrs_box_rises_at_most_one_per_attempt() -> None:
    data: dict = {"items": {}}
    assert srs.graded(data, "p#1", 10, D, scheduler="fsrs") == 1  # Easy: 16 days
    assert srs.next_days(data, "p#1", D) == 16


def test_old_leitner_item_migrates_lazily() -> None:
    data = {"items": {"p#1": {"box": 3, "due": "2026-11-20", "seen": 4}}}
    srs.graded(data, "p#1", 7.0, D, scheduler="fsrs")
    item = data["items"]["p#1"]
    # seeded S = INTERVALS[3] = 14, D = 5, reviewed 14 days ago (R = 0.9)
    expect = fsrs.review(fsrs.State(14.0, 5.0), fsrs.GOOD, 14)
    assert item["stability"] == pytest.approx(expect.stability, abs=1e-3)
    assert item["difficulty"] == pytest.approx(expect.difficulty, abs=1e-3)
    assert item["box"] in (3, 4) and item["seen"] == 5


def test_seen_never_changes_memory_state() -> None:
    data: dict = {"items": {}}
    srs.graded(data, "p#1", 7.0, D, scheduler="fsrs")
    before = {k: data["items"]["p#1"][k] for k in ("stability", "difficulty", "reps")}
    srs.seen(data, "p#1", D + dt.timedelta(days=2))
    after = {k: data["items"]["p#1"][k] for k in ("stability", "difficulty", "reps")}
    assert before == after
    assert data["items"]["p#1"]["reviewed"] == D.isoformat()


def test_fsrs_due_orders_by_lowest_retrievability() -> None:
    data = {
        "items": {
            # strong memory, long overdue vs weak memory, just due
            "a#1": {
                "box": 0,
                "due": "2026-11-10",
                "stability": 100.0,
                "reviewed": "2026-11-01",
            },
            "b#1": {
                "box": 0,
                "due": "2026-11-20",
                "stability": 0.5,
                "reviewed": "2026-11-19",
            },
            "c#1": {"box": 0, "due": "2026-12-20"},  # not due
        }
    }
    assert srs.due(data, D, 5, scheduler="fsrs") == ["b#1", "a#1"]
    assert srs.due(data, D, 5) == ["a#1", "b#1"]  # leitner: most overdue


def test_leitner_mode_unchanged_and_default() -> None:
    data: dict = {"items": {}}
    assert srs.graded(data, "p#1", 9, D) == 1
    assert srs.graded(data, "p#1", 9, D, scheduler="leitner") == 2
    assert srs.graded(data, "p#1", 2, D) == 0
    assert "stability" not in data["items"]["p#1"]


def test_scheduler_setting(paths: HubPaths) -> None:
    assert srs.scheduler(paths) == "fsrs"
    cfg = cfgmod.StudyConfig(srs_scheduler="leitner")
    cfgmod.save(paths, cfg)
    assert srs.scheduler(paths) == "leitner"
    assert cfgmod.load(paths).srs_scheduler == "leitner"
    with pytest.raises(ValueError):
        cfgmod.StudyConfig(srs_scheduler="sm2").validate()


def test_rate_in_leitner_setting_keeps_boxes(paths: HubPaths) -> None:
    _pack(paths, "2026-11-19-a", "raft")
    cfgmod.save(paths, cfgmod.StudyConfig(srs_scheduler="leitner"))
    row = learn.rate(paths, "2026-11-19-a#1", "got", D)
    assert row["box"] == 1 and row["next_days"] == srs.INTERVALS[1]
    assert "stability" not in srs.load(paths)["items"]["2026-11-19-a#1"]


# ---------------------------------------------------------------- mastery
def test_bkt_updates_and_partial_credit() -> None:
    p = mastery.P_L0
    assert mastery.update(p, 10) > mastery.update(p, 6) > p
    assert mastery.update(p, 0) < mastery.update(p, 5)
    assert mastery.update(p, 6) > mastery.update(p, 5.9)
    # textbook BKT on a full correct answer, then learning
    right = 0.2 * 0.9 / (0.2 * 0.9 + 0.8 * 0.2)
    assert mastery.update(p, 10) == pytest.approx(right + (1 - right) * 0.1)


def test_observe_get_weakest(paths: HubPaths) -> None:
    for s in (9, 9, 10):
        mastery.observe(paths, "Raft consensus", s, "quiz", D)
    mastery.observe(paths, "Consistent hashing", 2, "rate", D)
    mastery.observe(paths, "  ", 2, "rate", D)  # no concept: ignored
    row = mastery.get(paths, "raft CONSENSUS")
    assert row is not None and row["n"] == 3 and row["last"] == D.isoformat()
    assert row["sources"] == ["quiz"]
    weak = mastery.weakest(paths, 1)
    assert [r["name"] for r in weak] == ["Consistent hashing"]
    assert len(mastery.weakest(paths, 10)) == 2
    assert mastery.get(paths, "unknown") is None


def test_rate_records_mastery_and_weak_concepts_come_first(paths: HubPaths) -> None:
    _pack(paths, "2026-11-18-a", "raft")
    _pack(paths, "2026-11-18-b", "sharding")
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-18-a", 2, dt.date(2026, 11, 18))
    srs.add_pack(data, "2026-11-18-b", 2, dt.date(2026, 11, 18))
    srs.save(paths, data)
    learn.rate(paths, "2026-11-18-b#1", "missed", dt.date(2026, 11, 19))
    learn.rate(paths, "2026-11-18-a#1", "got", dt.date(2026, 11, 19))
    assert mastery.get(paths, "sharding")["p"] < mastery.get(paths, "raft")["p"]
    data = srs.load(paths)
    plain = srs.due_reviewable(runner.packs_dir(paths), data, D, 2, scheduler="fsrs")
    ranked = srs.due_reviewable(
        runner.packs_dir(paths),
        data,
        D,
        2,
        scheduler="fsrs",
        rank=mastery.ranker(paths),
    )
    assert plain[0]["concept"] in ("raft", "sharding")
    assert [q["concept"] for q in ranked] == ["sharding", "sharding"]


def test_career_review_records_story_mastery(paths: HubPaths) -> None:
    review.record(paths, "story:abc", 8.0, D)
    review.record(paths, "bank:missing", 8.0, D)  # unknown bank id: no concept
    assert mastery.get(paths, "behavioural (STAR stories)")["n"] == 1
    assert len(mastery.load(paths)["concepts"]) == 1


# ---------------------------------------------------------------- CLI
def test_cli_mastery_table_json_and_empty(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.StudyConfig()
    ns = argparse.Namespace(weakest=0, json=False)
    assert cli_mastery._mastery(ns, paths, cfg) == 0
    assert "no graded answers yet" in capsys.readouterr().out
    mastery.observe(paths, "Raft", 9, "quiz", D)
    mastery.observe(paths, "Sharding", 1, "quiz", D)
    assert (
        cli_mastery._mastery(argparse.Namespace(weakest=1, json=False), paths, cfg) == 0
    )
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["concept", "p(known)", "evidence", "last", "seen"]
    assert out[1].startswith("Sharding") and "2026-11-20" in out[1]
    assert len(out) == 2
    assert (
        cli_mastery._mastery(argparse.Namespace(weakest=0, json=True), paths, cfg) == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in rows] == ["Sharding", "Raft"]


def test_cli_parser_registered() -> None:
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="cmd")
    studycli.add_study_parser(sub)
    ns = root.parse_args(["study", "mastery", "--weakest", "3", "--json"])
    assert ns.study_command == "mastery" and ns.weakest == 3 and ns.json
    ns = root.parse_args(["study", "config", "--srs-scheduler", "leitner"])
    assert ns.srs_scheduler == "leitner"
