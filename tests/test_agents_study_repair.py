# SPDX-License-Identifier: Apache-2.0
"""Answers that failed checking are repaired, and hard concepts come first once."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import generate as gen
from workgraph.agents.study import improve, models, runner

ROLES = models.Roles("w", "r", "")
DISPUTED = {"status": "disputed", "confirmed": ["wrong"]}
VERIFIED = {"version": 2, "status": "verified", "reviewers": ["r"]}


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "?"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _pack(paths: HubPaths, name: str, *checks: dict[str, Any]) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    qs = [{"q": f"q{i}", "answer_md": "a", "check": c} for i, c in enumerate(checks)]
    (d / "pack.json").write_text(json.dumps({"concept": "c", "questions": qs}))
    return d


# ------------------------------------------------------------------ ranking
def test_an_old_disputed_answer_is_repaired_before_anything_else() -> None:
    # checked by an older pipeline (no version) used to rank 3, behind
    # never-checked answers, so it waited for days
    assert improve.priority({"check": dict(DISPUTED)}, ["r"]) == 1
    old_verified = {"status": "verified", "reviewers": ["r"]}
    assert improve.priority({"check": old_verified}, ["r"]) == 3


def test_only_failed_answers_are_repair_candidates(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    assert not improve.any_failed(packs)
    d = _pack(paths, "2026-11-24-c", VERIFIED, DISPUTED, {})
    assert improve.any_failed(packs)
    assert improve.candidates(packs, ["r"], only_failed=True) == [(d, 1)]
    assert (d, 2) in improve.candidates(packs, ["r"])  # never checked: not failed
    flagged = {"q": "x", "flag": {"status": "open"}, "check": VERIFIED}
    assert improve.failed_check(flagged) is improve.failed_check({"check": DISPUTED})


# ------------------------------------------------------------------ background
@pytest.fixture(autouse=True)
def _runtime_up(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study import heal

    monkeypatch.setattr(heal, "runtime_up", lambda paths: True)


def test_repair_starts_the_runtime_after_a_restart(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import heal

    _pack(paths, "2026-11-24-c", DISPUTED)
    monkeypatch.setattr(heal, "runtime_up", lambda paths: False)
    started: list[str] = []
    monkeypatch.setattr(
        heal, "start_runtime", lambda p, e: started.append(e) or (True, "started")
    )
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: pytest.fail("no runtime"))
    assert study_cli._repair_in_background(paths, cfgmod.StudyConfig()) == 0
    assert started and "next run tries again" in capsys.readouterr().out


def test_repair_runs_on_battery_above_the_floor_and_stops_when_done(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pack(paths, "2026-11-24-c", DISPUTED, DISPUTED)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: (object(), ROLES))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(False, False, "80"))
    left = [True, True, False]
    calls: list[bool] = []

    def step(*a: Any) -> bool:
        calls.append(a[-1])
        return left.pop(0)

    monkeypatch.setattr(runner, "improve_step", step)
    assert study_cli._repair_in_background(paths, cfgmod.StudyConfig()) == 2
    assert calls == [True, True, True]  # only failed answers, until none is left


def test_repair_starts_no_answer_that_cannot_finish_before_the_limit(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import time

    from workgraph.agents.schedule.deadline import DEADLINE_ENV

    _pack(paths, "2026-11-24-c", DISPUTED, DISPUTED)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: (object(), ROLES))
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(True, False, "80"))
    monkeypatch.setenv(DEADLINE_ENV, f"{time.time() + 30 * 60:.0f}")
    calls: list[bool] = []
    monkeypatch.setattr(runner, "improve_step", lambda *a: calls.append(True) or True)
    assert study_cli._repair_in_background(paths, cfgmod.StudyConfig()) == 1
    assert len(calls) == 1  # 30 min left after it: a 40-min check would be killed
    assert "min left; the next answer waits" in capsys.readouterr().out


def test_repair_waits_below_the_battery_floor(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _pack(paths, "2026-11-24-c", DISPUTED)
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(False, False, "30"))
    monkeypatch.setattr(runner, "improve_step", lambda *a: pytest.fail("ran"))
    assert study_cli._repair_in_background(paths, cfgmod.StudyConfig()) == 0
    assert "repair: skipped on battery below 50%" in capsys.readouterr().out


def test_nothing_failed_never_loads_the_models(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pack(paths, "2026-11-24-c", VERIFIED)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: pytest.fail("loaded"))
    assert study_cli._repair_in_background(paths, cfgmod.StudyConfig()) == 0


def test_repair_comes_before_measuring_models(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_learn

    _pack(paths, "2026-11-24-c", DISPUTED)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: (object(), ROLES))
    monkeypatch.setattr(
        cli_learn, "eval_in_background", lambda p, c: pytest.fail("eval first")
    )
    left = [True, False]
    monkeypatch.setattr(runner, "improve_step", lambda *a: left.pop(0))
    study_cli._improve_in_background(paths, cfgmod.StudyConfig())
    assert left == []


def _run(paths: HubPaths, *argv: str) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    study_cli.add_study_parser(parser.add_subparsers(dest="command"))
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_repair_job_runs_every_30_min_only_in_the_model_hours(
    paths: HubPaths,
) -> None:
    from workgraph.agents.schedule.model import due_reason, load_jobs

    assert _run(paths, "schedule", "install") == 0
    job = load_jobs(paths)[study_cli.REPAIR_JOB]
    assert job.models and job.every_minutes == 30 and not job.quiet_hours
    assert set(job.on) == {"wake", "login"}  # sleep and restart start it again
    woke = {"last_attempt": "2026-11-23T09:55:00"}  # 5 min ago, then a sleep
    at = dt.datetime(2026, 11, 23, 10, 0)
    assert due_reason(job, woke, at, {"wake"}, models_open=True) == "event wake"
    assert not due_reason(job, woke, at, {"wake"}, models_open=False)
    assert job.steps[0].argv[-2:] == ["repair", "--scheduled"]
    monday = dt.datetime(2026, 11, 23, 10, 0)
    assert due_reason(job, {}, monday, set(), quiet=True, models_open=True)
    assert not due_reason(job, {}, monday, set(), models_open=False)
    assert _run(paths, "schedule", "remove") == 0
    assert study_cli.REPAIR_JOB not in load_jobs(paths)


def test_repair_command_is_silent_and_respects_pause(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(study_cli, "_repair_in_background", lambda p, c: 2)
    monkeypatch.setattr(study_cli, "_show", lambda *a, **k: pytest.fail("shown"))
    assert _run(paths, "repair", "--scheduled") == 0
    assert "repaired 2 answer(s)" in capsys.readouterr().out
    st = runner.load_state(paths)
    st["paused"] = True
    runner.save_state(paths, st)
    assert _run(paths, "repair") == 0
    assert "paused" in capsys.readouterr().out


def test_improve_failed_repairs_every_failed_answer(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    _pack(paths, "2026-11-24-c", DISPUTED, DISPUTED, VERIFIED)
    monkeypatch.setattr(study_cli, "_models", lambda p, c: (object(), ROLES))
    flags: list[bool] = []
    monkeypatch.setattr(runner, "improve_step", lambda *a: flags.append(a[-1]) or True)
    parser = argparse.ArgumentParser()
    study_cli.add_study_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["study", "improve", "--failed"])
    assert study_cli.cmd_study(args, paths) == 0
    assert flags == [True, True]
    assert "re-checked 2 answer(s)" in capsys.readouterr().out


# ------------------------------------------------------------------ basics first
def test_primer_is_told_every_question_it_must_prepare_for() -> None:
    data = {
        "questions": [{"q": "Why shard the KV cache?"}, {"q": "What is prefill?"}],
        "key_points": ["prefix reuse"],
    }
    text = gen.covers(data)
    assert "Why shard the KV cache?" in text and "What is prefill?" in text
    assert "prefix reuse" in text and "every main or difficult concept" in text
    assert gen.covers({"questions": []}) == ""


def test_build_pack_sends_the_questions_to_the_primer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, str] = {}

    def fake_primer(*a: Any) -> dict[str, Any]:
        seen["extra"] = a[5]
        raise RuntimeError("stop")

    monkeypatch.setattr(gen, "primer", fake_primer)
    outline = {"questions": [{"q": "Why shard it?", "level": "basic"}]}
    pick: Any = type(
        "P",
        (),
        {
            "concept": "c",
            "notes": [],
            "sources": [],
            "source": "",
            "role": type("R", (), {"id": "r", "focus": "", "title": ""})(),
        },
    )()
    with pytest.raises(RuntimeError):
        gen.build_pack(
            lambda *a, **k: "", "w", ["r"], pick, 1, lambda _: None,
            saved={"outline": outline},
        )  # fmt: skip
    assert "Why shard it?" in seen["extra"]


def test_an_incomplete_answer_of_the_newest_pack_is_repaired_first(
    paths: HubPaths,
) -> None:
    packs = runner.packs_dir(paths)
    incomplete = {**VERIFIED, "status": "incomplete"}
    old = _pack(paths, "2026-11-28-old", DISPUTED, incomplete)
    new = _pack(paths, "2026-12-15-new", VERIFIED, incomplete)
    # the newest pack's incomplete answer keeps its gate failing: it goes
    # first; an older pack the gate reads (gate.STREAK) follows
    assert improve.candidates(packs, ["r"], only_failed=True) == [
        (new, 1), (old, 0), (old, 1)
    ]  # fmt: skip
    used = {**incomplete, "tries": improve.MAX_TRIES, "reviewers": ["r"],
            "tried": ["r"], "version": 3}  # fmt: skip
    q = {"q": "q", "answer_md": "a", "check": used}
    (new / "pack.json").write_text(json.dumps({"concept": "c", "questions": [q]}))
    assert improve.candidates(packs, ["r"], only_failed=True) == [(old, 0), (old, 1)]


def test_todays_pack_is_repaired_when_later_packs_are_written_ahead(
    paths: HubPaths,
) -> None:
    # 2026-12-18: packs for 12-19 and 12-20 were written ahead, so the repair
    # job took 12-20 as "the newest pack, read today" and never repaired the
    # incomplete primer of the 12-18 pack shown that day: its gate stayed failed
    packs = runner.packs_dir(paths)
    incomplete = {**VERIFIED, "status": "incomplete"}
    old = _pack(paths, "2026-12-17-old", VERIFIED, incomplete)
    today = _pack(paths, "2026-12-18-today", VERIFIED, incomplete)
    ahead = _pack(paths, "2026-12-19-ahead", VERIFIED, incomplete)
    later = _pack(paths, "2026-12-20-later", VERIFIED, VERIFIED)
    day = dt.date(2026, 12, 18)
    assert improve.candidates(packs, ["r"], only_failed=True, today=day) == [
        (today, 1),  # read today: first
        (ahead, 1),  # read tomorrow
        (old, 1),  # a past pack the gate reads: after the packs read next
    ]
    assert improve.any_failed(packs, today=day)
    # with nothing dated today or later, the newest pack counts, as before
    q = {"q": "q", "answer_md": "a", "check": incomplete}
    (later / "pack.json").write_text(json.dumps({"concept": "c", "questions": [q]}))
    got = improve.candidates(packs, ["r"], only_failed=True, today=dt.date(2027, 1, 5))
    assert got[0] == (later, 0)


def test_a_pack_without_a_date_counts_only_when_newest(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    incomplete = {**VERIFIED, "status": "incomplete"}
    undated = _pack(paths, "adhoc-pack", incomplete)  # sorts after dated names
    _pack(paths, "2026-12-01-x", incomplete)
    day = dt.date(2026, 12, 18)
    assert improve.candidates(packs, ["r"], only_failed=True, today=day)[0] == (
        undated,
        0,
    )
    assert improve.any_failed(packs, today=day)


# ------------------------------------------------------- the gate's 7 packs
def _primer_pack(paths: HubPaths, name: str, check: dict[str, Any]) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    primer = {"q": "basics", "answer_md": "a", "check": check}
    (d / "pack.json").write_text(json.dumps({"concept": "c", "primer": primer}))
    return d


def test_a_verified_primer_that_is_not_source_backed_is_repaired(
    paths: HubPaths,
) -> None:
    # 2026-12-25: all 7 packs the gate reads failed "grounded: primer not
    # source-backed"; their primers were verified or fixed, so none was a
    # repair candidate and `study improve --failed` never re-checked them
    packs = runner.packs_dir(paths)
    ungrounded = {**VERIFIED, "version": 3, "grounded": False,
                  "claims": {"total": 24, "sourced": 22}}  # fmt: skip
    old = _primer_pack(paths, "2026-12-21-a", {**ungrounded, "tries": 1})
    new = _primer_pack(paths, "2026-12-22-b", ungrounded)
    day = dt.date(2027, 1, 4)
    assert improve.any_failed(packs, today=day)
    assert improve.candidates(packs, ["r"], only_failed=True, today=day) == [
        (new, improve.PRIMER),
        (old, improve.PRIMER),
    ]
    # a source-backed primer, or one re-checked MAX_TRIES times, waits
    _primer_pack(paths, "2026-12-23-c", {**ungrounded, "grounded": True})
    spent = {**ungrounded, "tries": improve.MAX_TRIES}
    primer = {"q": "b", "answer_md": "a", "check": spent}
    (new / "pack.json").write_text(json.dumps({"concept": "c", "primer": primer}))
    assert improve.candidates(packs, ["r"], only_failed=True, today=day) == [
        (old, improve.PRIMER)
    ]
    # a question's check is never held to the primer's source rule
    assert not improve.repairable({"check": ungrounded}, False, True, False)


def test_a_pack_the_gate_no_longer_reads_is_not_repaired(paths: HubPaths) -> None:
    packs = runner.packs_dir(paths)
    incomplete = {**VERIFIED, "status": "incomplete"}
    ungrounded = {**VERIFIED, "version": 3, "grounded": False}
    _primer_pack(paths, "2026-12-01-out", ungrounded)
    _pack(paths, "2026-12-01-z-out", incomplete)  # sorts after -out: still 9th
    for n in range(2, 2 + improve.STREAK):
        _pack(paths, f"2026-12-{n:02d}-in", VERIFIED)
    day = dt.date(2026, 12, 31)
    assert improve.candidates(packs, ["r"], only_failed=True, today=day) == []
    assert not improve.any_failed(packs, today=day)
