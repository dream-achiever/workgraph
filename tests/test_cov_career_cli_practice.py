# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career`` practice commands (``cli_practice``):
debrief, rounds, bank, mock, mocks and review.

Models, voice and the website index are faked; the hub lives in tmp_path.
"""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import cli_practice, debrief, mock, review, voice
from workgraph.agents.career import config as cfgmod
from workgraph.agents.context import HubPaths
from workgraph.agents.study import index_source


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> cfgmod.CareerConfig:
    return cfgmod.CareerConfig()


@pytest.fixture(autouse=True)
def no_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    monkeypatch.setattr(index_source, "pages", lambda p, q, *a, **k: [])
    monkeypatch.setattr(voice, "status", lambda: {})


def _inputs(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    it: Iterator[str] = iter(answers)

    def fake_input(prompt: str = "") -> str:
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(builtins, "input", fake_input)


def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _debrief_args(**kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "company": "Acme",
        "round_name": "design",
        "date": None,
        "question": [],
        "outcome": "pending",
        "predicted": None,
        "notes": "",
        "no_model": False,
    }
    base.update(kw)
    return _ns(**base)


def test_add_parsers() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    cli_practice.add_parsers(sub)
    a = parser.parse_args(["debrief", "Acme", "--round", "r1", "--question", "q|4"])
    assert (a.company, a.round_name, a.question) == ("Acme", "r1", ["q|4"])
    a = parser.parse_args(["mock", "design", "--shallow", "--minutes", "5"])
    assert a.kind == "design" and a.shallow and a.minutes == 5
    assert set(cli_practice.HANDLERS) == {
        "debrief", "debriefs", "outcome", "round", "rounds", "bank", "mock",
        "mocks", "review",
    }  # fmt: skip


def test_parse_question() -> None:
    assert cli_practice._parse_question("Design a cache | 2 | eviction") == {
        "asked": "Design a cache",
        "rating": 2,
        "missing": "eviction",
    }
    assert cli_practice._parse_question("only text") == {
        "asked": "only text",
        "rating": 3,
        "missing": "",
    }
    assert cli_practice._parse_question("q||")["rating"] == 3
    with pytest.raises(ValueError, match="rating must be 1-5"):
        cli_practice._parse_question("q|high")


def test_debrief_from_flags_saves_and_lists(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _debrief_args(
        question=["Design a URL shortener for Acme|2|capacity numbers"],
        date="2026-12-01",
        predicted=4,
        no_model=True,
    )
    assert cli_practice._debrief(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "saved debrief" in out and "1 question(s)" in out
    assert "(went 2/5)" in out
    assert "career outcome" in out and "pass|fail|offer" in out
    rows = debrief.debriefs(paths)
    assert rows[0]["date"] == "2026-12-01" and rows[0]["predicted"] == 4
    assert "Acme" not in rows[0]["questions"][0]["general"]

    # list: text and JSON
    assert cli_practice._debriefs(_ns(json=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Acme / design" in out and "avg 2.0/5" in out and "outcome pending" in out
    assert cli_practice._debriefs(_ns(json=True), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out)[0]["company"] == "Acme"

    # outcome
    did = rows[0]["id"]
    assert cli_practice._outcome(_ns(id=did, result="pass"), paths, cfg) == 0
    assert f"{did}: outcome pass" in capsys.readouterr().out


def test_debrief_interactive(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inputs(
        monkeypatch,
        [
            "Tell me about a conflict",  # q1
            "4",
            "",
            "Design a feed",  # q2: bad rating, skipped
            "great",
            "",
            "",  # ends the list
            "5",  # predicted
        ],
    )
    args = _debrief_args(outcome="offer")
    assert cli_practice._debrief(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "One question at a time" in out
    assert "rating must be a number 1-5; question skipped" in out
    assert "1 question(s)" in out and "career outcome" not in out
    row = debrief.debriefs(paths)[0]
    assert row["predicted"] == 5 and row["outcome"] == "offer"


def test_debrief_interactive_predicted_skipped(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inputs(monkeypatch, ["Why Kafka?", "3", "", "", "x"])
    assert cli_practice._debrief(_debrief_args(), paths, cfg) == 0
    assert debrief.debriefs(paths)[0]["predicted"] is None


def test_debriefs_empty(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_practice._debriefs(_ns(json=False), paths, cfg) == 0
    assert "no debriefs yet" in capsys.readouterr().out


def test_round_and_rounds(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_practice._rounds(_ns(), paths, cfg) == 0
    assert "no rounds noted" in capsys.readouterr().out
    past = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    args = _ns(company="Acme", date=past, round_name="system design")
    assert cli_practice._round(args, paths, cfg) == 0
    assert f"Acme system design on {past}" in capsys.readouterr().out
    assert cli_practice._rounds(_ns(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert f"{past}  Acme / system design" in out
    assert "<- debrief waiting" in out


def test_bank(
    paths: HubPaths, cfg: cfgmod.CareerConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_practice._bank(_ns(kind=None, json=False), paths, cfg) == 0
    assert "the bank is empty" in capsys.readouterr().out
    args = _debrief_args(
        question=["Design a rate limiter|2|", "Tell me about a failure|4|"],
        no_model=True,
    )
    cli_practice._debrief(args, paths, cfg)
    capsys.readouterr()
    assert cli_practice._bank(_ns(kind=None, json=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "rate limiter" in out and "seen in 1 round(s)" in out
    assert cli_practice._bank(_ns(kind="behavioural", json=True), paths, cfg) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows and all(q["kind"] == "behavioural" for q in rows)


# --- mock ----------------------------------------------------------------


def _mock_args(kind: str = "design", **kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "kind": kind,
        "role": "backend",
        "level": "senior",
        "minutes": 30,
        "question": "Design a URL shortener",
        "no_judge": False,
        "voice": False,
        "shallow": True,
    }
    base.update(kw)
    return _ns(**base)


def test_mock_no_answer_saves_nothing(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inputs(monkeypatch, [])
    assert cli_practice._mock(_mock_args(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "built-in prompts (no local model)" in out
    assert "no answer given; nothing saved" in out
    assert mock.history(paths) == []


def test_mock_design_without_model_saves_ungraded(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        index_source,
        "pages",
        lambda p, q, *a, **k: [{"url": "https://x/y", "title": "Y"}],
    )
    monkeypatch.setattr(index_source, "block", lambda found, h: [f"{h} {len(found)}"])
    _inputs(monkeypatch, ["Use a hash and a key-value store", ""])
    assert cli_practice._mock(_mock_args(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "No estimate stated" in out
    assert "Not graded (no judges)" in out
    assert f"{index_source.READ_NEXT} 1" in out
    row = mock.history(paths)[0]
    assert row["kind"] == "design" and row["pages"] == ["https://x/y"]


def test_mock_design_with_estimate(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.career import estimate

    monkeypatch.setattr(estimate, "self_check", lambda text: ["estimate: 1k QPS ok"])
    _inputs(monkeypatch, ["100M users, 1k QPS, 5 TB", ""])
    assert cli_practice._mock(_mock_args(), paths, cfg) == 0
    assert "estimate: 1k QPS ok" in capsys.readouterr().out


def test_mock_behavioural_with_model_and_judges(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.career import stories_star

    monkeypatch.setattr(
        career_cli, "try_models", lambda p, c: ("chat", "writer:9b", [{"name": "a"}])
    )
    monkeypatch.setattr(mock, "brag_hints", lambda p, q: [{"title": "brag"}])
    monkeypatch.setattr(mock, "story_hints", lambda p, q: [{"title": "story"}])
    seen: dict[str, Any] = {}

    def fake_interview(rubric: Any, s: Any, ask: Any, say: Any, iv: Any, hints: Any,
                       deep: bool = False) -> Any:  # fmt: skip
        seen.update(iv=iv, hints=hints, deep=deep)
        s.turns += [
            {"who": "interviewer", "text": s.question.text},
            {"who": "candidate", "text": "Situation, task, action, result."},
        ]
        return s

    monkeypatch.setattr(mock, "interview", fake_interview)
    monkeypatch.setattr(stories_star, "star_score", lambda t: {"t": t})
    monkeypatch.setattr(stories_star, "star_lines", lambda sc: ["STAR: 3/4"])
    monkeypatch.setattr(mock, "judges_for", lambda inst, w, m: ["j1", "j2"])
    lines = [
        {"id": "a", "name": "Ownership", "status": "agreed", "score": 4.0,
         "reasons": ["vague"], "scores": [4, 4]},
        {"id": "b", "name": "Impact", "status": "disputed", "score": 0,
         "reasons": ["j1 says x", "j2 says y"], "scores": [3.0, 8.0]},
        {"id": "c", "name": "Conflict", "status": "missing", "score": 0,
         "reasons": [], "scores": []},
        {"id": "d", "name": "Scope", "status": "agreed", "score": 8.0,
         "reasons": [], "scores": [8, 8]},
    ]  # fmt: skip
    verdicts = [
        {"model": "j1", "strong": ["clear"], "fix": ["numbers"]},
        {"model": "j2", "strong": [], "fix": []},
    ]
    monkeypatch.setattr(
        mock, "grade", lambda rubric, s, judges: (lines, verdicts, ["j3: timeout"])
    )
    args = _mock_args("behavioural", question=None, role=None, level=None)
    assert cli_practice._mock(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Interviewer: writer:9b" in out
    assert seen["iv"] == ("chat", "writer:9b") and seen["deep"] is False
    assert [h["title"] for h in seen["hints"]] == ["story", "brag"]
    assert "STAR: 3/4" in out
    assert "Grading with j1 and j2" in out and "judge failed: j3: timeout" in out
    assert "Ownership" in out and "vague" in out
    assert "disputed (3 vs 8)" in out and "- j2 says y" in out
    assert "Conflict" in out and "missing" in out
    assert "Overall (agreed lines only): 6.0/10" in out
    assert "fix: numbers" in out
    assert "Weak lines back in `career review` from tomorrow: a" in out


def test_mock_voice_report(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        voice, "status", lambda: {"speak": False, "record": False, "transcribe": False,
                                  "x": 1}
    )  # fmt: skip
    monkeypatch.setattr(voice, "setup_hint", lambda st: "install whisper for voice")
    monkeypatch.setattr(voice, "delivery_report", lambda answers: ["  delivered"])
    _inputs(monkeypatch, ["an answer for scenario", ""])
    args = _mock_args("scenario", voice=True, no_judge=True)
    assert cli_practice._mock(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "install whisper for voice" in out and "delivered" in out


def test_print_result_no_agreed_line(capsys: pytest.CaptureFixture[str]) -> None:
    row = {
        "lines": [{"name": "X", "status": "disputed", "scores": [2.0, 9.0],
                   "reasons": []}],
        "level": "staff", "judges": ["a", "b"], "overall": None, "weak": [],
    }  # fmt: skip
    cli_practice._print_result(row)
    out = capsys.readouterr().out
    assert "Rubric (staff bar), judges a, b" in out
    assert "Overall: no line agreed" in out and "Weak" not in out


def test_mocks_listing(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_practice._mocks(_ns(kind=None, json=False), paths, cfg) == 0
    assert "no mocks yet" in capsys.readouterr().out
    rows = [
        {"id": "m1", "at": "2026-12-01T10:00:00", "kind": "design", "overall": 6.5,
         "agreement": 0.5, "question": "Design a cache"},
        {"id": "m2", "at": "2026-12-02T10:00:00", "kind": "lld", "overall": None,
         "agreement": None, "question": "Parking lot"},
    ]  # fmt: skip
    monkeypatch.setattr(mock, "history", lambda p, k=None: rows)
    assert cli_practice._mocks(_ns(kind=None, json=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "m1  2026-12-01T10:00  design" in out and "6.5  agree 50%" in out
    assert "  -   agree -" in out
    assert cli_practice._mocks(_ns(kind=None, json=True), paths, cfg) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == ["m1", "m2"]


# --- describe / review ------------------------------------------------------


def test_describe_bank_mock_and_unknown(
    paths: HubPaths, cfg: cfgmod.CareerConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _debrief_args(
        question=["Design a rate limiter|2|token bucket"], no_model=True
    )
    cli_practice._debrief(args, paths, cfg)
    qid = debrief.load_bank(paths)["questions"][0]["id"]
    prompt, hint = cli_practice._describe(paths, f"bank:{qid}") or ("", "")
    assert "rate limiter" in prompt and hint == "last time missing: token bucket"
    assert cli_practice._describe(paths, "bank:nope") is None

    rubric = mock.load_rubric(paths, "design")
    line_id = rubric.lines[0].id
    monkeypatch.setattr(
        mock,
        "history",
        lambda p, k=None: [
            {"id": "m1", "kind": "design", "level": "senior",
             "question": "Design a cache",
             "lines": [{"id": line_id, "name": "Scale", "reasons": ["r1", "r2"]}]}
        ],
    )  # fmt: skip
    prompt, hint = cli_practice._describe(paths, f"mock:m1:{line_id}") or ("", "")
    assert "Design a cache" in prompt and "Focus on: Scale (senior bar:" in prompt
    assert hint == "r1; r2"
    assert cli_practice._describe(paths, "mock:m1:none") is None
    assert cli_practice._describe(paths, "mock:gone:x") is None
    assert cli_practice._describe(paths, "other:x") is None


def test_review_rates_due_items_and_drops_missing(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_practice._review(_ns(n=3), paths, cfg) == 0
    assert "nothing due" in capsys.readouterr().out

    args = _debrief_args(
        question=["Design a rate limiter|2|token bucket", "Design a feed|1|"],
        no_model=True,
    )
    cli_practice._debrief(args, paths, cfg)
    capsys.readouterr()
    data = review.load(paths)
    today = dt.date.today()
    for qid in [q["id"] for q in debrief.load_bank(paths)["questions"]]:
        review.schedule(data, f"bank:{qid}", 0.0, today - dt.timedelta(days=5))
    review.schedule(data, "bank:gone", 0.0, today - dt.timedelta(days=5))
    review.save(paths, data)

    _inputs(monkeypatch, ["got"] * 4)  # a hint prompt ignores the word
    assert cli_practice._review(_ns(n=1), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "Answer it (out loud or on paper)" in out
    assert out.count("next in") == 1
    _inputs(monkeypatch, ["got"] * 6)
    assert cli_practice._review(_ns(n=5), paths, cfg) == 0
    assert capsys.readouterr().out.count("next in") == 1
    assert "bank:gone" not in review.load(paths)["items"]


def test_review_stops_on_empty_rating(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _debrief_args(question=["Design a cache|2|"], no_model=True)
    cli_practice._debrief(args, paths, cfg)
    capsys.readouterr()
    data = review.load(paths)
    qid = debrief.load_bank(paths)["questions"][0]["id"]
    review.schedule(data, f"bank:{qid}", 0.0, dt.date.today() - dt.timedelta(days=5))
    review.save(paths, data)
    _inputs(monkeypatch, [""])  # no hint (no missing), empty rating stops
    assert cli_practice._review(_ns(n=2), paths, cfg) == 0
    assert "stopped" in capsys.readouterr().out
